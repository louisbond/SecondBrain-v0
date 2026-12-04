"""设置 API：provider 切换、vault 路径、重建索引、适配器能力、关机。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.core import ai_profiles
from app.core.asr_models import build_catalog
from app.core.config import active_config_path, get_config, set_toml_value, store
from app.providers.ai_providers import chat_completions_url, get_router

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _probe_hint(status: int, detail: str) -> str:
    """把 API 探活的错误翻译成能照着做的中文提示。

    v71ah：方舟/豆包账号状态异常时返回 **HTTP 400 + Access denied /
    good standing**，旧代码落进「接口返回非 200」，用户以为软件坏了。
    两个探活入口（档案 / 旧版 api-key）共用这一份，避免改一处漏一处。
    """
    text = (detail or "").lower()
    if any(k in text for k in (
        "access denied", "good standing", "arrears", "欠费", "余额不足",
        "account is not", "account status",
    )):
        return "账号状态异常（欠费 / 未开通 / 被限制），请到服务商控制台检查"
    if status == 401:
        return "密钥无效或已过期"
    if status == 403:
        return "密钥没有该模型的权限"
    if status == 404:
        return "接口路径或模型名不存在"
    if status == 429:
        return "额度 / 频率超限"
    if status == 400:
        if "model" in text:
            return "模型名不存在或未开通"
        return "请求参数有误（检查接口地址 / 模型名 / 密钥）"
    return "接口返回非 200"


class ProviderRequest(BaseModel):
    provider: str


class LanRequest(BaseModel):
    allow_lan: bool
    token: str | None = None


class VaultRequest(BaseModel):
    path: str


class AutoFallbackRequest(BaseModel):
    enabled: bool


class AIKeyRequest(BaseModel):
    """OpenAI 兼容端点（火山方舟等）的接入参数。"""

    api_key: str = ""
    base_url: str = ""
    model: str = ""
    activate: bool = False
    clear: bool = False


class AsrModelRequest(BaseModel):
    """ASR 模型选型：只接受目录里存在的档位。

    v0.13：目录扩到 9 档（tiny / base 因 <200MB 被移出）。
    白名单直接从 `asr_models.MODEL_IDS` 生成 —— 目录改了这里自动跟着改，
    不会再出现「目录里有、保存却 422」的错位。
    """

    model_size: Literal[
        "small", "medium", "large-v3", "large-v2", "turbo",
        "distil-large-v3", "systran", "belle-turbo-zh", "paraformer-zh",
    ]


class EmbeddingModelRequest(BaseModel):
    """嵌入模型选型（v69i）。

    只允许目录里存在的档位 —— 与 ASR 模型同样的思路：白名单从
    `embedding_models.MODEL_IDS` 生成，目录改了这里自动跟着改。

    为什么必须卡白名单：不同模型的向量**维度不同**，
    混用会让余弦相似度算出垃圾（不是 0，而是随机噪声），
    而且不会报错 —— 表现为"检索结果莫名其妙"。
    """

    model: str


class AiProfilesRequest(BaseModel):
    """模型档案面板（VideoToNo 整合）：档案列表 + 笔记风格 + 推理强度 + 识别策略。"""

    profiles: list[dict[str, Any]] = []
    note_style: str = "detailed"
    reasoning_effort: Literal["auto", "off", "high", "max"] = "auto"
    recognition_policy: Literal["subtitle_first", "asr_only"] = "subtitle_first"


class GpuAccelRequest(BaseModel):
    """「启用 NVIDIA GPU 加速」（v70）。

    勾了不等于一定生效：CUDA 依赖驱动/cuDNN/显存，只有真正初始化
    WhisperModel 才知道。所以接口回的不是"已设置"而是**真实生效的设备**。
    """

    enabled: bool


class ParserApiRequest(BaseModel):
    """第三方解析 API（可选兜底）。"""

    enabled: bool = False
    url_template: str = ""
    auth_header: str = ""
    auth_value: str = ""
    clear_auth: bool = False
    timeout: int = 30


class ParserTestRequest(BaseModel):
    url: str = ""


@router.get("/ai-key")
async def get_ai_key() -> dict[str, Any]:
    """当前接口的配置状态（密钥脱敏）—— v58 起读档案而非老单接口配置。

    保留这个端点是为了兼容旧版前端缓存的 JS：它读到的必须是**真正生效**
    的接口信息，否则档案都配好了还显示"未配置"，用户会以为密钥没存上。
    """
    from app.core.config import mask_secret

    ai_profiles.ensure_legacy_migrated()
    s = ai_profiles.provider_settings()
    return {
        "configured": bool(s["api_key"]),
        "masked": mask_secret(s["api_key"]),
        "base_url": s["base_url"],
        "model": s["model"],
        "provider": "openai_compat",
    }


@router.post("/ai-key")
async def set_ai_key(req: AIKeyRequest) -> dict[str, Any]:
    """v58：旧的单接口写入已废弃 —— 统一到「接口设置」档案体系。

    保留路由壳返回 410 而不是删掉（404 会让旧 exe 缓存的 WebView2 页面白屏）：
    前端拿到 detail 能给用户明确的中文指引。
    """
    raise HTTPException(
        status_code=410,
        detail="旧的单接口配置已废弃，请在「创作模型 → 接口设置」里添加接口档案（地址、密钥、模型）。",
    )


def _adapters_with_tested() -> list[dict[str, Any]]:
    """平台适配能力 + 最近一次实测记录（v45）。

    看板要显示「未测试 / 3 小时前已测」，所以把 `adapter_tests.json`
    里的记录并进来。前端只负责格式化成中文相对时间。
    """
    from app.adapters.base import all_adapters
    from app.core import adapter_state

    tested = adapter_state.load()
    out: list[dict[str, Any]] = []
    for a in all_adapters():
        item = dict(a)
        rec = tested.get(str(a.get("name") or "")) or {}
        item["last_tested"] = rec.get("at") or ""
        item["last_tested_ok"] = bool(rec.get("ok"))
        item["last_tested_detail"] = rec.get("detail") or ""
        out.append(item)
    return out


@router.get("")
async def get_settings() -> dict[str, Any]:
    """设置页总览。"""
    cfg = get_config()
    from app.core.network import lan_ip, lan_ips
    from app.core.runtime_state import (
        effective_port,
        get_runtime,
        port_mismatch,
        restart_required,
    )
    from app.services.asr_service import get_asr_service
    from app.services.embedding_service import get_embedding_service

    ip = lan_ip()
    port = effective_port()
    base_url = f"http://{ip}:{port}" if ip else ""
    # 安全整改（2026-11-07）：只在真正开启 LAN 时才生成带 token 的分享链接。
    # 关闭 LAN 时这个链接毫无用处，却会把 token 明文暴露给任何能读到本接口的一方
    # （原实现配合 allow_origins=["*"]，等于任意网页都能拿走 token 接管服务）。
    share_url = (
        f"{base_url}/?token={cfg.web.token}"
        if base_url and cfg.web.token and cfg.web.allow_lan
        else base_url
    )
    return {
        "vault": {
            "path": str(cfg.vault.path),
            "inbox": str(cfg.vault.dir("inbox")),
            "processed": str(cfg.vault.dir("processed")),
            "notes": str(cfg.vault.dir("notes")),
            "reports": str(cfg.vault.dir("reports")),
        },
        "web": {
            "host": get_runtime().get("host") or cfg.web.host,
            "port": cfg.web.port,
            "actual_port": port,
            "config_port": cfg.web.port,
            "restart_required": restart_required(),
            "port_mismatch": port_mismatch(),
            "allow_lan": cfg.web.allow_lan,
            "token_set": bool(cfg.web.token),
            # 手机访问必须用局域网 IP；127.0.0.1 在手机上指向手机自己。
            "lan_ip": ip,
            "lan_ips": lan_ips(),
            "lan_url": base_url,
            # 带 token 的完整链接：在手机上打开一次，前端会把 token 存进 localStorage
            # 安全整改（2026-11-07）：不再回传 token 明文。
            # 前端只用 share_url（复制手机链接），不读 token 字段；
            # token 只在「设置 → 开启 LAN」那一次的响应里返回给用户。
            "share_url": share_url,
        },
        "ai": {
            "provider": cfg.ai.provider,
            "auto_fallback": cfg.ai.auto_fallback,
            "auto_start_ollama": cfg.ai.auto_start_ollama,
            "fallback_threshold": cfg.ai.fallback_threshold,
            "embedding_model": cfg.ai.embedding.model,
            "embedding_backend": get_embedding_service().backend,
            "embedding_real": get_embedding_service().available(),
        },
        "asr": get_asr_service().info(),
        "collect": {
            "min_chars": cfg.collect.min_chars,
            "web_timeout": cfg.collect.web_timeout,
            "batch_limit": cfg.collect.batch_limit,
            "cookie_file": str(cfg.collect.cookie_file or ""),
            # v56：正文入库后自动排版用的提示词 id（0=原始，保持原文）
            "layout_prompt_id": cfg.collect.layout_prompt_id,
        },
        # v45：每个平台附带最近一次实测记录（看板显示「未测试 / 2 小时前已测」）。
        # 声明能力（support_level）不代表此刻能抓，实测时间才是可信度依据。
        "adapters": _adapters_with_tested(),
        "parser": {
            "enabled": cfg.parser.enabled,
            "url_template": cfg.parser.url_template,
            "auth_header": cfg.parser.auth_header,
            "auth_value_set": bool(cfg.parser.auth_value),
            "timeout": cfg.parser.timeout,
        },
        "maintain": {
            "weekly_report": cfg.maintain.weekly_report,
            "weekly_report_weekday": cfg.maintain.weekly_report_weekday,
            "weekly_report_hour": cfg.maintain.weekly_report_hour,
        },
        "paths": {
            "data_dir": str(cfg.data_dir),
            "db_path": str(cfg.db_path),
            "bin_dir": str(cfg.bin_dir),
            "prompts_dir": str(cfg.prompts_dir),
        },
    }


class LayoutPromptSelectRequest(BaseModel):
    prompt_id: int


class VaultDirRequest(BaseModel):
    """打开笔记库的某一层目录（v60）。取值见 open_vault_dir 的 mapping。"""

    layer: str = "inbox"


@router.post("/layout-prompt")
async def save_layout_prompt_selection(req: LayoutPromptSelectRequest) -> dict[str, Any]:
    """保存「采集区自动排版用哪条提示词」（v56）。

    持久化到 config.toml 的 [collect] layout_prompt_id，
    后端自动排版任务（正文就绪后）每次现读，重启不丢。
    """
    # v60：内置「结构化整理」用 -1 表示（真的会排版）；其余负数按 0 处理。
    pid = int(req.prompt_id)
    if pid < 0 and pid != -1:
        pid = 0
    set_toml_value(active_config_path(), "collect", "layout_prompt_id", str(pid), raw=True)
    store.reload()
    return {"ok": True, "layout_prompt_id": pid}


# ------------------------------------------------------- 接口档案（v57 用户自建）
# 用户需求（2026-11-19）：「把创作模型的内置模型 api 都去掉，让用户自己添加配置」。
# 一条档案 = 名称 + 接口地址 + 密钥 + 模型列表；密钥存 secrets.json，不进 config.toml。


class AiProfilePayload(BaseModel):
    """新增/更新一条接口档案。`api_key` 留空 = 不改动已保存的密钥。"""

    id: str = ""
    name: str = ""
    base_url: str = ""
    models: list[str] = []
    default_model: str = ""
    api_key: str = ""
    activate: bool = False


class AiProfileTestPayload(BaseModel):
    """探活：地址 + 密钥 + 模型名，三样齐了才算真能用。"""

    profile_id: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""


class AiProfileActivateRequest(BaseModel):
    id: str = ""


async def _fetch_remote_models(
    base: str, key: str, timeout: float = 25.0
) -> tuple[list[str], str]:
    """GET {base}/models 取型号列表；失败返回 ([], 中文原因)。"""
    import httpx

    base = (base or "").strip().rstrip("/")
    if not base:
        return [], "缺少接口地址"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{base}/models", headers=headers)
    except Exception as exc:  # noqa: BLE001 - 连不上就如实回传
        return [], f"连不上接口：{str(exc)[:160]}"
    if r.status_code != 200:
        return [], f"接口返回 HTTP {r.status_code}：{(r.text or '')[:160]}"
    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        return [], "返回不是 JSON，可能不是 OpenAI 兼容接口"
    items = body.get("data") if isinstance(body, dict) else body
    ids: list[str] = []
    for it in items or []:
        mid = it.get("id") if isinstance(it, dict) else None
        if mid:
            ids.append(str(mid))
    if not ids:
        return [], "接口没有返回任何模型"
    return sorted(set(ids)), ""


async def _probe_chat(base: str, key: str, model: str) -> dict[str, Any]:
    """发一次 max_tokens=1 的最小补全，判断「地址 + 密钥 + 模型」是否可用。

    为什么不能只 ping `/models`：很多接口列表能列（不需要鉴权或鉴权宽松），
    但真正补全时才发现没权限 —— 所以必须**真发一次**。
    """
    import httpx

    base = (base or "").strip().rstrip("/")
    model = (model or "").strip()
    if not base or not model:
        return {"ok": False, "error": "接口地址与模型名都必须填"}
    if not base.startswith(("http://", "https://")):
        return {"ok": False, "error": "接口地址必须以 http:// 或 https:// 开头"}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(chat_completions_url(base), json=payload, headers=headers)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"请求失败：{str(exc)[:180]}", "base_url": base}
    if r.status_code != 200:
        detail = ""
        try:
            body = r.json()
            err = body.get("error")
            detail = str(err.get("message") if isinstance(err, dict) else err or body)[:200]
        except Exception:  # noqa: BLE001
            detail = (r.text or "")[:200]
        hint = _probe_hint(r.status_code, detail)
        return {
            "ok": False,
            "status": r.status_code,
            "error": f"{hint}（HTTP {r.status_code}）{('：' + detail) if detail else ''}",
            "base_url": base,
        }
    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "返回不是 JSON，可能不是 OpenAI 兼容接口", "base_url": base}
    if not body.get("choices"):
        return {"ok": False, "error": "返回里没有 choices，接口可用但不是 chat 补全接口", "base_url": base}
    return {"ok": True, "model": str(body.get("model") or model), "base_url": base}


def _profiles_view() -> dict[str, Any]:
    """档案面板的完整视图（密钥只给脱敏值）。"""
    # v58：测试不走 lifespan，老部署也可能在运行中改了配置 ——
    # 读入口兜底触发一次迁移（幂等，已有档案时零开销）。
    ai_profiles.ensure_legacy_migrated()
    cfg = get_config()
    return {
        "ok": True,
        "profiles": [ai_profiles.profile_public(p) for p in ai_profiles.list_profiles()],
        "active": ai_profiles.active_profile_id(),
        "configured": bool(ai_profiles.list_profiles()),
        "note_style": cfg.ai.note_style,
        "reasoning_effort": cfg.ai.reasoning_effort,
        "recognition_policy": cfg.asr.recognition_policy,
    }


@router.get("/asr-gpu")
async def get_asr_gpu() -> dict[str, Any]:
    """GPU 加速开关状态 + 当前真实生效的设备。

    `active` 是实际用的设备（cpu / cuda）：用户勾了但 CUDA 起不来时，
    这里会返回 active=cpu + error，界面据此显示"已勾选但降级"，
    而不是让人以为在跑 GPU。
    """
    from app.services.asr_service import get_asr_service

    cfg = get_config()
    info = get_asr_service().device_info()
    return {
        "ok": True,
        "enabled": bool(cfg.asr.gpu),
        "available": _cuda_available(),
        **info,
    }


@router.post("/asr-gpu")
async def set_asr_gpu(req: GpuAccelRequest) -> dict[str, Any]:
    """开关 GPU 加速。开了立刻检测一次 CUDA 能否真的用起来。"""
    path = active_config_path()
    # 传真正的 bool（v70aq）：以前传字符串 "true"/"false"，
    # 写出来是 `gpu = "true"`，类型是 str 而不是 bool。
    # `_as_bool` 能容错所以功能没坏，但配置文件本身是错的，
    # 而且任何 `if cfg.x:` 的裸判断会把 `"false"` 当真。
    set_toml_value(path, "asr", "gpu", bool(req.enabled))
    store.reload()

    from app.services.asr_service import get_asr_service

    svc = get_asr_service()
    return {
        "ok": True,
        "enabled": req.enabled,
        "available": _cuda_available(),
        **svc.device_info(),
    }


def _cuda_available() -> bool:
    """GPU 是否**可能**可用（快速探测，仅用于界面提示）。

    v70（照 video-to-note 的取舍）：这个值只用来"提前告诉用户这台机器
    没显卡"，**不作为能否加速的判据**。真正能不能用只有构造/推理才知道 ——
    最典型的坑是"驱动在但缺 cuBLAS/cuDNN"，探测全过、一算就崩。
    所以界面上真正可信的是 `active`（真实生效设备）+ `gpu_unusable`
    （本进程已撞过墙），见 asr_service.device_info()。
    """
    import shutil

    from app.core import proc

    if shutil.which("nvidia-smi"):
        try:
            # 必须走 proc.run：Windows 下裸 subprocess 会闪黑窗口
            # （tests/test_secondbrain.py::TestNoConsoleWindow 会拦）
            r = proc.run(
                ["nvidia-smi", "-L"], capture_output=True, timeout=5, check=False
            )
            if r.returncode == 0 and b"GPU" in r.stdout:
                return True
        except Exception:  # noqa: BLE001
            pass
    try:
        import ctranslate2

        if int(ctranslate2.get_cuda_device_count()) > 0:
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


@router.get("/ai-profiles")
async def get_ai_profiles() -> dict[str, Any]:
    """接口档案列表（「接口设置」面板的数据源）。"""
    return _profiles_view()


@router.post("/ai-profiles")
async def save_ai_profiles(req: AiProfilesRequest) -> dict[str, Any]:
    """整组保存档案 + 笔记风格 + 推理强度 + 识别策略（老前端兼容入口）。"""
    ai_profiles.save_profiles(req.profiles)
    path = active_config_path()
    set_toml_value(path, "ai", "note_style", req.note_style)
    set_toml_value(path, "ai", "reasoning_effort", req.reasoning_effort)
    set_toml_value(path, "asr", "recognition_policy", req.recognition_policy)
    store.reload()
    return _profiles_view()


@router.post("/ai-profiles/save")
async def save_ai_profile(req: AiProfilePayload) -> dict[str, Any]:
    """新增或更新一条接口档案（含密钥）。

    只填地址 + 密钥也能存：型号会自动去 `/models` 拉一份，
    省得用户从平台文档里手抄型号（也避免抄到已下线的型号）。
    """
    base = (req.base_url or "").strip().rstrip("/")
    if not base:
        raise HTTPException(status_code=400, detail="接口地址不能为空")
    if not base.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="接口地址必须以 http:// 或 https:// 开头")

    profiles = ai_profiles.list_profiles()
    pid = (req.id or "").strip()
    existing = next((p for p in profiles if p["id"] == pid), None)
    # 密钥：新传的优先；没传就沿用已存的（只改地址/模型时不用重填 key）
    key = (req.api_key or "").strip() or (ai_profiles.profile_key(pid) if existing else "")

    models = [str(m).strip() for m in (req.models or []) if str(m).strip()]
    fetched_error = ""
    if not models and key:
        fetched, fetched_error = await _fetch_remote_models(base, key)
        models = fetched

    prof = ai_profiles.normalize_profile(
        {
            "id": pid,
            "name": (req.name or "").strip(),
            "base_url": base,
            "models": models,
            "default_model": (req.default_model or "").strip(),
        }
    )
    if prof is None:
        raise HTTPException(status_code=400, detail="接口档案不可用：缺少接口地址")

    merged = [p for p in profiles if p["id"] != prof["id"]] + [prof]
    ai_profiles.save_profiles(merged)
    if key:
        ai_profiles.set_profile_key(prof["id"], key)
    if req.activate or not ai_profiles.active_profile_id():
        ai_profiles.set_active_profile(prof["id"])
    view = _profiles_view()
    view["profile"] = ai_profiles.profile_public(prof)
    if fetched_error:
        view["warning"] = f"没能自动取到模型列表（{fetched_error}），请手动填写模型名。"
    return view


@router.post("/ai-profiles/activate")
async def activate_ai_profile(req: AiProfileActivateRequest) -> dict[str, Any]:
    """指定 AI 总结用哪条档案。"""
    pid = (req.id or "").strip()
    if pid and not any(p["id"] == pid for p in ai_profiles.list_profiles()):
        raise HTTPException(status_code=404, detail="档案不存在")
    ai_profiles.set_active_profile(pid)
    return _profiles_view()


@router.delete("/ai-profiles/{pid}")
async def delete_ai_profile(pid: str) -> dict[str, Any]:
    """删掉一条档案（连同其密钥）；删的是当前档案时自动切到第一条。"""
    profiles = ai_profiles.list_profiles()
    if not any(p["id"] == pid for p in profiles):
        raise HTTPException(status_code=404, detail="档案不存在")
    ai_profiles.save_profiles([p for p in profiles if p["id"] != pid])
    ai_profiles.delete_profile_key(pid)
    if ai_profiles.active_profile_id() == pid:
        rest = ai_profiles.list_profiles()
        ai_profiles.set_active_profile(rest[0]["id"] if rest else "")
    return _profiles_view()


@router.get("/ai-profiles/{pid}/models")
async def list_profile_models(pid: str) -> dict[str, Any]:
    """实时拉取某条档案能用的型号（用户点「刷新模型」）。"""
    prof = next((p for p in ai_profiles.list_profiles() if p["id"] == pid), None)
    if prof is None:
        raise HTTPException(status_code=404, detail="档案不存在")
    models, err = await _fetch_remote_models(prof["base_url"], ai_profiles.profile_key(pid))
    if err:
        return {"ok": False, "error": err, "models": []}
    return {"ok": True, "models": models}


@router.post("/ai-profiles/test")
async def test_ai_profile(req: AiProfileTestPayload) -> dict[str, Any]:
    """探活：能不能真的完成一次最小补全（不是只 ping 通域名）。"""
    base = (req.base_url or "").strip().rstrip("/")
    key = (req.api_key or "").strip()
    model = (req.model or "").strip()
    if req.profile_id:
        prof = next(
            (p for p in ai_profiles.list_profiles() if p["id"] == req.profile_id), None
        )
        if prof is not None:
            base = base or prof["base_url"]
            key = key or ai_profiles.profile_key(prof["id"])
            model = model or str(prof["default_model"] or "")
    if not base or not model:
        raise HTTPException(status_code=400, detail="接口地址与模型名都必须填")
    return await _probe_chat(base, key, model)


@router.get("/asr-models")
async def get_asr_models() -> dict[str, Any]:
    """ASR 模型目录 + 缓存状态（只读探测，不触发下载）。

    `fallback_from`：老配置写的模型已移出目录时（如 tiny/base，均 <200MB），
    后端读取时已回退到 small，这里把「原来是什么」告诉前端，
    好让界面显示一句提示，而不是静悄悄地换掉用户的选择。
    """
    cfg = get_config()
    catalog = build_catalog(cfg.asr.cache_dir, cfg.asr.model_dir)
    result: dict[str, Any] = {"ok": True, **catalog.to_dict(), "current": cfg.asr.model_size}

    raw = ""
    try:
        import tomllib

        toml_path = active_config_path()
        if toml_path.exists():
            data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
            raw = str((data.get("asr") or {}).get("model_size") or "").strip()
    except Exception:  # noqa: BLE001 - 读不到配置不该让接口 500
        raw = ""
    if raw and raw != cfg.asr.model_size and raw not in {m.id for m in catalog.models}:
        result["fallback_from"] = raw

    # ---- 并发：配置值 vs 实际生效值（v71o，2026-11-30）----
    #
    # 用户配了 `asr.concurrency = 2`，但 CPU-only 机器上会被夹到 1
    # （并行 2 条只有 1.08x 加速，内存却从 1.1GB 涨到 2.2GB）。
    #
    # 夹值是对的，但用户看不到 —— 只知道"我配了 2 好像没生效"。
    # 原来靠启动日志刷 WARNING（一天 102 条），淹掉真问题。
    #
    # 现在把两个值一起返回，设置页可以显示「本机固定为 1（已填 2 未采纳）」
    # 并把输入框置灰，比任何日志都直观。
    try:
        from app.workers.queue import get_queue

        q = get_queue()
        result["concurrency"] = {
            "requested": int(getattr(q, "asr_concurrency_requested", cfg.asr.concurrency)),
            "effective": int(getattr(q, "asr_concurrency_effective", 1)),
            "clamped": bool(getattr(q, "asr_concurrency_clamped", False)),
            "reason": (
                "本机未启用 GPU：并行转写只会更慢且内存翻倍，固定为 1"
                if getattr(q, "asr_concurrency_clamped", False)
                else ""
            ),
        }
    except Exception:  # noqa: BLE001 - 读不到队列不该让接口 500
        result["concurrency"] = None

    return result


@router.post("/asr-model")
async def save_asr_model(req: AsrModelRequest) -> dict[str, Any]:
    """保存 ASR 模型选型（只写配置，不触发下载）。"""
    set_toml_value(active_config_path(), "asr", "model_size", req.model_size)
    store.reload()
    return {"ok": True, "model_size": get_config().asr.model_size}


@router.get("/embedding-models")
async def embedding_models() -> dict[str, Any]:
    """嵌入模型可选档位（v69i）。

    与 /asr-models 同构：返回 9 档 ASR 那样带「体积 + 推荐标注 + 是否已缓存」，
    用户 CPU-only + 大陆网络，选之前必须知道要下多大。
    """
    from app.core.embedding_models import build_catalog

    cfg = get_config()
    catalog = build_catalog(cfg.ai.embedding.model_dir, str(cfg.ai.embedding.model or ""))
    return {
        "models": [m.to_dict() for m in catalog],
        "current": str(cfg.ai.embedding.model or ""),
        "dim": int(cfg.ai.embedding.dim or 0),
        "model_dir": str(cfg.ai.embedding.model_dir or ""),
        "cached": len([m for m in catalog if m.cached]),
        "total": len(catalog),
    }


@router.post("/embedding/model")
async def save_embedding_model(req: EmbeddingModelRequest) -> dict[str, Any]:
    """切换嵌入模型（v69i）。

    **切换会清空旧向量**，这不是保守做法而是必须：
    不同模型的维度不同（512 / 768 / 1024），维度不同的向量算余弦
    不会报错，只会给出随机噪声 —— 表现为"检索结果莫名其妙"。

    清空之后用户需要重建一次向量库（`/api/settings/embeddings/rebuild`），
    所以返回体里明确告诉前端 `vectors_cleared` 的数量，让界面提示用户。
    """
    from app.core.embedding_models import MODEL_IDS

    model = (req.model or "").strip()
    if model not in MODEL_IDS:
        raise HTTPException(
            status_code=400,
            detail=f"未知嵌入模型「{model}」，可选：{', '.join(MODEL_IDS)}",
        )

    cfg = get_config()
    if model == str(cfg.ai.embedding.model or ""):
        return {"ok": True, "model": model, "changed": False, "vectors_cleared": 0}

    # **切换前必须确认目标模型已在本机落地**（v69i）。
    #
    # 这是本接口最容易造成的不可逆伤害：切换会清空 embeddings 表，
    # 如果目标模型没下载，随后的重建会全部失败 —— 用户原本能用的
    # 智能检索被废掉，而且界面"当前档"已指向新模型，看起来无法自愈。
    #
    # 所以宁可拒绝切换，也不让用户点一下就坏。
    from app.core.embedding_models import build_catalog

    catalog = build_catalog(cfg.ai.embedding.model_dir, str(cfg.ai.embedding.model or ""))
    target = next((m for m in catalog if m.id == model), None)
    if target is not None and not target.cached:
        raise HTTPException(
            status_code=400,
            detail=(
                f"「{model}」尚未下载到本机（需要 {target.size_text}）。"
                "切换会清空现有向量库，目标模型不在本机时重建必然失败 —— "
                "请先把模型放到 model_dir 下，或选择已缓存的档位。"
            ),
        )

    # 维度跟着档位一起写 —— 只改 model 不改 dim 会让新旧向量维度错配
    dim = target.dim if target is not None else int(cfg.ai.embedding.dim or 512)
    from app.core.config import active_config_path, set_toml_value

    path = active_config_path()
    set_toml_value(path, "ai.embedding", "model", model)
    # 传 int（v70aq）：以前 `str(dim)` → 写出 `dim = "512"`，类型是 str。
    # 下游会拿它跟向量实际维度比（len(vec)），字符串比较必然不等，
    # 只是碰巧被 `_as_int` 兜住了才没出事。
    set_toml_value(path, "ai.embedding", "dim", int(dim))
    store.reload()

    # 清空旧向量（维度已变，留着必然算出垃圾）
    cleared = 0
    try:
        from app.core.db import get_db

        db = get_db()
        row = db.query_one("SELECT COUNT(*) AS n FROM embeddings")
        # Row 是 sqlite3.Row，只支持下标不支持 .get —— 用下标 + 兜底
        cleared = int(row["n"]) if row is not None else 0

        def _clear_embeddings(conn: Any) -> None:
            conn.execute("DELETE FROM embeddings")

        # **必须丢线程池**（v71b R7）：`db.write()` 同步阻塞最长 120 秒。
        #
        # 这处比其它几处更要紧：`DELETE FROM embeddings` **不带 WHERE**，
        # 是全表删。用户换过几次模型后表里可能有几万行，这个事务本身
        # 就可能跑几十秒（还要写 WAL）。在 `async def` 里直接调
        # = 那几十秒里整个事件循环冻着，所有接口（含 /api/health）无响应。
        #
        # 注意：包线程池只解决"不冻事件循环"，**不解决"删几万行很慢"**。
        # 要更快得改成分批删（`DELETE ... LIMIT N` 循环）或 DROP+重建，
        # 那是逻辑改动，风险另算，本轮不动。
        await asyncio.to_thread(db.write, _clear_embeddings)
    except Exception:  # noqa: BLE001 - 清空失败不该让切换回滚（配置已写）
        cleared = -1

    return {
        "ok": True,
        "model": model,
        "dim": dim,
        "changed": True,
        "vectors_cleared": cleared,
        "need_rebuild": cleared != 0,
    }


@router.get("/providers")
async def providers() -> dict[str, Any]:
    """Provider 健康状态。

    v34：不再返回 `cli` 字段 —— workbuddy（codebuddy CLI）链路已整体移除，
    `cli_locator` 也一并删了。
    """
    return get_router().health()


@router.post("/provider")
async def switch_provider(req: ProviderRequest) -> dict[str, Any]:
    """v58：全局 provider 页签已去掉 —— 本地/API 由提取链自己决定。

    保留 410 壳而非 404，给旧 exe 缓存的前端页面明确指引。
    """
    raise HTTPException(
        status_code=410,
        detail="全局 provider 切换已废弃：请在「提取模型」旁选「本地 / API」；创作链固定走 API。",
    )


@router.post("/provider/reset")
async def reset_provider() -> dict[str, Any]:
    """v58：同 switch_provider，保留壳兼容旧前端。"""
    raise HTTPException(
        status_code=410,
        detail="该入口已废弃：接口问题请在「创作模型 → 接口设置」里检验或切换档案。",
    )


@router.post("/auto-fallback")
async def set_auto_fallback(req: AutoFallbackRequest) -> dict[str, Any]:
    store.set_runtime(auto_fallback=req.enabled)
    return {"ok": True, "auto_fallback": req.enabled}


@router.post("/auto-start-ollama")
async def set_auto_start_ollama(req: AutoFallbackRequest) -> dict[str, Any]:
    """切到 ollama / 启动时是否自动拉起本机 ollama 进程。"""
    store.set_runtime(auto_start_ollama=req.enabled)
    return {"ok": True, "auto_start_ollama": req.enabled}


class OllamaSettingsRequest(BaseModel):
    model: str = ""
    # 新：按链保存（kind + provider + model + think）
    kind: str = ""
    provider: str = ""
    think: bool | None = None
    # v46：思考强度（low/medium/high/xhigh/max）。比布尔 think 细，
    # 前端按模型能力列出可用档位；ollama 只认开/关，由后端映射。
    effort: str | None = None
    model_extract: str | None = None
    model_create: str | None = None
    think_extract: bool | None = None
    think_create: bool | None = None


@router.get("/ollama")
async def get_ollama_settings() -> dict[str, Any]:
    """本地模型设置：当前值 + 已装模型列表（采集区 / 加工区就地控件用）。"""
    import httpx

    cfg = get_config()
    o = cfg.ai.ollama
    root = o.base_url.replace("/v1", "").rstrip("/")
    models: list[str] = []
    err = ""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{root}/api/tags")
        # 去掉 :latest 这类 tag，只留短名 —— 配置里写的也是短名
        models = sorted(
            {
                m.get("name", "").split(":")[0]
                for m in resp.json().get("models", [])
                if m.get("name")
            }
        )
    except Exception as exc:  # noqa: BLE001 - ollama 没起也要能打开设置页
        err = str(exc)[:120]
    return {
        "ok": not err,
        "error": err,
        "models": models,
        "model": o.model,
        "model_extract": o.model_extract,
        "model_create": o.model_create,
        "think_extract": o.think_extract,
        "think_create": o.think_create,
    }


@router.post("/ollama")
async def save_ollama_settings(req: OllamaSettingsRequest) -> dict[str, Any]:
    """保存本地模型选择与思考开关（写 config.toml，store.reload 热生效，无需重启）。"""
    from app.core.config import active_config_path, set_toml_value

    toml_path = active_config_path()
    if req.model:
        set_toml_value(toml_path, "ai.ollama", "model", req.model.strip())
    if req.model_extract is not None:
        set_toml_value(
            toml_path, "ai.ollama", "model_extract", req.model_extract.strip()
        )
    if req.model_create is not None:
        set_toml_value(toml_path, "ai.ollama", "model_create", req.model_create.strip())
    if req.think_extract is not None:
        set_toml_value(
            toml_path,
            "ai.ollama",
            "think_extract",
            "true" if req.think_extract else "false",
            raw=True,
        )
    if req.think_create is not None:
        set_toml_value(
            toml_path,
            "ai.ollama",
            "think_create",
            "true" if req.think_create else "false",
            raw=True,
        )
    store.reload()
    o = get_config().ai.ollama
    return {
        "ok": True,
        "model": o.model,
        "model_extract": o.model_extract,
        "model_create": o.model_create,
        "think_extract": o.think_extract,
        "think_create": o.think_create,
    }


# v57：内置的「API 模型预设」已删除。
# 以前这张表写死在代码里（doubao-* / deepseek-*），用户既改不了，也看不出
# 哪些型号早就下线 —— 实测 doubao-1-5-pro-32b 直接 404，AI 总结全军覆没。
# 现在可选型号全部来自用户在「接口设置」里添加的**接口档案**（app/core/ai_profiles.py）。


def _hidden_models() -> list[str]:
    """用户删掉的模型名（v47）。

    老版本里内置预设是代码常量，删了下次启动又会冒出来，所以「删除」的
    语义是**隐藏**（记进 `ai.hidden_models`）。v57 起型号来自接口档案，
    这个键只用于过滤档案里用户明确删掉的型号，保留以兼容老配置。
    """
    import tomllib

    try:
        data = tomllib.loads(active_config_path().read_text(encoding="utf-8"))
        raw = (data.get("ai") or {}).get("hidden_models") or []
        return [str(x).strip() for x in raw if str(x).strip()]
    except Exception:  # noqa: BLE001 - 读不到就当没删过
        return []


def _write_hidden_models(models: list[str]) -> None:
    import json as _json

    uniq: list[str] = []
    for m in models:
        m = str(m).strip()
        if m and m not in uniq:
            uniq.append(m)
    set_toml_value(
        active_config_path(),
        "ai",
        "hidden_models",
        _json.dumps(uniq, ensure_ascii=False),
        raw=True,
    )


def _custom_models() -> list[str]:
    """用户添加过的模型名（v47）。

    为什么不用内置预设表：预设是死的，用户从平台上抄来的型号（如
    doubao-seed-2-1-pro-260915）必须能记住，也要能删掉。
    存在 config.toml 的 `ai.custom_models` 数组里，跟着配置一起备份。
    """
    import tomllib

    try:
        data = tomllib.loads(active_config_path().read_text(encoding="utf-8"))
        raw = (data.get("ai") or {}).get("custom_models") or []
        return [str(x).strip() for x in raw if str(x).strip()]
    except Exception:  # noqa: BLE001 - 读不到就当没加过
        return []


def _write_custom_models(models: list[str]) -> None:
    """写回 ai.custom_models；空列表时写 `[]`（保留键，语义明确）。"""
    import json as _json

    uniq: list[str] = []
    for m in models:
        m = str(m).strip()
        if m and m not in uniq:
            uniq.append(m)
    set_toml_value(
        active_config_path(),
        "ai",
        "custom_models",
        _json.dumps(uniq, ensure_ascii=False),
        raw=True,
    )


async def _models_for(name: str, cfg: Any) -> tuple[list[str], str]:
    """列某个 provider 可选的模型。

    ollama → 读本机 /api/tags（装了什么列什么）；
    openai_compat → 内置预设 + 当前配置里用过的型号（允许手输任意型号）。
    """
    seg = cfg.ai.ollama if name == "ollama" else cfg.ai.openai_compat
    if name == "ollama":
        root = (seg.base_url or "").replace("/v1", "").rstrip("/")
        try:
            import httpx

            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{root}/api/tags")
            return (
                sorted(
                    {
                        str(m.get("name", "")).split(":")[0]
                        for m in resp.json().get("models", [])
                        if m.get("name")
                    }
                ),
                "",
            )
        except Exception as exc:  # noqa: BLE001
            return [], str(exc)[:120]

    hidden = set(_hidden_models())
    prof = ai_profiles.active_profile()
    if prof is None:
        # 没有档案就别装作有型号可选 —— 前端据此引导用户去「接口设置」
        return [], "还没有添加接口：请在「接口设置」里填写接口地址、密钥和模型。"
    models = [
        str(m).strip()
        for m in (prof.get("models") or [])
        if str(m).strip() and str(m).strip() not in hidden
    ]
    # 老数据兼容：`ai.custom_models` 里记过、但档案里没有登记的型号也列出来
    for m in reversed(_custom_models()):
        if m and m not in models and m not in hidden:
            models.insert(0, m)
    default = str(prof.get("default_model") or "").strip()
    if default and default not in models and default not in hidden:
        models.insert(0, default)
    return models, ""


def _chain_provider(cfg: Any, kind: str) -> str:
    """某条链实际用哪个 provider —— 委托到唯一真相源。

    v73：这里曾与 `AIService._provider` 各写一份硬编码，且 docstring
    与代码互相矛盾（注释说两条链都 API、代码写死 extract=ollama）。
    用户写 `provider_extract` 后接口返回 200 却不生效 —— 假开关。
    现在两处都调 `resolve_chain_provider()`，物理上不可能再分家。
    """
    from app.core.config import resolve_chain_provider

    return resolve_chain_provider(cfg, kind)


# ---------------------------------------------------------------- 本地模型（v46）
class OllamaPullRequest(BaseModel):
    name: str


# 拉取任务进度（进程内）；单机单用户够用，重启即清空
_OLLAMA_PULLS: dict[str, dict[str, Any]] = {}


def _ollama_models_dir() -> str:
    """ollama 模型仓库目录：优先环境变量 OLLAMA_MODELS，否则用户目录下的默认位置。"""
    import os
    from pathlib import Path as _P

    env = os.environ.get("OLLAMA_MODELS")
    if env:
        return env
    return str(_P.home() / ".ollama" / "models")


@router.get("/ollama/status")
async def ollama_status() -> dict[str, Any]:
    """本地模型（ollama）的各类情况（v46 看板「本地模型设置」用）。

    与 `/ollama` 的区别：那个只返回「当前配置 + 型号名」，给就地控件用；
    这个要回答「本地模型现在到底是什么状态」：
      服务在不在跑 / 什么版本 / 装了哪些模型 / 各模型多大、多少参数、
      什么量化 / 存在哪 / 是否开机自启。
    """
    import httpx

    cfg = get_config()
    seg = cfg.ai.ollama
    root = (seg.base_url or "").replace("/v1", "").rstrip("/")
    out: dict[str, Any] = {
        "base_url": root,
        "auto_start": bool(cfg.ai.auto_start_ollama),
        # ollama 的模型仓库目录（不是 embedding 的模型目录 —— 之前接错了字段，
        # 面板上会显示成 bge 的路径，让人以为本地大模型存在那儿）。
        "model_dir": _ollama_models_dir(),
        "running": False,
        "version": "",
        "models": [],
        "error": "",
    }
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            v = await client.get(f"{root}/api/version")
            if v.status_code == 200:
                out["running"] = True
                out["version"] = str((v.json() or {}).get("version") or "")
            t = await client.get(f"{root}/api/tags")
            if t.status_code == 200:
                raw = (t.json() or {}).get("models") or []
                models = []
                for m in raw:
                    d = m.get("details") or {}
                    models.append(
                        {
                            "name": str(m.get("name") or ""),
                            "size": int(m.get("size") or 0),
                            "size_text": _fmt_size(int(m.get("size") or 0)),
                            "family": str(d.get("family") or ""),
                            "params": str(d.get("parameter_size") or ""),
                            "quant": str(d.get("quantization_level") or ""),
                            "modified": str(m.get("modified_at") or ""),
                        }
                    )
                models.sort(key=lambda x: str(x["name"]))
                out["models"] = models
                out["running"] = True
    except Exception as exc:  # noqa: BLE001 - 没装/没启动都走这里
        out["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return out


def _fmt_size(n: int) -> str:
    if n <= 0:
        return "—"
    gb = n / (1024**3)
    if gb >= 1:
        return f"{gb:.1f} GB"
    return f"{n / (1024**2):.0f} MB"


@router.post("/ollama/pull")
async def ollama_pull(req: OllamaPullRequest) -> dict[str, Any]:
    """拉取一个本地模型（后台任务，前端轮询 `/ollama/pull/{id}` 看进度）。

    为什么要后台任务：一个 7B 模型动辄 4GB，下载几分钟到几十分钟，
    同步请求必然超时。这里起一个线程跑 ollama 的流式接口，
    把每次进度写进内存表。
    """
    import threading
    import uuid

    import httpx

    name = (req.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="模型名不能为空")
    cfg = get_config()
    root = (cfg.ai.ollama.base_url or "").replace("/v1", "").rstrip("/")

    task_id = uuid.uuid4().hex[:12]
    _OLLAMA_PULLS[task_id] = {
        "id": task_id,
        "name": name,
        "status": "running",
        "percent": 0,
        "detail": "准备下载…",
        "error": "",
        "done": False,
    }

    def worker() -> None:
        rec = _OLLAMA_PULLS[task_id]
        try:
            # v58 / T2.7：原来 timeout=None —— 网络挂死会让这个裸
            # threading.Thread 永久占着，任务永远显示"下载中"。
            # 流式拉取要给足读超时（大模型几 GB），但不能无限等。
            with httpx.Client(
                timeout=httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
            ) as client, client.stream(
                "POST", f"{root}/api/pull", json={"name": name, "stream": True}
            ) as r:
                if r.status_code != 200:
                    rec.update(status="failed", error=f"HTTP {r.status_code}", done=True)
                    return
                for line in r.iter_lines():
                    if not line:
                        continue
                    try:
                        import json as _json

                        d = _json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    total = int(d.get("total") or 0)
                    done_b = int(d.get("completed") or 0)
                    if total:
                        rec["percent"] = min(99, int(done_b * 100 / total))
                    if d.get("status"):
                        rec["detail"] = str(d["status"])[:40]
                    if d.get("error"):
                        rec.update(status="failed", error=str(d["error"])[:200], done=True)
                        return
            rec.update(status="done", percent=100, detail="下载完成", done=True)
        except Exception as exc:  # noqa: BLE001
            rec.update(status="failed", error=f"{type(exc).__name__}: {str(exc)[:180]}", done=True)

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "task": _OLLAMA_PULLS[task_id]}


@router.get("/ollama/pull/{task_id}")
async def ollama_pull_status(task_id: str) -> dict[str, Any]:
    rec = _OLLAMA_PULLS.get(task_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="任务不存在（可能已重启）")
    return rec


@router.get("/ai-model")
async def get_ai_model_settings() -> dict[str, Any]:
    """就地模型控件的数据源：**按链路分别返回** provider / 模型 / 思考开关。

    两条链可以各用各的 provider（提取走本机 ollama 免费求快、创作走 API
    求质量），所以 models 也必须按该链自己的 provider 去列 —— 否则会出现
    「本地链却只看到 API 型号」这种对不上的情况。
    """
    # v58：同 _profiles_view —— 读入口兜底迁移，保证老配置第一次打开就能用
    ai_profiles.ensure_legacy_migrated()
    cfg = get_config()
    chains: dict[str, Any] = {}
    err = ""
    prof = ai_profiles.active_profile()
    prof_public = ai_profiles.profile_public(prof) if prof else None
    for kind in ("extract", "create"):
        name = _chain_provider(cfg, kind)
        models, e = await _models_for(name, cfg)
        err = err or e
        seg = cfg.ai.ollama if name == "ollama" else cfg.ai.openai_compat
        if kind == "create":
            # 创作链的模型来自**接口档案**（用户自己填的），不再读老配置字段
            model = str((prof or {}).get("default_model") or "")
            think = bool(seg.think_create)
        else:
            model = (seg.model_extract or seg.model) or ""
            think = bool(seg.think_extract)
        chains[kind] = {
            "provider": name,
            "provider_label": "本地" if name == "ollama" else "API",
            "models": models,
            "model": model,
            "think": think,
            "think_supported": name == "ollama",
            # v46：思考强度。ollama 只支持开/关（映射成 low / off），
            # API 模型给五档 —— 前端按 efforts 渲染，不自己猜。
            "effort": _chain_effort(cfg, kind),
            "efforts": (
                ["low", "medium", "high", "xhigh", "max"]
                if name != "ollama"
                else ["off", "low"]
            ),
            # v73：分链覆盖现在真的生效了 —— 告诉前端这条链是不是
            # 显式设过（false = 跟随全局 ai.provider）
            "override": bool(str(getattr(cfg.ai, f"provider_{kind}", "") or "").strip()),
            "error": e,
            "profile": prof_public if kind == "create" else None,
        }

    # 两个 provider 各自的可选型号（前端在控件里就地切「本地 / API」时要现拿）
    available: dict[str, Any] = {}
    for pname in ("ollama", "openai_compat"):
        plist, perr = await _models_for(pname, cfg)
        pseg = cfg.ai.ollama if pname == "ollama" else cfg.ai.openai_compat
        available[pname] = {
            "label": "本地" if pname == "ollama" else "API",
            "models": plist,
            "error": perr,
            "default_model": (
                str((prof or {}).get("default_model") or "")
                if pname == "openai_compat"
                else pseg.model
            ),
        }

    return {
        "ok": not err,
        "error": err,
        "provider": get_router().current_name or cfg.ai.provider,
        "chains": chains,
        "providers": available,
        # v57：用户自建的接口档案，「创作模型」面板直接用它渲染
        "profile": prof_public,
    }


EFFORT_LEVELS = ("off", "low", "medium", "high", "xhigh", "max")


def _chain_effort(cfg: Any, kind: str) -> str:
    """某条链当前生效的思考强度（v46）。

    读取顺序：分链配置 → 全局 `ai.reasoning_effort` → 回 `auto`。
    兼容老值 `auto`（表示"让模型自己决定"）。
    """
    seg = cfg.ai.ollama if _chain_provider(cfg, kind) == "ollama" else cfg.ai.openai_compat
    per = str(
        (getattr(seg, "effort_create", "") if kind == "create" else getattr(seg, "effort_extract", ""))
        or ""
    ).strip()
    if per:
        return per
    return str(getattr(cfg.ai, "reasoning_effort", "") or "auto").strip() or "auto"


@router.post("/ai-model")
async def save_ai_model_settings(req: OllamaSettingsRequest) -> dict[str, Any]:
    """保存某条链的模型 / 思考开关（写 config.toml，热生效）。

    v57 起两条链的 provider 是**写死的**（AI 总结→外接 API，采集区→本地），
    所以这里只保存「用哪个模型 / 要不要思考 / 思考强度」：

      · 创作链的模型写进**接口档案**的 `default_model`（不再写 model_create）；
      · 提取链的模型写 `ai.ollama.model_extract`。

    前端若试图把创作链切到 ollama（或把采集链切到 API），直接 400 拒绝并
    说明原因 —— 默默接受再忽略，比拒绝更糟：用户会以为切换生效了。
    """
    from app.core.config import active_config_path, set_toml_value

    toml_path = active_config_path()
    kind = (req.kind or "").strip()

    if kind == "create":
        provider = (req.provider or "").strip()
        if provider and provider != "openai_compat":
            raise HTTPException(
                status_code=400,
                detail="AI 总结只走外接 API：本地模型写不出够用的摘要质量。",
            )
        prof = ai_profiles.active_profile()
        if prof is None:
            raise HTTPException(
                status_code=400,
                detail="还没有添加接口：请先在「接口设置」里添加接口地址、密钥和模型。",
            )
        model = (req.model or "").strip()
        if model:
            ai_profiles.set_default_model(str(prof["id"]), model)
        if req.think is not None:
            set_toml_value(
                toml_path,
                "ai.openai_compat",
                "think_create",
                "true" if req.think else "false",
                raw=True,
            )
        if req.effort:
            eff = str(req.effort).strip().lower()
            if eff in EFFORT_LEVELS:
                set_toml_value(toml_path, "ai.openai_compat", "effort_create", eff)
        store.reload()
        return await get_ai_model_settings()

    if kind == "extract":
        # ## v71x：提取链按 `_chain_provider` 决定读写哪个配置段
        #
        # 用户定的分工是「创作走 API、其余走本地 ollama」，但**允许**手动
        # 把提取链切到 API（灵活性保留）。
        #
        # 关键：**写入必须和读取用同一个判定**。读取走
        # `_chain_effort` → `_chain_provider(cfg, kind)`，而
        # `_chain_provider` 只看 kind、不看请求参数。如果这里按
        # `req.provider` 决定写哪个段，就会出现"写进 ai.openai_compat、
        # 读却去 ai.ollama 找" → 界面永远显示 auto。
        #
        # 所以这里也走 `_chain_provider`，保证写读同源。
        requested = (req.provider or "").strip()
        if requested and requested not in ("ollama", "openai_compat"):
            raise HTTPException(
                status_code=400, detail="provider 只能是 ollama 或 openai_compat"
            )
        # v73：原来写死 `stored = _chain_provider(...)`，完全忽略 req.provider ——
        # 界面切了返回 200、实际链路不变，是个假开关。
        # 现在显式传值就写它；没传则跟随全局（resolve_chain_provider 的语义）。
        stored = requested or _chain_provider(get_config(), "extract")
        set_toml_value(toml_path, "ai", "provider_extract", stored)
        use_local = stored == "ollama"
        seg = "ai.ollama" if use_local else "ai.openai_compat"
        model = (req.model or "").strip()
        if model:
            if use_local:
                set_toml_value(toml_path, "ai.ollama", "model_extract", model)
            else:
                prof = ai_profiles.active_profile()
                if prof is not None:
                    ai_profiles.set_default_model(str(prof["id"]), model)
        if req.think is not None:
            set_toml_value(
                toml_path, seg, "think_extract", "true" if req.think else "false", raw=True
            )
        if req.effort:
            eff = str(req.effort).strip().lower()
            if eff in EFFORT_LEVELS:
                set_toml_value(toml_path, seg, "effort_extract", eff)
        store.reload()
        return await get_ai_model_settings()

    # 老写法（双字段一次性保存）：只为兼容老前端/老脚本，
    # provider 仍按写死的链路解释 —— 提取写本地、创作写接口档案。
    if req.model_extract is not None:
        set_toml_value(toml_path, "ai.ollama", "model_extract", req.model_extract.strip())
    if req.model_create is not None:
        prof = ai_profiles.active_profile()
        if prof is not None and req.model_create.strip():
            ai_profiles.set_default_model(str(prof["id"]), req.model_create.strip())
    if req.think_extract is not None:
        set_toml_value(
            toml_path,
            "ai.ollama",
            "think_extract",
            "true" if req.think_extract else "false",
            raw=True,
        )
    if req.think_create is not None:
        set_toml_value(
            toml_path,
            "ai.openai_compat",
            "think_create",
            "true" if req.think_create else "false",
            raw=True,
        )

    store.reload()
    return await get_ai_model_settings()


# ---------------------------------------------------------------- 自定义组件（v46）
class ComponentPathRequest(BaseModel):
    key: str
    path: str


class ComponentVersionRequest(BaseModel):
    """多版本共存：装/切/停（v69j）。

    `version` 必须是 `list_versions()` 返回的 id —— 那是唯一合法来源，
    不接受任意字符串（否则能借版本名做路径穿越）。
    """

    key: str
    version: str
    #: 装完是否立刻切换为生效版本。用户点"下载"的意图就是要用它，
    #: 默认 True；显式传 false 则只装不切（备用版本先在库里备着）。
    switch: bool = True


class CustomComponentRequest(BaseModel):
    name: str
    path: str
    desc: str = ""


# v48：路径存取挪到 core 层（service 层的下载安装也要写它，
# 反向 import 路由层会形成循环依赖）。
from app.core.component_paths import (  # noqa: E402
    load_component_paths as _load_component_paths,
    save_component_paths as _save_component_paths,
)


@router.post("/components/path")
async def set_component_path(req: ComponentPathRequest) -> dict[str, Any]:
    """为某个内置组件指定自定义可执行路径（v46「组件可选 + 自定义」）。

    为什么需要：yt-dlp / ffmpeg 未必在 PATH 里（绿色版、便携版很常见），
    以前只能显示「未找到」而没有补救手段。
    """
    from pathlib import Path

    key = (req.key or "").strip()
    path = (req.path or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="缺少组件名")
    if path and not Path(path).exists():
        raise HTTPException(status_code=400, detail="该路径不存在")
    data = _load_component_paths()
    if path:
        data[key] = path
    else:
        data.pop(key, None)  # 传空 = 清除自定义，回到自动探测
    _save_component_paths(data)
    return {"ok": True, "paths": data}


@router.post("/components/custom")
async def add_custom_component(req: CustomComponentRequest) -> dict[str, Any]:
    """添加一个自定义组件（名字 + 可执行路径），与内置组件一起检测。

    用途：用户自己装了别的工具（如 stable-ts、ffprobe），
    想在同一个地方看到它是否可用。
    """
    from pathlib import Path

    name = (req.name or "").strip()
    path = (req.path or "").strip()
    if not name or not path:
        raise HTTPException(status_code=400, detail="名字与路径都要填")
    if not Path(path).exists():
        raise HTTPException(status_code=400, detail="该路径不存在")
    data = _load_component_paths()
    data[f"custom:{name}"] = path
    _save_component_paths(data)
    return {"ok": True}


@router.post("/components/custom/remove")
async def remove_custom_component(req: ComponentPathRequest) -> dict[str, Any]:
    data = _load_component_paths()
    data.pop((req.key or "").strip(), None)
    _save_component_paths(data)
    return {"ok": True}


# ---- 多版本共存（v69j）------------------------------------------------
#
# 三个端点分工：
#   GET  /components/versions?key=yt-dlp   列版本（带 installed / active）
#   POST /components/version/install       下载安装（后台线程 + 可停）
#   POST /components/version/cancel        停止下载
#   GET  /components/download?key=yt-dlp   读下载进度（前端 500ms 轮询）
#
# 「下载」这个动作以前明确不做（组件页底部写着"请在系统层完成"），
# 但它和"多版本共存"互相矛盾：系统层装第二次会覆盖第一次，
# 用户没法同时留两个版本。所以下载必须自己实现。


@router.get("/components/versions")
async def list_component_versions(key: str = "") -> dict[str, Any]:
    """某个组件的可选版本清单。

    只允许 yt-dlp / ffmpeg 两个能自动下载的组件。
    转写/嵌入模型有各自的模型目录接口（`/asr-models` / `/embedding-models`），
    走那条路，别混进来 —— 模型是"下载到缓存目录"，可执行文件是"装到独立版本目录"，
    两种语义混在一起会让目录结构和清理逻辑都变复杂。
    """
    from app.services import component_install as ci

    k = (key or "").strip()
    if k not in ("yt-dlp", "ffmpeg"):
        raise HTTPException(status_code=400, detail="该组件不支持多版本管理")
    return {
        "key": k,
        "versions": [v.to_dict() for v in ci.list_versions(k)],
        "active": ci.active_exe(k),
        "root": str(ci.components_root() / k),
        "note": ci.platform_note(),
    }


@router.post("/components/version/install")
async def install_component_version(req: ComponentVersionRequest) -> dict[str, Any]:
    """下载并安装某版本；装完默认立刻切过去。

    接口是**非阻塞**的：真下载可能几十秒（ffmpeg ~80MB），
    同步等会让请求超时、界面像卡死。进度走 `/components/download` 轮询。
    """
    from app.services import component_install as ci

    k = (req.key or "").strip()
    v = (req.version or "").strip()
    if k not in ("yt-dlp", "ffmpeg"):
        raise HTTPException(status_code=400, detail="该组件不支持多版本管理")

    known = {x.id for x in ci.list_versions(k)}
    if v not in known:
        raise HTTPException(status_code=400, detail=f"未知版本：{v}")

    # 已有下载在跑就拒绝第二个 —— 同组件并发下载会争同一个 .part 文件
    cur = ci.current_download(k)
    if cur and cur.get("state") == "running":
        return {"ok": False, "error": "该组件已有下载在进行，请先等待或停止", "busy": True}

    return ci.start_install(k, v, switch=bool(req.switch))


@router.post("/components/version/cancel")
async def cancel_component_download(req: ComponentPathRequest) -> dict[str, Any]:
    """停止下载。半成品文件会被删掉（不留半截 exe）。"""
    from app.services import component_install as ci

    return ci.cancel_download((req.key or "").strip())


@router.get("/components/download")
async def component_download_progress(key: str = "") -> dict[str, Any]:
    """读下载进度。没有下载在跑时 `download` 为 null。

    前端每 500ms 轮一次；轮不到东西就停（不无限轮）。
    """
    from app.services import component_install as ci

    return {"download": ci.current_download((key or "").strip())}


@router.post("/components/version/activate")
async def activate_component_version(req: ComponentVersionRequest) -> dict[str, Any]:
    """把某个**已装**版本设为生效版本。

    不重启也能生效：`ytdlp.find_bin()` 每次调用都重新读配置。
    ffmpeg 同理（`_ffmpeg_dir()` 也现读）。所以正常情况不需要重启；
    只有在打包版里刚下载完就要用、而某些模块在启动时缓存了路径时才需要，
    届时返回 `restart_required` 让前端提示。
    """
    from app.services import component_install as ci

    k = (req.key or "").strip()
    if k not in ("yt-dlp", "ffmpeg"):
        raise HTTPException(status_code=400, detail="该组件不支持多版本管理")
    r = ci.set_active(k, (req.version or "").strip())
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=str(r.get("error") or "切换失败"))
    return r


class ForgetModelRequest(BaseModel):
    model: str


@router.post("/ai-model/forget")
async def forget_model(req: ForgetModelRequest) -> dict[str, Any]:
    """把一个模型从可选列表里删掉（v47；v57 改为作用于接口档案）。

    三件事一起做：
      1. 从 `ai.custom_models` 移除（老数据兼容）；
      2. 从**所有接口档案**的 models 里移除（v57 起型号的真来源）；
      3. 若某条档案正拿它当默认模型，把默认改成剩下的第一个
         （否则列表里没了、配置里还指着它，下次调用会用个"看不见"的型号）。
    """
    model = (req.model or "").strip()
    if not model:
        raise HTTPException(status_code=400, detail="缺少模型名")
    _write_custom_models([m for m in _custom_models() if m != model])

    removed_from: list[str] = []
    profiles = ai_profiles.list_profiles()
    changed = False
    for prof in profiles:
        models = list(prof.get("models") or [])
        if model in models:
            prof["models"] = [m for m in models if m != model]
            removed_from.append(prof["id"])
            changed = True
        if str(prof.get("default_model") or "") == model:
            prof["models"] = [m for m in prof.get("models") or [] if m != model]
            prof["default_model"] = (prof["models"] or [""])[0]
            changed = True
    if changed:
        ai_profiles.save_profiles(profiles)

    cleared: list[str] = []
    for field, section in (
        ("model", "ai.openai_compat"),
        ("model_create", "ai.openai_compat"),
        ("model_extract", "ai.ollama"),
    ):
        seg = (
            get_config().ai.ollama if field == "model_extract" else get_config().ai.openai_compat
        )
        if str(getattr(seg, field, "") or "").strip() == model:
            set_toml_value(active_config_path(), section, field, "")
            cleared.append(field)
    store.reload()
    return {
        "ok": True,
        "model": model,
        "cleared": cleared,
        "profiles": removed_from,
    }


@router.post("/ai-model/autofix")
async def autofix_ai_model() -> dict[str, Any]:
    """一键修正：按当前接口档案里的模型顺序逐个探活，第一个能用的设为默认。

    为什么需要（上一轮 10 实例测验暴露的 P0）：
      用户从平台抄来的型号经常过期（如 doubao-1-5-pro-32b 已下线），
      报错是 404 "model does not exist"，但界面只显示「生成失败」。
      这里让用户点一下就把默认模型换成本档案里**真能跑**的那个，
      不用自己去猜哪个型号还活着。
    """
    prof = ai_profiles.active_profile()
    if prof is None:
        raise HTTPException(
            status_code=400,
            detail="还没有添加接口：请先在「接口设置」里添加接口地址、密钥和模型。",
        )
    base = str(prof.get("base_url") or "")
    key = ai_profiles.profile_key(prof["id"])
    tried: list[dict[str, Any]] = []
    for model in list(prof.get("models") or []):
        r = await _probe_chat(base, key, str(model))
        tried.append(
            {"model": str(model), "ok": bool(r.get("ok")), "error": str(r.get("error") or "")}
        )
        if r.get("ok"):
            ai_profiles.set_default_model(prof["id"], str(model))
            store.reload()
            return {"ok": True, "model": str(model), "tried": tried}
    return {
        "ok": False,
        "error": "这套接口里没有能用的模型：请检查地址与密钥，或在「接口设置」里补充正确的型号。",
        "tried": tried,
    }


@router.get("/log-path")
async def get_log_path() -> dict[str, Any]:
    """当前进程实际在写的日志文件（v58 / v59）。

    用户反馈「软件运行竟然没产生日志」：日志本来在 `data/logs/app.log`，
    但 data_dir 为空时会落到 `~/.secondbrain/data`，用户根本不知道去哪找。
    现在三处都写：数据目录、程序目录、**D 层（<vault>/_reports/logs）**，
    设置页给出准确路径 + 一键打开，并标注每份日志属于哪一处。
    """
    from app.desktop import d_layer_log_dir, log_targets

    cfg = get_config()
    d_dir = d_layer_log_dir(cfg)
    paths = [str(x) for x in log_targets(cfg.data_dir, d_dir)]
    try:
        from app.core.config import PROJECT_ROOT

        program_dir = (Path(PROJECT_ROOT) / "logs").resolve()
    except Exception:  # noqa: BLE001
        program_dir = None
    info = []
    for raw in paths:
        path = Path(raw)
        role = "数据目录"
        try:
            if d_dir is not None and path.parent.resolve() == Path(d_dir).resolve():
                role = "D 层（库内）"
            elif program_dir is not None and path.parent.resolve() == program_dir:
                role = "程序目录"
        except OSError:
            role = ""
        try:
            info.append(
                {
                    "path": raw,
                    "role": role,
                    "exists": path.is_file(),
                    "size": path.stat().st_size if path.is_file() else 0,
                }
            )
        except OSError:
            info.append({"path": raw, "role": role, "exists": False, "size": 0})
    return {"ok": True, "logs": info, "dir": str(Path(paths[0]).parent) if paths else ""}


@router.post("/open-log-dir")
async def open_log_dir() -> dict[str, Any]:
    """在资源管理器里打开日志所在文件夹（v58）。"""
    import os
    import subprocess
    import sys

    cfg = get_config()
    from app.desktop import d_layer_log_dir, log_targets

    paths = [Path(x) for x in log_targets(cfg.data_dir, d_layer_log_dir(cfg))]
    target = (paths[0].parent if paths else Path(cfg.data_dir) / "logs")
    try:
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(target)])  # noqa: S603,S607
        return {"ok": True, "dir": str(target)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "dir": str(target)}


@router.post("/open-vault-dir")
async def open_vault_dir(req: VaultDirRequest) -> dict[str, Any]:
    """在资源管理器里打开笔记库的四层目录（v60 用户要求）。

    A 层原素材 `01_Inbox`、B 层提炼 `02_Processed`、C 层原创 `03_Notes`、
    D 层日志 `_reports`（以及 `_reports/logs`）。目录不存在时先建出来
    （首次运行也点得开），再交给系统文件管理器。
    """
    import os
    import subprocess
    import sys

    from app.core.config import get_config as _get_cfg

    cfg = _get_cfg()
    key = (req.layer or "").strip().lower()
    mapping = {
        "inbox": cfg.vault.dir("inbox"),
        "a": cfg.vault.dir("inbox"),
        "processed": cfg.vault.dir("processed"),
        "b": cfg.vault.dir("processed"),
        "notes": cfg.vault.dir("notes"),
        "c": cfg.vault.dir("notes"),
        "reports": cfg.vault.dir("reports"),
        "d": cfg.vault.dir("reports"),
        "logs": cfg.vault.dir("reports") / "logs",
        "assets": cfg.vault.dir("assets"),
        "archive": cfg.vault.dir("archive"),
        "vault": Path(cfg.vault.path),
    }
    target = mapping.get(key)
    if target is None:
        raise HTTPException(status_code=400, detail=f"未知的目录：{req.layer}")
    try:
        Path(target).mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(target)])  # noqa: S603,S607
        return {"ok": True, "dir": str(target), "layer": key}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "dir": str(target), "layer": key}


@router.get("/components")
async def get_components() -> dict[str, Any]:
    """外部组件的**真实**状态（v45：组件区从只读展示改为可点击 + 自动获取）。

    以前组件页读的是 `/api/settings` 里根本不存在的字段
    （`ytdlp_ready` / `ffmpeg_ready` / `asr_ready`），三行全部显示
    「待后端支持」—— 等于一块假控件。

    这里真实探测：
    - `yt-dlp` / `ffmpeg`：先看 PATH，再看配置的 `bin_dir`；
      找到就跑一次 `--version` 拿版本号（8 秒超时，失败不影响 ready 判定）；
    - `asr`：转写模型目录的状态（有多少档、当前选哪档、缓存了没有）。

    只读、不下载、不安装 —— 安装是用户自己在系统层做的事。
    """
    import shutil
    from pathlib import Path

    from app.core import proc as proc_mod
    from app.core.asr_models import build_catalog, component_status
    from app.services.asr_service import get_asr_service

    cfg = get_config()

    custom_paths = _load_component_paths()

    def probe(name: str, args: list[str]) -> dict[str, Any]:
        # 自定义路径优先（用户明确指定的就是权威）
        path = custom_paths.get(name) or ""
        if not path:
            path = shutil.which(name) or ""
        if not path:
            cand = Path(str(cfg.bin_dir)) / (
                name + (".exe" if __import__("os").name == "nt" else "")
            )
            if cand.exists():
                path = str(cand)
        if not path:
            return {"ready": False, "path": "", "version": "", "detail": "未找到可执行文件"}
        version = ""
        try:
            # 必须走 proc.run：Windows 上裸 subprocess.run 会闪一个黑窗
            r = proc_mod.run(
                [path, *args],
                capture_output=True,
                timeout=8,
                text=True,
                errors="replace",
            )
            first = (r.stdout or r.stderr or "").strip().split("\n")[0]
            version = first[:100]
        except Exception as exc:  # noqa: BLE001 - 版本拿不到不影响"已找到"
            version = f"（版本读取失败：{str(exc)[:60]}）"
        return {"ready": True, "path": path, "version": version, "detail": ""}

    ffmpeg_probe = probe("ffmpeg", ["-version"])
    if not ffmpeg_probe["ready"]:
        ffmpeg_probe["state"] = "未安装"
        ffmpeg_probe["detail"] = (
            "本机未装 ffmpeg —— 视频转音频需要它。"
            "可用 winget install Gyan.FFmpeg 安装，或在下方指定便携版路径"
        )
    else:
        ffmpeg_probe["state"] = "就绪"

    ytdlp_probe = probe("yt-dlp", ["--version"])
    ytdlp_probe["state"] = "就绪" if ytdlp_probe["ready"] else "未安装"

    # v69j：多版本共存 —— 列表行也要带上"已装几个版本/当前哪个"，
    # 否则用户得点开才知道自己装过什么，也没法一眼看出回退空间。
    from app.services import component_install as _ci

    def _multi(name: str) -> dict[str, Any]:
        """挂"已装几个版本 / 当前哪个"。

        **只用本地目录，绝不碰网络**：这个函数跑在组件列表接口里，
        而列表是页面首屏就要的。`list_versions()` 会去拉 PyPI 索引
        （实测首次 0.8 秒、拿不到时最长 20 秒超时 ×2），
        挂在这里会让整页卡在"检测中…"—— 版本列表有专门的
        `/components/versions` 接口，由展开那一行时才拉。
        """
        try:
            inst = _ci.installed_versions(name)
            act = _ci.active_exe(name)
            cur = ""
            if act:
                p = Path(act)
                if p.parent.parent.name == name:
                    cur = p.parent.name
            return {
                "multi_version": True,
                "installed_versions": inst,
                "installed_count": len(inst),
                "managed_active": cur,
            }
        except Exception:  # noqa: BLE001 - 探测失败不该让整行消失
            return {"multi_version": True, "installed_versions": [], "installed_count": 0}

    ytdlp_probe.update(_multi("yt-dlp"))
    ffmpeg_probe.update(_multi("ffmpeg"))

    comps = [
        {
            "key": "yt-dlp",
            "label": "yt-dlp",
            "desc": "下载视频/音频直链（抖音、B 站等）",
            **ytdlp_probe,
        },
        {
            "key": "ffmpeg",
            "label": "ffmpeg",
            "desc": "抽音频、转码（语音素材预处理）",
            **ffmpeg_probe,
        },
    ]

    # 转写模型：不是可执行文件，用模型目录状态表示
    asr_info = get_asr_service().info()
    try:
        catalog = build_catalog(cfg.asr.cache_dir, cfg.asr.model_dir)
        catalog_d = catalog.to_dict()
        total = len(catalog_d.get("models") or [])
        cached = len([m for m in (catalog_d.get("models") or []) if m.get("cached")])
    except Exception:  # noqa: BLE001
        total = cached = 0
    asr_state = component_status(
        engine_available=bool(asr_info.get("available")),
        model_dir=cfg.asr.model_dir,
        cached_count=cached,
        total=total,
    )
    comps.append(
        {
            "key": "asr",
            "label": "转写模型",
            "desc": "语音转文字（faster-whisper）",
            **asr_state,
            "path": str(asr_info.get("model_dir") or ""),
            "version": str(asr_info.get("model_size") or ""),
            "current": str(cfg.asr.model_size or ""),
        }
    )

    # ---- v69i：把**其余可切换组件**也挂上来（用户要求「能切换的组件都加到这」）----
    #
    # 以前列表只有 yt-dlp / ffmpeg / 转写模型三项，但实际可切换的还有：
    # 嵌入模型（决定智能检索的向量质量）、OCR 引擎（画面文字识别）。
    # 用户看不到 = 没法换 = 换机器/换需求时只能改配置文件。
    from app.services.embedding_service import get_embedding_service

    emb = get_embedding_service()
    emb_backend = ""
    try:
        emb_backend = str(emb.backend)
    except Exception:  # noqa: BLE001
        emb_backend = "unknown"
    emb_ready = False
    try:
        emb_ready = bool(emb.available())
    except Exception:  # noqa: BLE001
        emb_ready = False
    emb_dir = str(cfg.ai.embedding.model_dir or "")
    comps.append(
        {
            "key": "embedding",
            "label": "嵌入模型",
            "desc": "语义向量（智能检索的相关性来源）",
            "ready": emb_ready,
            # backend 是"真跑起来用的是哪个后端"：onnx=真模型、hash=退化兜底。
            # 这个字段必须露给用户 —— 打包漏了 onnxruntime 时它会变 hash，
            # 表现为"智能检索能用但很笨"，光看界面看不出来。
            "state": "就绪" if emb_ready else "不可用",
            "path": emb_dir,
            "version": f"{cfg.ai.embedding.model} · {emb_backend} · {cfg.ai.embedding.dim}维",
            "detail": (
                ""
                if emb_ready
                else "ONNX 后端未加载（降级为 hash 兜底，语义检索失效）"
            ),
            "current": str(cfg.ai.embedding.model or ""),
            "backend": emb_backend,
        }
    )

    # OCR 引擎（v69k 修，这里原来是个**假警报**）
    #
    # 旧实现探测的是 `tesseract --version`，但本项目的 OCR **根本不用 tesseract** ——
    # `ocr_service` 走的是 RapidOCR（PP-OCRv5/v6 mobile + onnxruntime），
    # 随 pip 包一起装，不需要任何外部可执行文件。
    #
    # 后果：界面一直显示「OCR 引擎 · 未安装 · 本机未装 tesseract」，
    # 而实际 `available: True`、OCR 能正常跑。用户按提示去装 tesseract
    # 也没有任何作用（装了也不用）。这比缺功能更糟：让人以为坏了，
    # 又给出了错误的修复方向。
    #
    # 正确判据看引擎本身：
    #   · `rapidocr` 能否 import
    #   · 模型 tier（配置里的 mobile/server）
    ocr_ready = False
    ocr_err = ""
    ocr_tier = str(getattr(cfg.ocr, "model_tier", "") or "")
    try:
        from app.services.ocr_service import get_ocr_service

        oi = get_ocr_service().info()
        ocr_ready = bool(oi.get("available"))
        ocr_err = str(oi.get("error") or "")
    except Exception as exc:  # noqa: BLE001
        ocr_ready = False
        ocr_err = f"{type(exc).__name__}: {str(exc)[:80]}"

    ocr_item: dict[str, Any] = {
        "key": "ocr",
        "label": "OCR 引擎",
        "desc": "画面文字识别（无字幕视频兜底）",
        "ready": ocr_ready,
        "state": "就绪" if ocr_ready else "引擎未安装",
        "path": "内置 RapidOCR（PP-OCR）",
        "version": f"RapidOCR · {ocr_tier or 'mobile'}",
        "detail": (
            "" if ocr_ready else (ocr_err or "未安装 rapidocr（pip install rapidocr）")
        ),
        # 这条是给用户吃定心丸的：不需要装任何外部程序
        "hint": "随程序内置，无需单独安装",
    }
    comps.append(ocr_item)

    # AI 接口档案：不是可执行文件，用"配了几档 / 当前用哪档"表示
    try:
        from app.core.ai_profiles import list_profiles

        profiles = list_profiles() or []
        # v58：型号从真正生效的档案读，不再读已废弃的 ai.openai_compat.model
        active_model = str(ai_profiles.provider_settings().get("model") or "")
    except Exception:  # noqa: BLE001
        profiles = []
        active_model = ""
    comps.append(
        {
            "key": "ai-profiles",
            "label": "AI 接口档案",
            "desc": "云端模型接入（创作链 / 提取链）",
            "ready": bool(profiles),
            "state": f"{len(profiles)} 档" if profiles else "未配置",
            "path": "",
            "version": active_model,
            "detail": (
                ""
                if profiles
                else "还没有配置任何接口档案 —— 去「创作模型 → 接口设置」添加并检验"
            ),
            "current": active_model,
            "profiles": [str(p.get("name") or p.get("id") or "") for p in profiles][:12],
        }
    )

    # 用户自定义添加的组件：一并探测（能找到就照常显示版本）
    for key, cpath in custom_paths.items():
        if not key.startswith("custom:"):
            continue
        label = key.split(":", 1)[1]
        from pathlib import Path as _P

        exists = _P(cpath).exists()
        comps.append(
            {
                "key": key,
                "label": label,
                "desc": "自定义组件",
                "ready": exists,
                "path": cpath,
                "version": "",
                "detail": "" if exists else "路径不存在（可能已被移动）",
                "custom": True,
            }
        )

    # 附上每个组件的**常见安装位置候选**（前端在组件行里一键选用）
    from app.core.component_catalog import candidate_paths

    return {
        "ok": True,
        "components": comps,
        "bin_dir": str(cfg.bin_dir),
        "custom_paths": custom_paths,
        "candidates": candidate_paths(),
    }


class AIKeyProbe(BaseModel):
    """检验一个 OpenAI 兼容端点能不能真的调用（v46）。"""

    base_url: str
    api_key: str = ""
    model: str


@router.post("/ai-key/test")
async def test_ai_key(req: AIKeyProbe) -> dict[str, Any]:
    """v58：旧的单接口探活已废弃 —— 统一到「接口设置」档案的检验按钮。

    保留路由壳返回 410 而不是 404，避免旧 exe 缓存的 WebView2 页面白屏。
    """
    raise HTTPException(
        status_code=410,
        detail="旧的单接口探活已废弃，请在「创作模型 → 接口设置」里点「检验」测试接口。",
    )


# ---------------------------------------------------------------- 转写模型扩展（v46）
class AsrDownloadRequest(BaseModel):
    model_id: str


class EmbeddingDownloadRequest(BaseModel):
    """下载一档嵌入模型（v69k）。"""

    model: str


class ModelDownloadCancelRequest(BaseModel):
    """停止模型下载。`kind` 取 embedding / asr。"""

    kind: str
    model_id: str


class AsrLocalRequest(BaseModel):
    path: str
    model_id: str = ""


_ASR_DOWNLOADS: dict[str, dict[str, Any]] = {}

# whisper 各档对应的 HuggingFace 仓库
_ASR_REPOS = {
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v2": "Systran/faster-whisper-large-v2",
    "turbo": "deepdml/faster-whisper-large-v3-turbo-ct2",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "systran": "Systran/faster-whisper-large-v3",
}


@router.post("/asr-model/download")
async def download_asr_model(req: AsrDownloadRequest) -> dict[str, Any]:
    """下载一档转写模型（后台线程 + 字节级进度 + 可停止）。

    v69k 重写：原来用 `huggingface_hub.snapshot_download`，三个硬伤
    （无逐字节回调 / 不能取消 / 默认连不通的域名）。现在走
    `services/model_install`，与组件下载共用同一套下载内核：
      · 进度按**总字节**算，多文件下载也是一条连续的进度条；
      · 每 256KB 检查一次取消，可随时停；
      · 走 hf-mirror（大陆可用，实测支持 Range）。
    下完自动设为当前模型（这个切换无副作用）。
    """
    from app.services import model_install as mi

    return mi.start_asr((req.model_id or "").strip())


@router.get("/asr-model/download/{task_id}")
async def asr_download_status(task_id: str) -> dict[str, Any]:
    """兼容旧前端的进度查询（task_id 现在就是 `asr:<model_id>`）。

    旧接口按 uuid 返回单条记录，新内核按 `kind:model_id` 做互斥键。
    这里把两种写法都认下来，免得旧版前端（已打包的 exe）调不通。
    """
    from app.services import download_core as dc

    st = dc.snapshot(task_id)
    if st is None and ":" not in task_id:
        # 旧前端可能传的是纯 model_id
        st = dc.snapshot(f"asr:{task_id}")
    if st is None:
        raise HTTPException(status_code=404, detail="任务不存在（可能已结束或已重启）")
    # 旧字段名映射：旧前端读 status / percent / detail / done
    return {
        **st,
        "status": st.get("state"),
        "done": st.get("state") in ("done", "failed", "cancelled"),
    }


@router.post("/embedding-model/download")
async def download_embedding_model(req: EmbeddingDownloadRequest) -> dict[str, Any]:
    """下载一档嵌入模型（v69k 新增）。

    v69i 加了 5 档目录却**没有下载能力** —— 点未缓存的档位只会被告知
    "该档尚未下载"（防呆），却没有任何地方能把它下下来，等于只读橱窗。

    下完**不自动切换**：切换会清空向量库、必须重建，代价大，
    该由用户在自己方便的时候决定。
    """
    from app.services import model_install as mi

    return mi.start_embedding((req.model or "").strip())


@router.get("/model-download")
async def model_download_progress(kind: str = "", model_id: str = "") -> dict[str, Any]:
    """统一查模型下载进度（`kind` = embedding / asr）。

    与组件下载的 `/components/download` 同构：返回 `{download: {...} | null}`。
    """
    from app.services import model_install as mi

    return mi.progress(kind.strip(), model_id.strip())


@router.post("/model-download/cancel")
async def cancel_model_download(req: ModelDownloadCancelRequest) -> dict[str, Any]:
    """停止模型下载。已完成的文件保留（下次会跳过），半成品删掉。"""
    from app.services import model_install as mi

    return mi.cancel((req.kind or "").strip(), (req.model_id or "").strip())


@router.post("/asr-model/local")
async def use_local_asr_model(req: AsrLocalRequest) -> dict[str, Any]:
    """把已有的本地模型目录接进来（不下载），并自动设为当前。

    校验：目录存在且含 `model.bin`（faster-whisper 的权重文件名）——
    只要有一半的模型目录结构，加载会失败在更难懂的地方，不如这里直接拒。
    """
    from pathlib import Path as _P

    raw = (req.path or "").strip().strip('"')
    if not raw:
        raise HTTPException(status_code=400, detail="请填写模型目录")
    d = _P(raw)
    if not d.is_dir():
        raise HTTPException(status_code=400, detail="该路径不是目录")
    if not (d / "model.bin").exists():
        raise HTTPException(
            status_code=400,
            detail="目录里没有 model.bin，看起来不是 faster-whisper 模型目录",
        )
    mid = (req.model_id or d.name or "custom").strip()
    set_toml_value(active_config_path(), "asr", "model_size", mid)
    # as_posix() 不是多余的：虽然 set_toml_value 现在会转义反斜杠，
    # 正面斜杠写进 TOML 更可读，也避免将来有人绕过转义直接拼字符串。
    set_toml_value(active_config_path(), "asr", "model_dir", d.as_posix())
    from app.core.config import store

    store.reload()
    return {"ok": True, "model_id": mid, "path": str(d)}


@router.get("/parser-api/presets")
async def parser_api_presets() -> dict[str, Any]:
    """可选的第三方解析服务清单（静态目录，不联网、不代表已连通）。

    前端用它铺一个下拉列表：选中即填模板，省得用户自己去翻文档找接口地址。
    只收 GET + query 传链接的服务 —— 本模块的调用方式就是 GET。
    """
    from app.services import parser_api

    return {"presets": parser_api.preset_list()}


@router.get("/parser-api")
async def get_parser_api() -> dict[str, Any]:
    """第三方解析 API 配置（密钥只回打码值）。"""
    from app.core.config import mask_secret

    cfg = get_config().parser
    return {
        "enabled": cfg.enabled,
        "url_template": cfg.url_template,
        "auth_header": cfg.auth_header,
        "auth_value_masked": mask_secret(cfg.auth_value),
        "auth_value_set": bool(cfg.auth_value),
        "timeout": cfg.timeout,
        "ready": bool(cfg.enabled and cfg.url_template.strip()),
    }


@router.post("/parser-api")
async def set_parser_api(req: ParserApiRequest) -> dict[str, Any]:
    """保存第三方解析配置。

    密钥写 secrets.json，其余写 config.toml —— 和 ark key 同一套规矩，
    避免把密钥混进可能被分享/提交的配置文件。
    """
    from app.core.config import active_config_path, save_secret, set_toml_value

    toml_path = active_config_path()

    # 只允许 http(s)：URL 模板会被直接请求，别让 file:// 之类进来
    if req.url_template.strip():
        low = req.url_template.strip().lower()
        if not (low.startswith("http://") or low.startswith("https://")):
            raise HTTPException(status_code=400, detail="接口地址必须是 http(s) 开头")

    set_toml_value(toml_path, "parser", "enabled", bool(req.enabled))
    set_toml_value(toml_path, "parser", "url_template", req.url_template.strip())
    set_toml_value(toml_path, "parser", "auth_header", req.auth_header.strip())
    # 传 int（v70aq）：以前 `str(...)` → `timeout = "30"`，类型是 str
    set_toml_value(toml_path, "parser", "timeout", max(5, min(req.timeout, 120)))

    if req.clear_auth:
        save_secret("parser_api_auth", "")
    elif req.auth_value.strip():
        save_secret("parser_api_auth", req.auth_value.strip())

    store.reload()
    from app.core.config import mask_secret

    cfg = get_config().parser
    return {
        "ok": True,
        "enabled": cfg.enabled,
        "url_template": cfg.url_template,
        "auth_header": cfg.auth_header,
        "auth_value_masked": mask_secret(cfg.auth_value),
        "auth_value_set": bool(cfg.auth_value),
        "timeout": cfg.timeout,
        "ready": bool(cfg.enabled and cfg.url_template.strip()),
    }


@router.post("/parser-api/test")
async def test_parser_api(req: ParserTestRequest) -> dict[str, Any]:
    """用一条真实链接试解析，不写库。

    开关没打开也允许测 —— 先验证服务通不通，再决定要不要开。
    """
    from app.services import parser_api

    target = req.url.strip()
    if not target:
        raise HTTPException(status_code=400, detail="请填一条要测试的链接")
    if not parser_api.get_parser_config().url_template.strip():
        raise HTTPException(status_code=400, detail="先选一个服务或填接口地址再测试")
    return parser_api.probe(target)


@router.post("/lan")
async def set_lan(req: LanRequest) -> dict[str, Any]:
    """LAN 开关（开启时强制 token）。

    v0.7.5 之前只改运行时：点完看着生效，重启就回到「只监听 127.0.0.1」，
    token 也丢了 —— 之前复制到手机上的链接重启后必然 401。现在两样都落盘：
    `allow_lan` 写 config.toml，token 写 secrets.json（不进可分享的配置文件）。
    """
    import secrets

    from app.core.config import active_config_path, save_secret, set_toml_value

    cfg = get_config()
    token = (req.token or cfg.web.token or "").strip()
    if req.allow_lan and not token:
        token = secrets.token_urlsafe(32)

    save_secret("web_token", token if req.allow_lan else "")
    set_toml_value(
        active_config_path(), "web", "allow_lan", "true" if req.allow_lan else "false"
    )
    store.reload()
    cfg = get_config()
    from app.core.runtime_state import restart_required

    need_restart = restart_required()
    # v72：开机自启命令里也写着 --host，改 LAN 后必须重注册
    autostart_refresh_failed = ""
    try:
        from app.services.autostart_service import autostart_status, enable_autostart

        if autostart_status().get("installed"):
            enable_autostart()
    except Exception as exc:  # noqa: BLE001 - 不影响 LAN 开关本身
        autostart_refresh_failed = str(exc)[:200]
    return {
        "ok": True,
        "allow_lan": cfg.web.allow_lan,
        "token": cfg.web.token if req.allow_lan else None,
        "restart_required": need_restart,
        "autostart_refresh_failed": autostart_refresh_failed,
        "warning": (
            "已写入配置，但当前仍监听 127.0.0.1 —— 点「立即重启」后手机才能连上"
            if need_restart
            else None
        ),
    }


@router.post("/vault")
async def set_vault(req: VaultRequest) -> dict[str, Any]:
    """切换 vault 根目录。"""
    # v71af：切换前先把**旧库**记进历史。曾经只有新库调 _remember_vault，
    # 第一次切换时旧库从未进过历史 → 用户看到「添加完新的旧的没了」。
    previous = str(get_config().vault.path)
    if previous and previous != req.path and Path(previous).is_dir():
        _remember_vault(previous)
    store.set_runtime(vault_path=req.path)
    # v73：确认 set_runtime 真的接受了路径（它会拒绝空/相对/不存在的目录）。
    # 以前无论成功失败都返回 ok，用户以为切库成功、重启又回旧库。
    after = Path(get_config().vault.path).expanduser().resolve()
    wanted = Path(req.path).expanduser().resolve()
    if after != wanted:
        raise HTTPException(400, "vault 路径无效：要求绝对路径且目录已存在")
    _remember_vault(req.path)
    return {
        "ok": True,
        "vault": req.path,
        # v73：已写盘，但当前进程里部分单例可能还持有旧 vault，提示重启。
        "restart_required": True,
        "warning": "已写入配置，重启后新库才完全生效",
    }


def _remember_vault(path: str) -> None:
    """记入最近库列表。

    `recent-vaults.txt` 与 `last-vault.txt` 职责不同：后者是"配置为空时的回退"，
    只能有一行且经过污染校验，不能被历史列表混用（项目有血泪教训）。
    """
    try:
        from app.core.config import _default_user_dir

        marker = _default_user_dir() / "recent-vaults.txt"
        marker.parent.mkdir(parents=True, exist_ok=True)
        lines = [str(path)]
        if marker.is_file():
            lines += [
                line for line in marker.read_text(encoding="utf-8").splitlines()
                if line and line != str(path)
            ]
        marker.write_text("\n".join(lines[:10]), encoding="utf-8")
    except OSError:
        pass


@router.get("/vaults")
async def recent_vaults() -> dict[str, Any]:
    """最近使用过的知识库（设置页下拉切换用）。"""
    from app.core.config import _default_user_dir

    current = str(get_config().vault.path)
    history: list[str] = []
    marker = _default_user_dir() / "recent-vaults.txt"
    try:
        if marker.is_file():
            for line in marker.read_text(encoding="utf-8").splitlines():
                p = Path(line.strip())
                if p.is_absolute() and p.is_dir():
                    history.append(str(p))
    except OSError:
        pass
    paths = [current] + [p for p in history if p != current]
    return {"current": current, "paths": paths[:10]}


class PickPathRequest(BaseModel):
    """通用系统路径选择器（v58）。

    `mode='file'` 选单个文件（ffmpeg.exe 等），`mode='dir'` 选文件夹
    （模型目录 / vault）。`title` 是对话框提示文案。
    `remember_vault=False` 时不写最近库历史 —— 后者只该由选 vault 触发。
    """
    mode: str = "dir"
    title: str = "选择路径"
    remember_vault: bool = False
    filter: str = ""  # 仅 mode=file 生效，如 "可执行文件 (*.exe)|*.exe"


@router.post("/pick-path")
async def pick_path(req: PickPathRequest) -> dict[str, Any]:
    """打开系统原生路径选择器（Windows），返回选中路径。

    v58：用户明确要求「路径输入只是备选，优先用文件管理器选」。
    原来只有 pick-folder 且写死"选择知识库文件夹"+ 记入 vault 历史，
    推广到模型目录/可执行文件时会污染历史，所以拆成通用接口。
    """
    import subprocess
    import sys

    from app.core import proc

    if sys.platform != "win32":
        return {"ok": False, "cancelled": True, "error": "仅 Windows 支持"}
    # PowerShell 脚本拼接必须转义单引号，防止 title/filter 里的引号破坏脚本
    def _ps(s: str) -> str:
        return str(s).replace("'", "''")

    if req.mode == "file":
        filter_ = _ps(req.filter or "所有文件 (*.*)|*.*")
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            f"$d.Title = '{_ps(req.title)}'; "
            f"$d.Filter = '{filter_}'; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
            "{ Write-Output $d.FileName } else { Write-Output '__CANCELLED__' }"
        )
    else:
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$d.Description = '{_ps(req.title)}'; "
            "$d.ShowNewFolderButton = $true; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
            "{ Write-Output $d.SelectedPath } else { Write-Output '__CANCELLED__' }"
        )
    try:
        completed = await asyncio.to_thread(
            lambda: proc.run(
                ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Hidden",
                 "-Command", script],
                capture_output=True, text=True, timeout=300,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        )
        out = (completed.stdout or "").strip().splitlines()
        picked = out[-1] if out else ""
        if not picked or picked == "__CANCELLED__":
            return {"ok": False, "cancelled": True}
        p = Path(picked)
        valid = p.is_file() if req.mode == "file" else p.is_dir()
        if not valid:
            return {"ok": False, "error": f"路径不是有效的{'文件' if req.mode == 'file' else '目录'}：{picked}"}
        if req.remember_vault:
            _remember_vault(picked)
        return {"ok": True, "path": picked}
    except subprocess.TimeoutExpired:
        return {"ok": False, "cancelled": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@router.post("/pick-folder")
async def pick_folder() -> dict[str, Any]:
    """打开系统文件夹选择器，返回用户选中的目录（Windows）。

    用系统原生对话框，不是自制弹窗 —— 用户要能浏览整个磁盘。
    """
    import subprocess
    import sys

    from app.core import proc

    if sys.platform != "win32":
        return {"ok": False, "cancelled": True, "error": "仅 Windows 支持"}
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$d.Description = '选择知识库文件夹'; "
        "$d.ShowNewFolderButton = $true; "
        "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
        "{ Write-Output $d.SelectedPath } else { Write-Output '__CANCELLED__' }"
    )
    try:
        # v71ae：只隐藏 PowerShell 的**控制台黑窗**，不隐藏 FolderBrowserDialog。
        # 之前 creationflags=0 把控制台一起放出来，用户看到的黑窗口就是它。
        # CREATE_NO_WINDOW + -WindowStyle Hidden 只影响宿主进程；系统原生对话框
        # 仍是独立 Win32 窗口，照常可见。结构测试扫的是裸 subprocess.run，
        # 这里走 proc.run 且显式给 flags，合规。
        completed = await asyncio.to_thread(
            lambda: proc.run(
                ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Hidden",
                 "-Command", script],
                capture_output=True, text=True, timeout=300,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        )
        out = (completed.stdout or "").strip().splitlines()
        picked = out[-1] if out else ""
        if not picked or picked == "__CANCELLED__":
            return {"ok": False, "cancelled": True}
        path = Path(picked)
        if not path.is_dir():
            return {"ok": False, "error": f"不是有效目录：{picked}"}
        _remember_vault(picked)
        return {"ok": True, "path": picked}
    except subprocess.TimeoutExpired:
        return {"ok": False, "cancelled": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _enqueue_maintenance(kind: str) -> dict[str, Any]:
    """把分钟级的全库维护丢后台队列（v58 / T2.3）。

    原来这三个端点是 `async def` 里直接调同步全库操作：HTTP 请求挂几分钟、
    前端超时、用户以为程序死了。改成入队立即返回 `{ok, queued, job_id}`，
    进度在顶栏任务条看。

    `item_id=None` 是队列现成支持的后台任务语义：排在素材闸门之后，
    不抢采集/转写资源（queue.py:1173-1175）。
    """
    from app.core.db import get_db
    from app.workers.queue import get_queue

    # enqueue 对 item_id=None 不做 dedupe（queue.py:323），
    # 所以手动查一次：全库重建连点 5 次不该排 5 个任务。
    db = get_db()
    existing = db.query_one(
        "SELECT id, state FROM jobs WHERE item_id IS NULL AND kind = ? "
        "AND state IN ('pending','running') LIMIT 1",
        (kind,),
    )
    if existing is not None:
        return {
            "ok": True,
            "queued": False,
            "job_id": int(existing["id"]),
            "kind": kind,
            "note": f"该任务已在队列（{existing['state']}），不重复排队",
        }

    q = get_queue()
    job_id = q.enqueue(None, kind, priority=9, dedupe=False)
    return {"ok": True, "queued": True, "job_id": job_id, "kind": kind}


@router.post("/reindex")
async def reindex() -> dict[str, Any]:
    """重建索引（全库 md → notes/links/FTS）—— 后台执行。"""
    return _enqueue_maintenance("reindex")


@router.post("/scan")
async def scan() -> dict[str, Any]:
    """扫描存量 vault —— 后台执行。

    v69d：include_tool_dirs=True —— 必须把软件自己生成的 A/B/C 三层
    一起索引，否则"软件里创建的笔记"搜不到。该参数在 handler 里固定。
    """
    return _enqueue_maintenance("scan")


@router.post("/embeddings/rebuild")
async def rebuild_embeddings() -> dict[str, Any]:
    """全库向量重建 —— 后台执行。"""
    return _enqueue_maintenance("rebuild_embeddings")


@router.get("/prompt")
async def get_prompt() -> dict[str, Any]:
    """读取 prompt 模板（可编辑）。"""
    from app.providers.ai_service import load_prompt_template

    return {"template": load_prompt_template()}


@router.put("/prompt")
async def put_prompt(req: dict[str, str]) -> dict[str, Any]:
    """保存 prompt 模板。"""
    from app.providers.ai_service import save_prompt_template

    template = req.get("template", "")
    if not template.strip():
        raise HTTPException(status_code=400, detail="模板不能为空")
    path = save_prompt_template(template)
    return {"ok": True, "path": path.as_posix()}


@router.post("/restart")
async def restart_service() -> dict[str, Any]:
    """v72：安全重启（先拉起新进程，等旧进程释放锁后再 execv）。"""
    import os
    import subprocess
    import sys
    import threading
    from pathlib import Path

    from app.core.runtime_state import get_runtime, runtime_mode

    state = get_runtime()
    argv = list(state.get("launch_argv") or []) or [sys.executable, "-m", "app.main"]
    if not getattr(sys, "frozen", False) and argv:
        first = Path(str(argv[0])).name
        if first.startswith("uvicorn") or first == "__main__.py":
            argv = [sys.executable, "-m", "uvicorn", *argv[1:]]
    env = os.environ.copy()
    env["SB_RELAUNCH_AFTER"] = str(os.getpid())
    cwd = Path(__file__).resolve().parents[3]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    try:
        subprocess.Popen(
            argv, cwd=str(cwd), env=env, creationflags=flags,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as exc:  # noqa: BLE001 - 失败不能把当前服务关掉
        raise HTTPException(
            status_code=500,
            detail={
                "message": "无法启动重启进程，当前服务仍在运行",
                "error": str(exc)[:200],
                "manual": ["关闭程序窗口后重新打开", "或在任务管理器结束 SecondBrain.exe 再启动"],
            },
        ) from exc

    old_pid = os.getpid()

    def _exit() -> None:
        import time

        time.sleep(1.0)
        os._exit(0)

    threading.Thread(target=_exit, daemon=True).start()
    return {"ok": True, "restarting": True, "mode": runtime_mode(), "old_pid": old_pid}


@router.post("/shutdown")
async def shutdown() -> dict[str, Any]:
    """关闭服务。"""
    import os
    import threading

    def _stop() -> None:
        import time

        time.sleep(0.5)
        os._exit(0)

    threading.Thread(target=_stop, daemon=True).start()
    return {"ok": True, "message": "服务即将关闭"}


# ---- 开机自启 / 电源 ---------------------------------------------------

@router.get("/autostart")
async def autostart_status() -> dict[str, Any]:
    """开机自启状态 + 电源策略建议。"""
    from app.services.autostart_service import autostart_status, power_suggestion

    return {
        "autostart": autostart_status(),
        "power": power_suggestion(),
    }


@router.post("/autostart/enable")
async def autostart_enable() -> dict[str, Any]:
    """注册开机自启（任务计划程序）。"""
    from app.services.autostart_service import enable_autostart

    result = enable_autostart()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message", "注册失败"))
    return result


@router.post("/autostart/disable")
async def autostart_disable() -> dict[str, Any]:
    """注销开机自启。"""
    from app.services.autostart_service import disable_autostart

    result = disable_autostart()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message", "注销失败"))
    return result


@router.post("/power/never-sleep")
async def power_never_sleep() -> dict[str, Any]:
    """设置接通电源时永不睡眠（需管理员权限）。"""
    from app.services.autostart_service import set_power_never_sleep

    result = set_power_never_sleep()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message", "设置失败"))
    return result


@router.get("/free-port")
async def free_port(start: int = 7688) -> dict[str, Any]:
    """探测可用端口（被占自动顺延）。"""
    from app.services.autostart_service import find_free_port

    port = find_free_port(start)
    return {"port": port, "shifted": port != start}


# ---------------------------------------------------------------------------
# 提示词模板（提取链）
# ---------------------------------------------------------------------------

DEFAULT_COLLECT_TEMPLATE = """你是采集助手。从给定网页/视频信息里提取结构化原文。

