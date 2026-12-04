"""终止任务的判定：一条素材被用户手动终止后该落到哪个失败态。

用户要求（任务栏 ✕）：「点击即终止，进入失败队列」。
失败组认的状态是 `extract_failed` / `ai_failed`（见前端 useGlobalTasks 的 STAGES），
所以终止必须把条目推进到这两个状态之一，否则条目会从任务栏凭空消失。

为什么做成纯函数：判定逻辑与数据库、队列、路由无关，能单独测尽所有状态，
也避免把「状态 → 失败态」的映射散落在路由里。
"""

from __future__ import annotations

# 采集阶段的失败态 / AI 加工阶段的失败态
_COLLECT_FAILED = "extract_failed"
_AI_FAILED = "ai_failed"

TERMINATE_TARGETS: dict[str, str] = {
    # 采集链：排队 / 抓取中 / 已抓取但 ASR/OCR 还在跑
    "queued": _COLLECT_FAILED,
    "extracting": _COLLECT_FAILED,
    "extracted": _COLLECT_FAILED,
    # 加工链：未加工 / 待加工 / AI 处理中 / 待手核（用户否掉）
    "raw_ready": _AI_FAILED,
    "ready_to_parse": _AI_FAILED,
    "ai_processing": _AI_FAILED,
    "pending_review": _AI_FAILED,
}


def terminate_target(status: str) -> str | None:
    """这条素材被终止后应落到的失败态；已结束或未知状态返回 None。"""
    return TERMINATE_TARGETS.get(status)
