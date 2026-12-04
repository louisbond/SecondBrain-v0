"""回顾 / 报表 API。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.services.recap_service import get_recap_service

router = APIRouter(prefix="/api/recap", tags=["recap"])


class ReportSaveRequest(BaseModel):
    """保存报表到 D 层（v68）。"""

    kind: str
    label: str
    body: str


class DailyRequest(BaseModel):
    start: str
    end: str


@router.get("/card")
async def card() -> dict[str, Any]:
    """回顾卡片（启动首页）。"""
    svc = get_recap_service()
    return svc.recap_card()


@router.post("/weekly")
async def weekly(week_offset: int = 0) -> dict[str, Any]:
    """生成周报（手动触发，写盘到 D 层）。"""
    svc = get_recap_service()
    return svc.weekly_report(week_offset=week_offset)


@router.get("/weekly-preview")
async def weekly_preview(week_offset: int = 0, with_digest: int = 1) -> dict[str, Any]:
    """周报弹窗的数据（v67）：本周统计 + 上周 AI 总结 + B/C 加权抽样。

    用户原话：「点击时前端会跳出一个窗口，窗口里会显示本周的工作详情……
    并把上周入库 b/c 层的所有文件做个总结（由本地大模型驱动）……
    还会在 b/c 层分别随机抽 3 到 5 个文件显示（非数学随机）」。

    **只算不写盘**：弹窗是"看一眼"，要落 D 层走 `POST /weekly`。

    `with_digest=0` 可以先拿统计与抽样、不跑模型 —— 弹窗先秒开显示数字，
    AI 总结那一段再单独请求，避免用户盯着空白等 40 秒。
    """
    svc = get_recap_service()
    data = svc.weekly_preview(week_offset=week_offset)
    if with_digest:
        data["digest"] = await _digest_async(svc, week_offset)
    return data


@router.post("/weekly-digest")
async def weekly_digest(week_offset: int = 0) -> dict[str, Any]:
    """只跑 AI 总结（弹窗第二阶段调用：先出数字，再补这段）。"""
    svc = get_recap_service()
    return await _digest_async(svc, week_offset)


async def _digest_async(svc: Any, week_offset: int) -> dict[str, Any]:
    """把阻塞的本地模型调用丢进线程池。

    **必须**这样做：本地 9B 一次 20–60 秒，直接在 async 路由里同步调用
    会把整个 uvicorn 事件循环冻住 —— 连 /api/health 都不响应，
    前端会弹「后端在执行长任务」，看起来像整个程序挂了。
    """
    return await asyncio.to_thread(svc.build_digest, week_offset)


@router.post("/daily")
async def daily(req: DailyRequest) -> dict[str, Any]:
    """生成日报（按需手动）。"""
    svc = get_recap_service()
    return svc.daily_report(req.start, req.end)


@router.post("/report")
async def build_report(kind: str = "weekly") -> dict[str, Any]:
    """生成报表（v68）：daily / weekly / monthly，走本地模型，只生成不落盘。

    用户要求：「列表选择报表种类，点击【生成】，调用本地大模型工作，
    进度在任务栏也要能看到」。

    进度上报由 `recap_service.build_report` 里的 `ai_activity` 负责 ——
    顶栏任务条读的就是那份状态（`/api/workbench/progress`）。
    这里必须 `to_thread`：本地模型几十秒，同步跑会冻住事件循环。
    """
    svc = get_recap_service()
    return await asyncio.to_thread(svc.build_report, kind)


@router.post("/report/save")
async def save_report(req: ReportSaveRequest) -> dict[str, Any]:
    """把报表存到 D 层 `_reports/reports/`（用户点【保存报表】）。"""
    svc = get_recap_service()
    return svc.save_report(req.kind, req.body, req.label)


@router.get("/reports")
async def list_reports() -> dict[str, Any]:
    """已生成的报表列表。"""
    from app.core.config import get_config

    cfg = get_config()
    reports_dir = cfg.vault.dir("reports")
    files: list[dict[str, Any]] = []
    if reports_dir.exists():
        for path in sorted(reports_dir.glob("*.md"), reverse=True):
            files.append(
                {
                    "name": path.name,
                    "path": path.as_posix(),
                    "size": path.stat().st_size,
                    "modified": path.stat().st_mtime,
                }
            )
    return {"reports": files}
