"""能力探测：这台机器**现在能做什么**（`GET /api/capabilities`）。

## 为什么和 `/api/health`、`/api/settings` 分开

三者回答不同问题，混在一起就会出现"改一处漏一处"（本项目已经踩过）：

| 接口 | 回答 | 谁在用 |
|---|---|---|
| `/api/health` | **现在是否正常**（磁盘在、DB 能读） | 看门狗 / 启动自检 / 20 秒轮询 |
| `/api/settings` | **配置项是什么**（一大坨，设置页专用） | 设置页 |
| `/api/capabilities` | **能做什么、不能做的话为什么** | 按钮要不要置灰 |

前端判断"这个按钮能不能点"不该去拉 settings（几十 KB、还含密钥相关字段），
也不该试一次才知道失败 —— 用户点了才说"你没装 OCR"是最差的体验。

## 判定口径（哪些算"不可用"）

- **ASR**：`faster-whisper` 能 import。模型不在本地**不算不可用**
  （首次转写会自动下载），但会单独给 `model_local: false` 让界面提示"第一次会慢"。
- **OCR**：`rapidocr` 能 import **且**引擎初始化没报过错。
  注意这里**不主动初始化引擎**（要读模型，1~2 秒）—— 所以 `available=true`
  但首次使用仍可能失败（打包漏 config.yaml 就静默失效过一版）。
  真失败后 `_engine_error` 会被带出来，下次调用就能看到原因。
- **embedding**：`backend != "hash"`。hash 是没模型时的兜底，
  流程能跑但**语义检索不可用**，必须如实说。
- **LLM**：有档案（含 base_url）或 provider=ollama。不做网络连通性测试 ——
  那个要 3~10 秒，且会唤醒本地模型。
- **vault**：目录可写。不可写时采集会全失败，属于"必须提前知道"。
"""

from __future__ import annotations

import copy
import os
import time
from pathlib import Path
from typing import Any

from app.core.config import APP_VERSION, get_config

#: 进程内缓存。能力是**进程级事实**（装没装包、模型在不在），
#: 几十秒内不会变；而探测本身不便宜 —— 实测一次 `collect()` 要 3 秒左右
#: （OCR 要 import rapidocr、embedding 首次要加载 ONNX）。
#: 不缓存的话，前端启动拉一次就要转 3 秒圈，设置页刷新再等 3 秒。
_CACHE: tuple[float, dict[str, Any]] | None = None
_CACHE_TTL = 30.0


def _asr_block() -> dict[str, Any]:
    cfg = get_config()
    block: dict[str, Any] = {
        "available": False,
        "engine": str(cfg.asr.engine or ""),
        "model": str(cfg.asr.model_size or ""),
        "model_local": False,
        "workers": 1,
        "reason": "",
        "hint": "",
    }
    try:
        from app.services.asr_service import get_asr_service

        info = get_asr_service().info()
        available = bool(info.get("available"))
        model_local = bool(info.get("model_dir_exists"))
        if not model_local:
            # 没配本地目录时，还得看 HuggingFace 缓存里有没有 —— 有就不算"要下载"
            cache = (
                Path.home()
                / ".cache"
                / "huggingface"
                / "hub"
                / f"models--Systran--faster-whisper-{cfg.asr.model_size}"
            )
            model_local = cache.is_dir()
        block.update(
            {
                "available": available,
                "model_local": model_local,
                "reason": "" if available else "未安装 faster-whisper（可选组件，语音转写不可用）",
                "hint": (
                    ""
                    if (not available or model_local)
                    else "首次转写需要下载模型（约 460MB），网络不通会失败"
                ),
            }
        )
    except Exception as exc:  # noqa: BLE001 - 探测失败不能拖垮整个接口
        block["reason"] = f"探测失败：{type(exc).__name__}"
    try:
        from app.workers.queue import get_queue

        block["workers"] = max(1, int(get_queue().asr_workers))
    except Exception:  # noqa: BLE001
        pass
    return block


def _ocr_block() -> dict[str, Any]:
    cfg = get_config()
    block: dict[str, Any] = {
        "available": False,
        "engine": "rapidocr",
        "auto_trigger": str(cfg.ocr.auto_trigger or ""),
        "reason": "",
    }
    try:
        from app.services.ocr_service import get_ocr_service

        svc = get_ocr_service()
        package_ok = bool(svc.available())
        engine_error = str(getattr(svc, "_engine_error", "") or "")
        # 已经初始化过且失败 → 不可用（打包漏 config.yaml 就是这么静默失效的）
        block["available"] = package_ok and not engine_error
        if not package_ok:
            block["reason"] = "未安装 rapidocr（可选组件，画面文字识别不可用）"
        elif engine_error:
            block["reason"] = f"OCR 引擎初始化失败：{engine_error[:120]}"
    except Exception as exc:  # noqa: BLE001
        block["reason"] = f"探测失败：{type(exc).__name__}"
    return block


def _embedding_block() -> dict[str, Any]:
    cfg = get_config()
    block: dict[str, Any] = {
        "available": False,
        "backend": "none",
        "model": str(cfg.ai.embedding.model or ""),
        "dim": int(cfg.ai.embedding.dim or 0),
        "reason": "",
    }
    try:
        from app.services.embedding_service import get_embedding_service

        svc = get_embedding_service()
        backend = str(svc.backend or "none")
        block["backend"] = backend
        block["available"] = backend not in ("none", "hash")
        if backend == "hash":
            block["reason"] = (
                "没找到嵌入模型，语义检索不可用（关键词搜索不受影响）；"
                "可在设置里下载 bge-small-zh"
            )
        elif backend == "none":
            block["reason"] = "嵌入服务未就绪"
    except Exception as exc:  # noqa: BLE001
        block["reason"] = f"探测失败：{type(exc).__name__}"
    return block


