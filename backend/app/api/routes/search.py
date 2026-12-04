"""搜索与阅读 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services.search_service import get_search_service

router = APIRouter(prefix="/api/search", tags=["search"])


class SmartSearchRequest(BaseModel):
    """智能检索（v68）：用一段描述去找文件。"""

    query: str = ""
    limit: int = 10


class SearchRequest(BaseModel):
    query: str = ""
    levels: list[str] | None = None
    tags: list[str] = Field(default_factory=list)
    partitions: list[str] = Field(default_factory=list)
    include_inbox: bool = False
    include_archived: bool = False
    limit: int = 30
    offset: int = 0


@router.post("")
async def search(req: SearchRequest) -> dict[str, Any]:
    """全文搜索（C 层权重 > B 层）+ 标签 AND 筛选。"""
    svc = get_search_service()
    return svc.search(
        query=req.query,
        levels=req.levels,
        tags=req.tags,
        partitions=req.partitions,
        include_inbox=req.include_inbox,
        include_archived=req.include_archived,
        limit=req.limit,
        offset=req.offset,
    )


@router.post("/smart")
async def smart_search(req: SmartSearchRequest) -> dict[str, Any]:
    """智能检索（v68）：本地模型把描述翻译成检索词，再多路召回。

    用户要求：「【智能检索】的功能是通过调用本地大模型对用户在搜索框输入的
    描述信息在 vault 目录中寻找出一个或多个相似的文件」。

    **必须 to_thread**：里面要调本地 9B（20–60 秒），同步跑会冻住
    uvicorn 事件循环 —— 连健康检查都不响应，前端会报"后端在执行长任务"。
    """
    import asyncio

    from app.services.smart_search_service import get_smart_search_service

    svc = get_smart_search_service()
    return await asyncio.to_thread(svc.search, req.query, req.limit)


@router.get("/vocabulary")
async def vocabulary() -> dict[str, Any]:
    """受控词表（侧栏）。"""
    svc = get_search_service()
    return svc.list_tags()


@router.get("/similar")
async def similar(note_path: str, top_k: int = 10) -> dict[str, Any]:
    """找相似（embedding 优先，不可用则降级关键词）。"""
    svc = get_search_service()
    return svc.similar(note_path, top_k=top_k)


@router.get("/backlinks")
async def backlinks(note_path: str) -> dict[str, Any]:
    """反链查询。"""
    svc = get_search_service()
    return {"note_path": note_path, "backlinks": svc.backlinks(note_path)}


@router.get("/graph")
async def graph(note_path: str) -> dict[str, Any]:
    """反链视图数据（echarts 树图）。"""
    svc = get_search_service()
    return svc.link_graph(note_path)
