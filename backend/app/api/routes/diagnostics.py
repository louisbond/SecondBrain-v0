"""自检 / 诊断接口（v64）。

用户 2026-11-20 反馈：「怎么每次查都这么多错误，这些 bug 日志都侦察到了吗，
没有则优化该模块」。

以前排查只能靠人翻 `data/logs/app.log`：错误散落在日志行、失败任务、
失败素材三处，前端看不到聚合结果。这里把三处合到一个只读接口：

* `errors`   —— 最近日志里的 ERROR / WARNING 行（含时间、来源、文案）
* `items`    —— 失败素材（extract_failed / ai_failed），带原因与提示
* `jobs`     —— 失败任务（state=failed），带 kind / message / 重试次数
* `checks`   —— 关键组件是否就绪（yt-dlp / ffmpeg / 识别模型 / AI 接口）
* `summary`  —— 一句话结论，看板顶部直接显示「N 个待处理」

只读，不做任何写操作；前端设置页「🩺 自检」卡调用它。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from app.core.config import get_config
from app.core.db import get_db

router = APIRouter(prefix="/api/diagnostics", tags=["diagnostics"])

# 日志里只抓这两级：DEBUG/INFO 太多，翻起来反而看不到问题
_ERR_RE = re.compile(r"\[(ERROR|WARNING|CRITICAL)\]\s*(.+)$")
_TAIL_BYTES = 400_000


def _read_log_tail(path: Path, limit: int) -> list[str]:
    """读日志文件尾部（不整文件读，5MB 日志也很快）。"""
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - _TAIL_BYTES))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    lines = raw.splitlines()
    out: list[str] = []
    for ln in reversed(lines):
        if _ERR_RE.search(ln):
            out.append(ln.strip()[:400])
            if len(out) >= limit:
                break
    return out


def _log_errors(limit: int = 40) -> list[dict[str, Any]]:
    from app.desktop import log_targets

    cfg = get_config()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for path in log_targets(cfg.data_dir):
        p = Path(path)
        if not p.exists():
            continue
        for line in _read_log_tail(p, limit):
            if line in seen:
                continue
            seen.add(line)
            m = _ERR_RE.search(line)
            out.append(
                {
                    "level": (m.group(1) if m else "ERROR"),
                    "line": line,
                    "file": str(p),
                }
            )
            if len(out) >= limit:
                return out
    return out


def _failed_items(limit: int = 20) -> list[dict[str, Any]]:
    store = get_db()
    rows = store.query(
        """
        SELECT id, title, status, extractor, error_reason, error_detail, created_at
        FROM items
        WHERE status IN ('extract_failed', 'ai_failed')
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    )
    out = []
    from app.core.failure_reason import explain

    for r in rows:
        reason = str(r["error_reason"] or "")
        detail = str(r["error_detail"] or "")
        # 批次 8.2：自检卡与素材卡必须用**同一份**翻译。
        # 以前这里自己写了一套 hint（三条 if-else），和 `core/failure_reason`
        # 的说法不一致 —— 隔着两个页面看同一个失败，用户会以为情况变了。
        f = explain(reason, detail, status=str(r["status"] or ""))
        out.append(
            {
                "id": r["id"],
                "title": str(r["title"] or ""),
                "status": str(r["status"] or ""),
                "extractor": str(r["extractor"] or ""),
                "reason": reason,
                "detail": (f["detail"] if f else detail),
                "hint": (f["advice"] if f else "点「重新采集」会重跑抓取/转写"),
                # 批次 8.2：标题也一并给出，自检卡直接显示人话
                "title_text": f["title"] if f else "采集失败",
            }
        )
    return out


def _failed_jobs(limit: int = 20) -> list[dict[str, Any]]:
    store = get_db()
    rows = store.query(
        """
        SELECT id, item_id, kind, state, message, attempts, updated_at
        FROM jobs
        WHERE state = 'failed'
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    )
    return [
        {
            "id": r["id"],
            "item_id": r["item_id"],
            "kind": str(r["kind"] or ""),
            "message": str(r["message"] or ""),
            "attempts": r["attempts"],
            "updated_at": str(r["updated_at"] or ""),
        }
        for r in rows
    ]


def _checks() -> list[dict[str, Any]]:
    """关键组件是否就绪（只做轻量探测，不跑真实任务）。"""
    from app.core import ai_profiles

    cfg = get_config()
    checks: list[dict[str, Any]] = []

    bin_dir = Path(cfg.bin_dir) if str(cfg.bin_dir or "").strip() else Path.cwd() / "bin"
    for name, label in (("yt-dlp.exe", "yt-dlp 下载器"), ("ffmpeg.exe", "ffmpeg 转码")):
        p = bin_dir / name
        checks.append(
            {
                "key": name.split(".")[0],
                "label": label,
                "ok": p.exists(),
                "detail": str(p) if p.exists() else "缺少该文件：下载/转码类功能会失败",
            }
        )

    model_dir = str(cfg.asr.model_dir or "")
    asr_ok = bool(model_dir) and Path(model_dir).exists()
    checks.append(
        {
            "key": "asr",
            "label": "语音识别模型",
            "ok": asr_ok,
            "detail": model_dir if asr_ok else "未找到本地模型目录（settings → 转写模型里选一个并下载）",
        }
    )

    ps = ai_profiles.provider_settings()
    checks.append(
        {
            "key": "ai",
            "label": "AI 接口（写作链）",
            "ok": bool(ps.get("configured")) and bool(str(ps.get("model") or "").strip()),
            "detail": (
                f"{ps.get('profile_name') or '接口'} · {ps.get('model') or '未选模型'}"
                if ps.get("configured")
                else "还没有配置接口：设置 → 创作模型 → 接口设置"
            ),
        }
    )
    return checks


@router.get("")
async def diagnostics() -> dict[str, Any]:
    """一次性返回「哪里出错了 + 怎么办」，供设置页自检卡展示。"""
    errors = _log_errors()
    items = _failed_items()
    jobs = _failed_jobs()
    checks = _checks()
    bad_checks = [c for c in checks if not c["ok"]]
    pending = len(items) + len(jobs)
    if pending:
        summary = f"{len(items)} 条素材失败、{len(jobs)} 个任务失败"
    elif bad_checks:
        summary = f"{len(bad_checks)} 项组件未就绪"
    elif errors:
        summary = f"最近日志有 {len(errors)} 条告警（可展开看）"
    else:
        summary = "没有发现失败任务，组件也都就绪"
    return {
        "ok": True,
        "summary": summary,
        "checks": checks,
        "items": items,
        "jobs": jobs,
        "errors": errors,
    }
