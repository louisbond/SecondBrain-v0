"""任务队列 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.core.db import get_db
from app.core.termination import terminate_target
from app.services.ingest_service import get_ingest_service
from app.workers.queue import get_queue

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("")
async def list_jobs(
    state: str | None = None, kind: str | None = None, limit: int = 50
) -> dict[str, Any]:
    queue = get_queue()
    return {
        "jobs": queue.list_jobs(state=state, kind=kind, limit=limit),
        "stats": queue.queue_stats(),
    }


@router.post("/retry-failed")
async def retry_failed() -> dict[str, Any]:
    queue = get_queue()
    count = queue.retry_failed()
    return {"ok": True, "count": count}


@router.post("/terminate/{item_id}")
async def terminate(item_id: int) -> dict[str, Any]:
    """任务栏 ✕：终止这条素材，转入失败队列。

    与 `/{job_id}/cancel` 的区别：用户点的是**文件**（item），不是某个 job。
    一条素材在采集/加工链上可能同时有多个 job（extract + asr + ai），
    所以这里按 item 批量取消，并把条目推进到失败组，
    否则它既不跑也不在任务栏任何组里显示 —— 用户以为程序把它吞了。
    """
    row = get_db().query_one("SELECT status FROM items WHERE id = ?", (item_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    current = str(row["status"] or "")
    target = terminate_target(current)
    if target is None:
        return {
            "ok": False,
            "from": current,
            "message": "这条已经结束了，终止不了",
        }

    cancelled = get_queue().cancel_for_item(item_id)
    changed = get_ingest_service().transition(
        item_id,
        target,
        error_reason="用户手动终止",
        error_detail=f"从 {current} 手动终止，原任务 {cancelled} 条已取消",
    )
    if not changed:
        # 状态机拒绝了迁移（例如并发下条目已被 worker 推进）——
        # 任务已取消但条目没进失败组，必须在响应里说清楚。
        return {
            "ok": False,
            "from": current,
            "cancelled_jobs": cancelled,
            "message": "状态已变化，未能转入失败队列，请刷新后再试",
        }

    return {
        "ok": True,
        "from": current,
        "to": target,
        "cancelled_jobs": cancelled,
    }


@router.post("/{job_id}/cancel")
async def cancel(job_id: int) -> dict[str, Any]:
    queue = get_queue()
    ok = queue.cancel(job_id)
    return {"ok": ok}