要求：
1. 保留原文的标题、正文字幕/简介、作者、发布时间；
2. 不要改写、不要总结，只做清洗（去掉广告、导航、无关推荐）；
3. 输出纯文本，段落之间空一行。

【来源信息】
{content}
"""

PROMPT_PLACEHOLDERS = [    "{content}",
    "{content_type}",
    "{style_hint}",
    "{partitions_list}",
    "{tags_list}",
]


class PromptRequest(BaseModel):
    text: str = ""
    # 提示词归属：extract（面向接口）/ collect（采集）
    scope: str = "extract"


@router.get("/prompts")
async def get_prompts() -> dict[str, Any]:
    """提取链提示词：当前生效内容 + 内置默认 + 是否被自定义。

    创作链（模板化生成）的提示词在「管理 → 解析模板」里改，不在这里。
    """
    from app.providers.ai_service import DEFAULT_PROMPT_TEMPLATE

    cfg = get_config()

    def _read(name: str, default: str) -> dict[str, Any]:
        p = cfg.prompts_dir / f"{name}.txt"
        custom = False
        try:
            if p.exists():
                txt = p.read_text(encoding="utf-8").strip()
                if txt:
                    return {
                        "text": txt,
                        "default": default,
                        "custom": True,
                        "path": str(p),
                        "placeholders": PROMPT_PLACEHOLDERS,
                    }
        except OSError:
            custom = False
        return {
            "text": default,
            "default": default,
            "custom": custom,
            "path": str(p),
            "placeholders": PROMPT_PLACEHOLDERS,
        }

    return {
        "extract": _read("extract", DEFAULT_PROMPT_TEMPLATE),
        "collect": _read("collect", DEFAULT_COLLECT_TEMPLATE),
    }


@router.post("/prompts")
async def save_prompts(req: PromptRequest) -> dict[str, Any]:
    """保存提取链提示词到 prompts/extract.txt。下一次调用即生效（每次现读）。"""
    cfg = get_config()
    scope = (req.scope or "extract").strip()
    if scope not in ("extract", "collect"):
        raise HTTPException(status_code=400, detail=f"未知的提示词范围：{scope}")
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="提示词不能为空")
    if scope == "extract" and "{content}" not in text:
        raise HTTPException(
            status_code=400,
            detail="提示词必须包含 {content} 占位符，否则模型看不到原文",
        )
    try:
        cfg.prompts_dir.mkdir(parents=True, exist_ok=True)
        # 按 scope 写各自的文件 —— 原来硬编码 extract.txt，
        # 导致「采集模板」的内容被写进提取链的提示词（污染 AI 提取），
        # 而真正的 collect.txt 从没被创建过（保存后刷新就回退）。
        # 与下面的 reset_prompts 保持一致。
        path = cfg.prompts_dir / f"{scope}.txt"
        path.write_text(text + "\n", encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"写入失败：{exc}") from exc
    return {"ok": True, "path": str(path), "custom": True}


@router.post("/prompts/reset")
async def reset_prompts(scope: str = "extract") -> dict[str, Any]:
    """删除自定义提示词，恢复内置默认。"""
    cfg = get_config()
    path = cfg.prompts_dir / f"{scope}.txt"
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"删除失败：{exc}") from exc
    return {"ok": True, "custom": False}


class ProbeRequest(BaseModel):
    url: str = ""


@router.post("/adapters/probe")
async def probe_adapter(req: ProbeRequest) -> dict[str, Any]:
    """用一条真实链接实测适配器能力（只抓取，不写库）。

    平台适配能力卡片里的 support_level 是各 adapter 的**声明值**，
    不代表此刻真的能抓。这个端点跑一次真实抓取，返回：
    是否成功 / 平台 / 解析器 / 标题 / 正文字数 / 是否有字幕。
    """
    raw = (req.url or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="请粘贴一条分享链接")

    from app.adapters import get_adapter
    from app.core.parser import _URL_RE, detect_platform
    from app.workers.pipeline import _read_cookie

    # v64：用户在实测框里粘的往往是**整段分享文案**
    # （「【标题】 https://... 复制本条信息，打开抖音搜索…」），
    # 直接当 URL 用会让 host 变成「【标题】 https」→ web 适配器报
    # 「Host 包含非法字符」→ 用户看到「实测失败」，以为是适配器坏了。
    # 这里按采集链路同样的规则先抽出第一个真链接。
    m = _URL_RE.search(raw)
    url = m.group(0) if m else ""
    if not url:
        return {
            "ok": False,
            "platform": "",
            "extractor": "",
            "fallback": False,
            "error": "这段文字里没有链接：请粘贴含 http(s):// 的分享链接或整段分享文案",
            "input": raw[:120],
        }

    cfg = get_config()
    platform = detect_platform(url)
    adapter = get_adapter(
        platform, cookie=_read_cookie(platform), timeout=cfg.collect.web_timeout
    )
    if adapter is None:
        return {
            "ok": False,
            "platform": platform,
            "url": url,
            "input": raw[:120],
            "error": f"没有 {platform} 的适配器",
        }
    try:
        r = adapter.extract(url)
        text = str(r.text or "")
        media = [str(m) for m in (r.extra or {}).get("media") or [] if m]
        # v45：记录本次实测时间，看板据此显示「几小时前已测」
        from app.core import adapter_state

        detail = r.error or ""
        # v60：平台适配器没抓到内容、退回通用网页解析时要如实说明，
        # 否则看板显示「已测」但用户以为平台适配器可用。
        used = str(getattr(r, "extractor", "") or "")
        fallback = bool(platform != "web" and used.startswith("web"))
        if fallback and not detail:
            detail = f"平台适配器没取到内容，已退回通用网页解析（{used}）"
        adapter_state.mark(platform, bool(r.ok), detail)
        return {
            "ok": bool(r.ok),
            "platform": platform,
            "url": url,
            "input": raw[:120],
            "extractor": used,
            "fallback": fallback,
            "title": r.title or "",
            "chars": len(text),
            "asr": bool(r.asr),
            "preview": text[:120],
            "error": r.error or "",
            "cookie_used": bool(_read_cookie(platform)),
            # **抓到的是不是完整正文**：只有一句文案（抖音 SSR 的 desc）
            # 时 complete=False，用户一眼就知道"这条只能拿到标题/简介"。
            "complete": bool(r.complete),
            # **有没有视频直链**：有的话程序会下载转写口播台词，
            # 用户就知道"配了 Cookie 到底有没有用"。
            "media_count": len(media),
            "media": media[:3],
        }
    except Exception as exc:  # noqa: BLE001 - 网络/解析异常都算"本次不可用"
        from app.core import adapter_state

        # v60：异常也要留痕。以前这里直接 return，看板永远显示「未测试」，
        # 用户会以为按钮没生效。
        adapter_state.mark(platform, False, str(exc)[:120])
        return {
            "ok": False,
            "platform": platform,
            "url": url,
            "input": raw[:120],
            "extractor": "",
            "fallback": False,
            "error": str(exc)[:200],
            "cookie_used": bool(_read_cookie(platform)),
        }
    finally:
        # v58 / T2.7：adapter 内部有 httpx.Client（连接池 + TLS 上下文），
        # 原来成功/异常两条路径都不 close —— 每实测一次泄漏一个 client。
        try:
            adapter.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响结果
            pass
