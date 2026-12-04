"""C 层笔记 API。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.notes_service import get_notes_service

router = APIRouter(prefix="/api/notes", tags=["notes"])


class CreateNoteRequest(BaseModel):
    title: str
    body: str = ""
    form: str = "fragment"
    tags: list[str] = Field(default_factory=list)
    partitions: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    digested: bool = False


class UpdateNoteRequest(BaseModel):
    title: str | None = None
    body: str | None = None
    form: str | None = None
    tags: list[str] | None = None
    partitions: list[str] | None = None
    digested: bool | None = None


class ImportRequest(BaseModel):
    content: str
    title: str | None = None


class InspirationRequest(BaseModel):
    title: str = ""
    body: str = ""
    top_k: int = 5


@router.get("")
async def list_notes(
    limit: int = 100, offset: int = 0, include_processed: bool = False
) -> dict[str, Any]:
    """笔记列表。`include_processed=true` 连 B 层成品一起返回（首页文件树用）。"""
    svc = get_notes_service()
    return {
        "notes": svc.list_notes(
            limit=limit, offset=offset, include_processed=include_processed
        )
    }


@router.post("")
async def create_note(req: CreateNoteRequest) -> dict[str, Any]:
    svc = get_notes_service()
    # v58 / T2.2：create_note 写 md + db + 全库 links 重建，必须在线程里跑
    return await asyncio.to_thread(
        svc.create_note,
        title=req.title,
        body=req.body,
        form=req.form,
        tags=req.tags,
        partitions=req.partitions,
        citations=req.citations,
        digested=req.digested,
    )


@router.get("/backlinks")
async def backlinks(path: str, limit: int = 50) -> dict[str, Any]:
    """反向链接：谁引用了这篇笔记。

    必须声明在 `/{note_path:path}` **之前** —— 否则 "backlinks" 会被
    当成一篇笔记的路径，返回 404 而不是反链列表。
    """
    return {"backlinks": get_notes_service().backlinks(path, limit=limit)}


@router.get("/suggest")
async def suggest(q: str = "", limit: int = 12) -> dict[str, Any]:
    """双链补全候选。同样必须排在 catch-all 之前。"""
    return {"items": get_notes_service().suggest(q, limit=limit)}

class ArchiveSuggestRequest(BaseModel):
    title: str = ""
    body: str = ""


@router.post("/archive-suggest")
async def archive_suggest(
    req: ArchiveSuggestRequest, mode: str = "ai"
) -> dict[str, Any]:
    """原创区入库前的「归档建议」：给一段正文，出标签 + 分区候选。

    V62 定的口径是「归档建议只在加工区/原创区入库流程前起作用」。
    加工区走 `POST /api/review/{id}/suggest`（有 item_id），
    原创区写的是全新正文、没有 id，所以单独给一条不依赖素材的入口。

    只算不写：不建笔记、不改词表，勾不勾由用户在 chip 上决定。
    模型不可用时退回 jieba 关键词 —— 按钮点了一定要有反馈，
    静默返回空数组会让人以为功能坏了。
    """
    import asyncio

    body = (req.body or "").strip()
    if not body:
        raise HTTPException(status_code=400, detail="正文是空的，先写点内容再生成建议")

    tags: list[str] = []
    partitions: list[str] = []
    new_partitions: list[str] = []
    engine = "ai"

    # v72d：mode=keyword 走纯规则秒出，完全不碰本地大模型。
    # 放在模型调用之前，快路径不会被 ollama 的 300s 超时或串行锁拖住。
    if mode == "keyword":
        from app.services.quick_suggest import quick_suggest

        quick = quick_suggest(req.title.strip(), body)
        return {
            "ok": True,
            "tags": quick["tags"],
            "partitions": quick["partitions"],
            "new_partitions": [],
            "new_tags": quick.get("new_tags", []),
            "engine": "keyword",
            "source": "original",
        }

    try:
        from app.core import ai_activity
        from app.providers.ai_service import get_ai_service

        # v70z（用户 2026-11-24）：「该功能异常，且据此在内的所有点击运行
        # 模块都要在状态栏看到进度详情」。
        #
        # v71ar：估时与加工区 review.py 统一为 `10 + len/35`（3000 字≈96s，
        # 落在本地模型实测 1–3 分钟区间）。此前这里用 `8 + len/40`，
        # 同一台机器两处给出不同 ETA，用户当然觉得"时间不准"。
        # 精确剩余时间由后端 ai_activity.eta_s 下发，文案只说量级。
        _est = 10.0 + max(0, len(body)) / 35.0
        ai_activity.start("原创区归档建议", stage="生成标签与分区", est_s=_est)
        try:
            # 同加工区：阻塞的模型调用必须走线程池，否则事件循环被冻住
            result = await asyncio.to_thread(
                get_ai_service().analyze_quick, body, req.title.strip()
            )
        finally:
            ai_activity.finish()
        if result.ok:
            tags = [str(t) for t in result.tags]
            tags += [
                str(t.get("name") or "")
                for t in result.new_tags
                if isinstance(t, dict)
            ]
            tags += [str(k) for k in result.keywords]
            partitions = [str(p) for p in result.partitions]
            new_partitions = [
                str(p.get("name") or "")
                for p in result.new_partitions
                if isinstance(p, dict)
            ]
    except Exception:  # noqa: BLE001 - ollama 没起来也要给可用建议
        pass

    if not tags:
        engine = "keyword"
        try:
            import jieba.analyse

            tags = [str(t) for t in jieba.analyse.extract_tags(body, topK=10)]
        except Exception:  # noqa: BLE001
            tags = []

    def _dedupe(items: list[str], cap: int) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in items:
            name = raw.strip()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
        return out[:cap]

    return {
        "ok": True,
        "tags": _dedupe(tags, 12),
        "partitions": _dedupe(partitions, 3),
        "new_partitions": _dedupe(new_partitions, 3),
        "engine": engine,
        "source": "original",
    }


@router.get("/uncategorized")
async def uncategorized(limit: int = 50) -> dict[str, Any]:
    """未归类的笔记（没有任何分区关联、且未归档）。

    任务栏右侧的「未归类 · 库中 N 条」入口就靠这个接口。
    同样必须排在 catch-all `/{note_path:path}` 之前，
    否则 "uncategorized" 会被当成一篇笔记的路径。
    """
    data = get_notes_service().list_uncategorized(limit=limit)
    return {"ok": True, **data}


@router.get("/{note_path:path}")
async def get_note(note_path: str) -> dict[str, Any]:
    svc = get_notes_service()
    note = svc.get_note(note_path)
    if note is None:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return note


@router.put("/{note_path:path}")
async def update_note(note_path: str, req: UpdateNoteRequest) -> dict[str, Any]:
    svc = get_notes_service()
    try:
        # v58 / T2.2：同 create_note，写 md + 全库 links 重建
        return await asyncio.to_thread(
            svc.update_note,
            note_path,
            title=req.title,
            body=req.body,
            form=req.form,
            tags=req.tags,
            partitions=req.partitions,
            digested=req.digested,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        # 路径越界（不在知识库内）—— 明确拒绝，不要变成 500
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{note_path:path}")
async def delete_note(note_path: str, cascade: bool = True) -> dict[str, Any]:
    """删除笔记。A/B 层会级联清理 items 与派生物（v71aa）。

    `cascade=False` 只删这一个文件（接口保留给"我只想删文件"的场景）。

    ## 为什么改成级联（用户 2026-12-01）

    以前这里只删 md + 清索引，**完全不碰 items 表**。后果是一串连锁问题：
      · 从知识库树删 A 层文件后，任务栏那条仍是 `reviewed`，
        显示「文件已被删除」，用户以为"删除失败"；
      · B 层成品和引用它的 C 层笔记留在磁盘上，变成孤儿；
      · 再导入同一条时去重查到残留记录 → 「已存在，跳过」，
        可用户明明已经把文件删了。

    `delete_note` 是同步阻塞（读 md + 搬回收站 + 多张表 DELETE），
    必须丢线程池 —— 在 `async def` 里直接调会冻住事件循环，
    连 `/api/health` 都不响（项目里踩过）。
    """
    svc = get_notes_service()
    ok = await asyncio.to_thread(svc.delete_note, note_path, cascade)
    if not ok:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return {"ok": True, "cascade": cascade}


@router.post("/import")
async def import_external(req: ImportRequest) -> dict[str, Any]:
    """外部导入：粘贴 md 或纯文本 → 自动建 C 层笔记。"""
    svc = get_notes_service()
    try:
        return svc.import_external(req.content, req.title)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/inspiration")
async def inspiration(req: InspirationRequest) -> dict[str, Any]:
    """C 层编辑时的"你可能想引用"。"""
    svc = get_notes_service()
    return svc.inspiration(req.title, req.body, top_k=req.top_k)


@router.post("/{note_path:path}/archive")
async def archive(note_path: str) -> dict[str, Any]:
    """手动归档 → 99_Archive/。"""
    svc = get_notes_service()
    try:
        return svc.archive(note_path)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class ManuscriptIn(BaseModel):
    note_path: str
    manuscript: str = ""


@router.post("/manuscript")
async def fill_manuscript(req: ManuscriptIn) -> dict[str, Any]:
    """补写个人手稿（已入库但手稿为空的 B 层笔记）。

    设计文档 §438 的软门槛：确认入库时手稿可以留空，
    但条目会进「待补手稿」清单 —— 这里就是那个清单的补写入口。

    note_path 走请求体而不是 URL 路径：`{note_path:path}` 是贪婪匹配，
    放在路径里会被前面的 PUT /{note_path:path} 抢先命中。
    """
    svc = get_notes_service()
    try:
        return svc.fill_manuscript(req.note_path, req.manuscript)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class MoveNoteRequest(BaseModel):
    note_path: str
    to_dir: str


class RenameNoteRequest(BaseModel):
    """v64：文件管理页原地改名（只换文件名，不换目录）。"""

    note_path: str
    new_name: str


@router.post("/move")
async def move_note(req: MoveNoteRequest) -> dict[str, Any]:
    """把笔记移动到另一个目录（首页文件树拖拽用）。

    只改物理位置 + notes.note_path，frontmatter 里若有相对引用需要用户自行确认
    （Obsidian 打开时会提示更新链接）。
    """
    from pathlib import Path

    from app.core.config import get_config

    cfg = get_config()
    root = cfg.vault.path.resolve()
    # v64：前端传的是库内相对路径（"03_Notes/方法论"），直接 Path().resolve()
    # 会按进程 cwd 解析，落到 backend/ 下 → 被误判成「不在知识库内」。
    # 相对路径统一按 vault 根拼接。
    src = Path(req.note_path)
    if not src.is_absolute():
        src = root / src
    dst_dir = Path(req.to_dir)
    if not dst_dir.is_absolute():
        dst_dir = root / dst_dir

    try:
        dst_dir.resolve().relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="目标目录不在知识库内") from None
    if not src.exists():
        raise HTTPException(status_code=404, detail="笔记不存在")
    if src.suffix.lower() != ".md":
        raise HTTPException(status_code=400, detail="只能移动 .md 笔记")

    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    if dst.resolve() == src.resolve():
        return {"ok": True, "note_path": str(src), "moved": False}
    if dst.exists():
        raise HTTPException(
            status_code=409, detail=f"目标目录已有同名文件：{src.name}"
        )

    old_path = src.resolve().relative_to(root).as_posix()
    new_path = dst.resolve().relative_to(root).as_posix()

    # v71ac 批次 2：capture 必须在物理移动**之前**（旧快照），
    # 否则 resolver 只认新路径，所有 [[旧名]] 都会漏改。
    from app.services import relink_service as rs

    cap = await asyncio.to_thread(rs.capture, root)
    src.rename(dst)
    # relink 统一改 md 文本 + notes/items/graph_edges 路径 + 重建 links 表。
    # 同步 IO（写全库 md + db.write）必须丢线程池，否则冻住事件循环。
    rel = await asyncio.to_thread(rs.relink_with_capture, cap, [rs.PathChange(old_path, new_path)])
    return {"ok": True, "note_path": new_path, "moved": True, "relink": rel.as_dict()}


@router.post("/rename")
async def rename_note(req: RenameNoteRequest) -> dict[str, Any]:
    """原地改名（v64，文件管理页用）。

    用户反馈「文件管理点进去只能看，没有实际逻辑」——所以补上改名：
    只改文件名、不换目录，`.md` 后缀可省；同时把 notes.note_path 与
    items 里记录的 inbox_path / processed_path 一起改掉，否则首页文件树、
    审阅区、加工区会指向已经不存在的旧文件。
    """
    from app.core.config import get_config

    root = get_config().vault.path.resolve()
    src = Path(req.note_path)
    if not src.is_absolute():
        src = root / src
    try:
        src.resolve().relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="文件不在知识库内") from None
    if not src.exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    if src.suffix.lower() != ".md":
        raise HTTPException(status_code=400, detail="只能重命名 .md 笔记")

    raw = req.new_name.strip()
    if not raw:
        raise HTTPException(status_code=400, detail="新文件名不能为空")
    for ch in '\\/:*?"<>|':
        if ch in raw:
            raise HTTPException(status_code=400, detail=f'文件名不能包含「{ch}」')
    name = raw if raw.lower().endswith(".md") else raw + ".md"
    dst = src.with_name(name)
    if dst.resolve() == src.resolve():
        return {"ok": True, "note_path": str(src), "renamed": False}
    if dst.exists():
        raise HTTPException(status_code=409, detail=f"同目录已有同名文件：{name}")

    old_path = src.resolve().relative_to(root).as_posix()
    new_path = dst.resolve().relative_to(root).as_posix()

    # v71ac 批次 2：与 move 同一套 relink（用户硬规矩"改一处扫同类"）
    from app.services import relink_service as rs

    cap = await asyncio.to_thread(rs.capture, root)
    src.rename(dst)
    rel = await asyncio.to_thread(rs.relink_with_capture, cap, [rs.PathChange(old_path, new_path)])
    return {"ok": True, "note_path": new_path, "renamed": True, "relink": rel.as_dict()}