def _llm_block() -> dict[str, Any]:
    cfg = get_config()
    block: dict[str, Any] = {
        "configured": False,
        "provider": str(cfg.ai.provider or ""),
        "profiles": 0,
        "reason": "",
    }
    try:
        from app.core import ai_profiles

        profiles = ai_profiles.list_profiles()
        block["profiles"] = len(profiles)
        if profiles:
            block["configured"] = True
        elif str(cfg.ai.provider or "").lower() == "ollama":
            # 本地 ollama 不需要档案（地址写死在配置里）
            block["configured"] = True
        else:
            block["reason"] = "还没有添加接口（设置 → 创作模型），AI 总结/打标不可用"
    except Exception as exc:  # noqa: BLE001
        block["reason"] = f"探测失败：{type(exc).__name__}"
    return block


def _config_block() -> dict[str, Any]:
    """配置文件本身是否有问题（语法错误 → 设置可能全部没生效）。

    这一段的用途和前几段不同：其它段回答「某个能力能不能用」，
    这一段回答「**你改的配置到底生效了没有**」。

    为什么要显式做这件事（2026-11-26 的真实事故）：`config.toml` 里
    一个 section 出现两遍 `model_dir`，TOML 解析失败 → 整份配置回退
    内置默认值 → `batch_limit` 一直是 100、模型路径全是默认。
    日志里只有一行 stderr，而打包后的程序是双击启动的，那行字没人看得见。

    现在：解析失败时先**逐行抢救**（能读出来的照读），再把问题记进
    `_CONFIG_PROBLEMS`，在这里带出去。设置页据此显示红字提示。
    """
    from app.core.config import active_config_path, config_problems

    block: dict[str, Any] = {
        "ok": True,
        "path": str(active_config_path()),
        "problems": [],
        "reason": "",
    }
    try:
        problems = config_problems()
        block["problems"] = problems
        if problems:
            block["ok"] = False
            first = problems[0]
            sections = first.get("salvaged_sections") or []
            line = first.get("line")
            line_hint = f"第 {line} 行" if line else ""
            block["reason"] = (
                f"配置文件有语法错误"
                f"{f'（{line_hint}）' if line_hint else ''}：{first.get('error')}。"
                f"已尽量抢救出 {len(sections)} 项设置，"
                f"但部分内容可能没生效 —— 请检查 {first.get('path')}"
            )
    except Exception as exc:  # noqa: BLE001 - 这一段失败不能影响其它段
        block["reason"] = f"读取配置状态失败：{exc}"
    return block


def _vault_block() -> dict[str, Any]:
    cfg = get_config()
    path = Path(cfg.vault.path)
    writable = False
    try:
        writable = path.is_dir() and os.access(path, os.W_OK)
    except OSError:
        writable = False
    return {
        "writable": writable,
        "path": str(path),
        "reason": "" if writable else "笔记库目录不存在或不可写，采集会全部失败",
    }


def collect(force: bool = False) -> dict[str, Any]:
    """汇总一次能力探测（默认 30 秒内复用上次结果）。

    `force=True` 绕过缓存 —— 设置页的「重新探测」按钮用它：
    装完组件不用重启程序，但也不能每点一次都等 3 秒。
    返回的是深拷贝，调用方随便改都不会污染缓存。
    """
    global _CACHE
    now = time.monotonic()
    if not force and _CACHE is not None and (now - _CACHE[0]) < _CACHE_TTL:
        return copy.deepcopy(_CACHE[1])
    data = _collect_uncached()
    _CACHE = (now, data)
    return copy.deepcopy(data)


def _collect_uncached() -> dict[str, Any]:
    """真正跑一遍探测。任何一段失败都不影响其它段。"""
    from app.core.frontend_path import find_frontend_dist

    out: dict[str, Any] = {
        "version": APP_VERSION,
        # 前端没构建时页面只有一行 JSON，用户只会一脸懵 —— 而这是最常见的
        # 「源码直接跑」状态，必须能一眼看出来。
        "frontend_built": find_frontend_dist() is not None,
        # 配置文件有问题时**必须显眼**：用户改的设置可能全都没生效，
        # 而原来的表现只是 stderr 里一行字（打包后双击启动根本看不见）。
        "config": _config_block(),
        "asr": _asr_block(),
        "ocr": _ocr_block(),
        "embedding": _embedding_block(),
        "llm": _llm_block(),
        "vault": _vault_block(),
    }
    try:
        cfg = get_config()
        from app.workers.queue import get_queue

        q = get_queue()
        depth = q.db.query_one(
            "SELECT COUNT(DISTINCT item_id) AS n FROM jobs "
            "WHERE state IN ('pending','running') AND item_id IS NOT NULL"
        )
        out["queue"] = {
            "limit": int(cfg.queue.max_pending_items or 0),
            "asr_workers": max(1, int(q.asr_workers)),
            "pending_items": int(depth["n"]) if depth is not None else 0,
        }
    except Exception:  # noqa: BLE001
        out["queue"] = {"limit": 0, "asr_workers": 1, "pending_items": 0}
    return out
