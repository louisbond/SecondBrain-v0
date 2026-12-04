"""文件夹（= 分区）CRUD 路由（v71ac，2026-12-02）。

目录写操作一律走 folder_service（磁盘 + partitions 表双向同步）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.folder_service import get_folder_service

router = APIRouter(prefix="/api/folders", tags=["folders"])


class FolderIn(BaseModel):
    name: str
    parent: str = "03_Notes"
    source: str = "new"  # new | import（import 一律强制 C 层）


class FolderRename(BaseModel):
    name: str


class FolderMove(BaseModel):
    parent: str


class FolderDelete(BaseModel):
    digest: str


@router.get("/manifest")
async def folder_manifest(path: str) -> dict[str, Any]:
    """删除前先看清单：文件数、引用数、分区子树。"""
    try:
        return get_folder_service().manifest(path).as_dict()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("")
async def create_folder(body: FolderIn) -> dict[str, Any]:
    try:
        return await _run(get_folder_service().create, body.name, body.parent, source=body.source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/rename")
async def rename_folder(path: str, body: FolderRename) -> dict[str, Any]:
    try:
        return await _run(get_folder_service().rename, path, body.name)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/move")
async def move_folder(path: str, body: FolderMove) -> dict[str, Any]:
    try:
        return await _run(get_folder_service().move, path, body.parent)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("")
async def delete_folder(path: str, body: FolderDelete) -> dict[str, Any]:
    try:
        return await _run(get_folder_service().delete, path, body.digest)
    except ValueError as exc:
        # digest 不一致用 409，让前端重新拉清单
        code = 409 if "内容已变化" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


async def _run(fn: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """目录操作含磁盘 IO 与 SQLite 写入，一律丢线程池，别冻事件循环。"""
    import asyncio

    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"文件系统操作失败：{exc}") from exc
