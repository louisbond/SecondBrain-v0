"""A 层条目 API：队列列表、详情、手动补充。"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.core import vault as vault_mod
from app.services.ingest_service import get_ingest_service

router = APIRouter(prefix="/api/items", tags=["items"])
logger = logging.getLogger(__name__)

_MEDIA_SUFFIXES = (".mp4", ".m4a", ".mp3", ".webm", ".mov", ".wav", ".flv", ".mkv", ".aac")
_MIME_SUFFIX = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/aac": ".aac",
}


def _upload_suffix(file: UploadFile) -> str:
    """定上传文件后缀；手机传来的 filename 可能丢后缀，用 Content-Type 兜底。

    v72c：真机上传 135MB .mp4 收完 2–3 分钟后 400，最常见原因就是
    filename 被浏览器/微信改写。只兜底已知 MIME，未知类型照样拒绝。
    """
    raw_name = file.filename or ""
    suffix = Path(raw_name).suffix.lower()
    if suffix:
        return suffix
    mime = (file.content_type or "").split(";")[0].strip().lower()
    guessed = _MIME_SUFFIX.get(mime, "")
    logger.warning(
        "上传文件名无后缀，按 Content-Type=%r 兜底为 %r（原文件名 %r）",
        mime,
        guessed,
        raw_name,
    )
    return guessed


class ManualFillRequest(BaseModel):
    text: str
    title: str | None = None


class ItemPatchRequest(BaseModel):
    """标题 / 简介 / 正文的行内编辑。都不传 = 没有要改的东西。"""

    title: str | None = None
    ai_summary: str | None = None
    # v47：审阅时可以修正抓错的正文（OCR 错字、漏段、多打的导航栏文字）。
    # 改完要同步写回 A 层 md，否则文件与数据库各说各话。
    raw_text: str | None = None
    # v60：审阅区看到的是排版稿时，改动落在 layout_text（入库只认这份）。
    # 传空字符串 = 清掉排版稿，回到「不排版」。
    layout_text: str | None = None


@router.get("")
async def list_items(
    status: str | None = None,
    platform: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    svc = get_ingest_service()
    items = svc.list_items(status=status, platform=platform, limit=limit, offset=offset)
    return {"items": items, "count": len(items), "stats": svc.stats()}


@router.get("/by-inbox")
async def get_item_by_inbox(path: str) -> dict[str, Any]:
    """按 A 层路径（或裸文件名）回查条目（阅读页「查看原文」用）。

    v44 之前前端没有这个接口可用：openSource 拉 500 条列表在客户端
    按文件名过滤 —— 分页一深就「未找到对应条目」，且每次都整列表传输。
    """
    item = get_ingest_service().get_item_by_inbox(path)
    if item is None:
        raise HTTPException(status_code=404, detail="没有这个 A 层条目")
    return {"ok": True, "item": item}


@router.get("/{item_id}")
async def get_item(item_id: int) -> dict[str, Any]:
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    return item


@router.get("/{item_id}/content")
async def get_item_content(item_id: int) -> dict[str, Any]:
    """回查原文：A 层 md 全文（含字幕/正文）。"""
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    inbox_path = item.get("inbox_path")
    if not inbox_path:
        return {
            "item_id": item_id,
            "path": None,
            "text": item.get("raw_text") or "",
            "frontmatter": {},
            "body": item.get("raw_text") or "",
            # v48：排版结果（采集区「排版提示词」应用后写在这里）
            "layout_text": item.get("layout_text") or "",
        }

    path = Path(inbox_path)
    if not path.exists():
        return {
            "item_id": item_id,
            "path": str(path),
            "text": item.get("raw_text") or "",
            "frontmatter": {},
            "body": item.get("raw_text") or "",
            "layout_text": item.get("layout_text") or "",
            "missing": True,
        }

    fm, body = vault_mod.parse_frontmatter(path.read_text(encoding="utf-8"))
    return {
        "item_id": item_id,
        "path": str(path),
        "frontmatter": fm,
        "body": body,
        "text": item.get("raw_text") or "",
        # v48：排版结果（采集区「排版提示词」应用后写在这里）
        "layout_text": item.get("layout_text") or "",
    }


@router.get("/{item_id}/audio")
async def get_item_audio(item_id: int) -> Any:
    """归档音频（MP3）。

    用 FileResponse 是为了拿到 **Range 支持** —— 浏览器 `<audio>` 要边下边播、
    拖进度条，全靠 206 Partial Content。自己 read_bytes() 返回整个文件的话，
    10 分钟的音频要先下完 9.6MB 才能点播放。
    """
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    audio_path = str(item.get("audio_path") or "")
    if not audio_path or not Path(audio_path).exists():
        raise HTTPException(status_code=404, detail="这条素材还没有归档音频")
    return FileResponse(
        audio_path,
        media_type="audio/mpeg",
        filename=f"item{item_id}.mp3",
    )


@router.get("/{item_id}/segments")
async def get_item_segments(item_id: int) -> dict[str, Any]:
    """带时间戳的转写分段 —— 播放器点击跳转、人工校对用。"""
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    audio_hash = str(item.get("audio_hash") or "")
    base = {
        "item_id": item_id,
        "duration_ms": int(item.get("audio_ms") or 0),
        "has_audio": bool(item.get("audio_path")),
    }
    if not audio_hash:
        return {**base, "segments": []}

    from app.services.media_service import get_media_service

    data = get_media_service().load_segments(audio_hash)
    if data is None:
        return {**base, "segments": []}
    return {
        **base,
        "segments": data.get("segments") or [],
        "model": data.get("model") or "",
    }


@router.get("/{item_id}/export")
async def export_item(item_id: int, fmt: str = "srt") -> Response:
    """导出音频文本：SRT 字幕 / 纯文本。

    数据主权的一部分 —— 导出的 SRT 能直接进任意播放器、剪辑软件，
    不用被这个软件锁住。
    """
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    audio_hash = str(item.get("audio_hash") or "")
    segments: list[dict[str, Any]] = []
    if audio_hash:
        from app.services.media_service import get_media_service

        data = get_media_service().load_segments(audio_hash) or {}
        segments = list(data.get("segments") or [])

    text = str(item.get("raw_text") or "")
    if fmt == "txt" or not segments:
        body = text
        media_type = "text/plain; charset=utf-8"
        suffix = "txt"
    elif fmt == "segments":
        import json as _json

        body = _json.dumps(segments, ensure_ascii=False, indent=1)
        media_type = "application/json; charset=utf-8"
        suffix = "json"
    else:
        body = _to_srt(segments)
        media_type = "application/x-subrip; charset=utf-8"
        suffix = "srt"

    return Response(
        content=body.encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f"attachment; filename=item{item_id}.{suffix}; "
                f"filename*=UTF-8''item{item_id}.{suffix}"
            )
        },
    )


def _to_srt(segments: list[dict[str, Any]]) -> str:
    """分段 → SRT。时间格式必须是 HH:MM:SS,mmm（逗号不是小数点）。"""
    blocks: list[str] = []
    for index, seg in enumerate(segments, start=1):
        start = _srt_time(float(seg.get("start") or 0))
        end = _srt_time(float(seg.get("end") or 0))
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        blocks.append(f"{index}\n{start} --> {end}\n{text}\n")
    return "\n".join(blocks)


def _srt_time(seconds: float) -> str:
    total = max(0.0, seconds)
    hours = int(total // 3600)
    minutes = int((total % 3600) // 60)
    secs = int(total % 60)
    millis = int(round((total - int(total)) * 1000))
    if millis >= 1000:  # 四舍五入进位
        millis = 999
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _rollback_new_upload(item_id: int, target: Path | None = None) -> None:
    """撤销一次刚建立、但没能入队的上传（批次 4 的竞态兜底）。

    只删**本次新建**的东西：条目行、缓存区 md、incoming 临时文件。
    **不碰内容寻址的音频** —— 它可能被别的条目共享，而且留在归档目录
    里既不占界面也不影响功能（缓存清理会自己收走）。
    """
    from app.core.db import get_db

    db = get_db()
    row = db.query_one("SELECT inbox_path FROM items WHERE id = ?", (item_id,))
    paths: list[Path] = []
    if row is not None and row["inbox_path"]:
        paths.append(Path(str(row["inbox_path"])))
    if target is not None:
        paths.append(target)

    def _run(conn: Any) -> None:
        conn.execute("DELETE FROM jobs WHERE item_id = ?", (item_id,))
        conn.execute("DELETE FROM items WHERE id = ?", (item_id,))

    try:
        db.write_tx(_run)
    except Exception:  # noqa: BLE001 - 回滚失败不能吞掉真正的 429
        logger.warning("撤销未入队的上传失败：item=%s", item_id, exc_info=True)
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _read_chunk(file: UploadFile, size: int) -> bytes:
    """同步读一块上传内容（供 `asyncio.to_thread` 调用）。

    ## 为什么不能直接用 `await file.read(size)`

    `starlette.UploadFile.read()` 虽然是 `async def`，内部却是**同步**的
    `self.file.read(size)`；而且超过 1MB 的上传会被 SpooledTemporaryFile
    滚到磁盘上 —— 于是这一步实际是**同步读盘**，在事件循环里跑就会
    阻塞其它请求（这正是"上传时界面卡死"的一部分）。

    `asyncio.to_thread` 要求传**普通可调用对象**。传 `file.read` 会拿到
    async 版本、返回协程而不是字节，解包时直接炸（实测 HTTP 500）。
    所以这里显式取底层同步句柄。
    """
    return file.file.read(size)


def _archive_uploaded(item_id: int, target: Path, svc: Any) -> str:
    """把上传文件的音频归档，返回给用户看的那句说明（**同步函数**）。

    ## 为什么是同步的、还要单独成函数

    调用方是 `async def` 路由，而这里面每一步都是**阻塞**的磁盘/CPU 操作
    （写 md、PyAV 解码、mp3 编码）。在 async 里直接跑就会冻住 uvicorn
    事件循环 —— 用户上传视频时界面卡死、`/api/health` 超时，
    正是要修的那个现象。

    所以把它写成普通函数，由路由用 `await asyncio.to_thread(...)` 调用：
    阻塞活全部落在工作线程里，事件循环继续服务其它请求。

    ## 失败不抛

    归档失败不该让整个上传失败 —— ASR 也能直接从原视频解码，
    音频归档只是"人耳复核"的附加价值。
    """
    from app.services.media_service import get_media_service

    try:
        archived = get_media_service().archive(str(target))
        if not archived.ok:
            return ""
        svc.update_item(
            item_id,
            audio_path=archived.audio_path,
            audio_hash=archived.audio_hash,
            audio_ms=archived.duration_ms or None,
        )
        mb = Path(archived.audio_path).stat().st_size / 1024 / 1024
        return f"，音频已归档（{mb:.1f}MB MP3）"
    except Exception:  # noqa: BLE001 - 归档失败不影响转写
        return ""


def _prepare_media_item(
    svc: Any, item: dict[str, Any], item_id: int, target: Path
) -> str:
    """补传视频到**已有条目**：建占位原文 + 记 media_url + 归档音频。

    同样必须是**同步函数**，由路由丢线程池调用 —— 里面 `write_inbox`
    里有一次 `os.replace`。

    **关于"慢"的数字不要采信**：早期注释写过"12.4 秒"、后来改写过"2.0 秒"，
    两者都是 **AI 助手执行沙箱**里的读数（沙箱对写操作有约 2 秒的额外开销，
    `write_text` 与 `os.replace` 一样慢，5 条不同路径结果一致）。
    用户自己终端实测写 20MB 仅 0.06 秒。**所以这里没有需要优化的东西**，
    更不要因为"看起来慢"去换掉原子写。

    返回给用户看的那句归档说明（可能为空串）。
    """
    # 没有原文文件时先补一个占位，转写完 handle_asr 会把正文替换掉。
    # v70：这个占位同样只进缓存区 —— 补传视频不等于审阅通过，
    # 不能顺手把它写进 A 层（否则「导入即入库」又从后门回来了）。
    if not item.get("inbox_path"):
        path = svc.write_inbox(
            url=str(item.get("source_url") or ""),
            platform=str(item.get("platform") or "web"),
            title=str(item.get("title") or f"本地视频-{item_id}"),
            text="（等待本地视频转写）",
            extractor="media_asr_pending",
            asr=False,
            staged=True,
        )
        svc.update_item(item_id, inbox_path=path.as_posix())

    svc.update_item(item_id, media_url=f"file:{target.as_posix()}")
    return _archive_uploaded(item_id, target, svc)


@router.post("/upload")
async def upload_new_item(file: UploadFile = File(...)) -> dict[str, Any]:
    """直接上传视频/音频建条目 —— 不需要先有一个链接。

    **为什么需要这个入口**：抖音/快手匿名请求不给视频直链，小红书图文
    也没有音轨。用户实际的做法是「自己在 App 里保存视频，然后导入」。
    老流程要求「先粘链接建条目，再上传文件」，可这些来源的链接抓不出
    东西、甚至连标题都拿不到 —— 等于逼用户造假链接。

    去重按**整个文件的 sha256**（不是音频哈希）：无声视频也能去重。
    `source_url` 记成 `file://<sha256>`，保证 UNIQUE 不撞、reindex 时
    能正确回填（空串会撞唯一约束）。
    """
    # 批次 4：队列满就立刻拒，**在落盘/建条目之前**。
    #
    # 实测踩过：先落盘再入队，`enqueue` 抛 QueueFull 后接口返回 429，
    # 但条目已经建好了、文件也在 cache 里 —— 库里多一条永远不动的
    # 「排队中」，用户完全看不出来（他说"我明明看到提示没导入"）。
    from app.workers.queue import QueueFull, get_queue

    get_queue().ensure_capacity()

    import hashlib

    from app.core.db import get_db

    suffix = _upload_suffix(file)
    if suffix not in _MEDIA_SUFFIXES:
        logger.warning(
            "上传被拒：filename=%r suffix=%r content_type=%r",
            file.filename,
            suffix,
            file.content_type,
        )
        raise HTTPException(status_code=400, detail=f"只支持音视频文件：{', '.join(_MEDIA_SUFFIXES)}")

    from app.core.config import get_config

    cfg = get_config()
    incoming = cfg.cache_dir / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    import uuid

    stem = (file.filename or "upload").rsplit(".", 1)[0][:40]
    target = incoming / f"new_{uuid.uuid4().hex[:8]}{suffix}"

    digest = hashlib.sha256()
    written = 0
    limit_mb = max(1, int(cfg.media.max_file_mb))
    max_bytes = limit_mb * 1024 * 1024
    try:
        with target.open("wb") as fh:
            while True:
                # v71：读取也要丢线程池。
                #
                # `starlette.UploadFile.read()` 虽然是 `async def`，内部却是
                # **同步**的 `self.file.read(size)` —— 而且大文件早就被
                # SpooledTemporaryFile 滚到磁盘上了。所以这是同步读盘，
                # 和上面的 write 一样会占着事件循环。
                # `UploadFile.read` 是 async 方法（内部再同步读）——
                # 所以调它必须 await；把"读+写"合成一个同步函数丢线程池。
                chunk = await asyncio.to_thread(_read_chunk, file, 65536)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    fh.close()
                    target.unlink(missing_ok=True)
                    logger.warning(
                        "上传超限：filename=%r written=%.1fMB max=%dMB",
                        file.filename,
                        written / 1024 / 1024,
                        limit_mb,
                    )
                    raise HTTPException(
                        status_code=400,
                        detail=f"文件超过 {limit_mb}MB 上限，请剪辑后再试",
                    )
                digest.update(chunk)
                # v71：**丢线程池写盘**。
                #
                # 25MB 文件在 D 盘写一次实测约 8.7 秒，而 `fh.write()` 是
                # 同步阻塞的 —— 直接在事件循环里逐块写，等于整个上传期间
                # `/api/health` 与顶栏轮询全都没响应（用户看到的"卡死"里
                # 有相当一部分是这一段，不只是 PyAV 编码）。
                # 读 chunk 仍是 async 的（网络侧不占线程）。
                await asyncio.to_thread(fh.write, chunk)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"保存失败：{exc}") from exc

    if written == 0:
        target.unlink(missing_ok=True)
        logger.warning("上传空文件：filename=%r content_type=%r", file.filename, file.content_type)
        raise HTTPException(status_code=400, detail="文件是空的")

    file_hash = digest.hexdigest()
    source_url = f"file://{file_hash}"

    # 同一个文件传两次 → 直接返回已有条目，不新建
    #
    # v71aa（用户 2026-12-01）：「删除了的文件再导入还是显示已存在」。
    #
    # 以前这里只查 `source_url` 存不存在，**不校验文件还在不在**。
    # 用户把 A 层 md 删了（文件真的没了），items 记录却还在 →
    # 同一个视频再传一次就报「已存在，跳过」，永远导不进来。
    #
    # 链接采集那条路径早就用 `record_alive` 判过死记录了
    # （`ingest/dedupe.exact_hit`），但**本地文件上传是另一条入队路径**，
    # 这里漏了同一道校验 —— 典型的"修一处没扫同类"。
    #
    # 现在：命中记录但文件已不存在 → 当成新导入继续往下走。
    # 旧记录留着不管（`/api/items/orphan-cache` 那套清理会收走），
    # 这里重建一条即可 —— 唯一约束冲突时下面的 `_insert_item` 会复活它。
    db = get_db()
    existing = db.query_one(
        "SELECT id, title, status, raw_text, inbox_path FROM items WHERE source_url = ?",
        (source_url,),
    )
    if existing is not None:
        from app.services.ingest.url_parser import record_alive

        if record_alive(dict(existing)):
            target.unlink(missing_ok=True)
            return {
                "ok": True,
                "duplicate": True,
                "item_id": int(existing["id"]),
                "title": existing["title"],
                "status": existing["status"],
                "message": "这个文件已经导入过了，直接打开已有素材即可",
            }
        # 死记录：文件已被删除。删掉这条残骸再当新导入处理，
        # 否则下一步 INSERT 会撞 source_url 唯一约束。
        logger.info(
            "上传命中死记录（文件已删），清理后重新导入：id=%s status=%s",
            existing["id"],
            existing["status"],
        )

        def _drop_dead(conn: Any) -> None:
            conn.execute("DELETE FROM jobs WHERE item_id = ?", (int(existing["id"]),))
            conn.execute("DELETE FROM items WHERE id = ?", (int(existing["id"]),))

        # 必须丢线程池：db.write 是同步阻塞（单 writer 队列，最长等 120s），
        # 在 async def 里直接调会冻住整个事件循环 —— 不只是这个上传慢，
        # /api/health 和顶栏轮询全都会无响应。
        # （结构测试 `test_no_naked_db_write_in_async_route` 就是拦这个的。）
        await asyncio.to_thread(db.write, _drop_dead)

    title = stem or f"本地视频-{file_hash[:8]}"
    # 闭包把要用的标量先取出来：不要把 `file` / `target` 整个对象带进
    # 工作线程 —— `UploadFile` 的生命周期绑在请求上，在别的线程里读它
    # 既没必要也不安全。
    source_name = file.filename or ""
    media_ref = f"file:{target.as_posix()}"

    def _insert_item(conn: Any) -> Any:
        return conn.execute(
            "INSERT INTO items(source_url, platform, title, status, extractor, "
            "source_kind, source_name, source_path, media_url) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source_url,
                "local",
                title,
                "queued",
                "file_upload",
                "file",
                source_name,
                "",
                media_ref,
            ),
        )

    # **必须丢线程池**（v71b R7）。`db.write()` 内部是
    # `execute_write(func).result(timeout=120)` —— 同步阻塞最长 **120 秒**。
    # 它排在 SQLite 单 writer 队列里，前面有积压时（多实例争锁、
    # `busy_timeout=5000` 每次等 5 秒）会一路阻塞。
    #
    # 在 `async def` 里直接调它 = **冻住整个 uvicorn 事件循环**，
    # 不是"这一个请求慢"：用户日志里那三条 `GET /api/health` 的
    # `4021ms / 4022ms / 5.8ms` 就是这个形态 —— 前两条排队等着，
    # 循环一解冻就一起放行。
    #
    # 这处是上传主路径，也是日志里卡 28 秒那条，所以优先修。
    cur = await asyncio.to_thread(db.write, _insert_item)
    item_id = int(cur.lastrowid or 0)
    if item_id <= 0:
        raise HTTPException(status_code=500, detail="创建素材失败")

    svc = get_ingest_service()
    # v70：占位只进缓存区 —— 导入文件是「采集」，审阅通过才入 A 层。
    # 转写完 handle_asr 会把正文写到同一份缓存文件里。
    #
    # v71：**丢线程池**。`write_inbox` 里要 `write_note_atomic()` 写整份 md。
    #
    # **数字更正（2026-11-27，多轮实测）**：这里原本写着
    # 「12.4 秒（10.4s 在 `write_text`、2.0s 在 `nt.replace`）」。
    # 那一版拆解**是错的**，会把人引向"优化写盘"；12.4 秒本身也不可复现
    # （那是磁盘被并发部署占满时的读数）。
    #
    # 后续又测出更麻烦的一点：**这个延迟是间歇性的**。同一台机器同一天，
    # `write_text + replace` 实测出现过三档：
    #     2005 ms（慢档） / 1.3~2.8 ms（正常档） / 4026 ms（更慢档）
    # 读操作则始终 0.3~1.2 ms 不受影响。所以**任何"固定 N 秒"的说法都不成立**，
    # 也别再试着定位"到底哪一步慢"——它每次落在不同的调用上。
    #
    # 已知：用户自己终端实测写 20MB = 0.06 秒，Procmon 964 万个事件 0 个慢操作
    # → **这个延迟只存在于助手执行沙箱，用户机器上没有。**
    #
    # **但线程池必须保留**，理由与"慢多少"无关：不能赌磁盘状态。
    # 占用一上来它就会变成十几秒，而那会直接冻住整个事件循环。
    # 换句话说：这条 `to_thread` 买的是"最坏情况不冻住服务"，不是"变快"。
    path = await asyncio.to_thread(
        lambda: svc.write_inbox(
            url=source_url,
            platform="local",
            title=title,
            text="（等待本地视频转写）",
            extractor="file_upload",
            asr=False,
            staged=True,
        )
    )
    svc.update_item(item_id, inbox_path=path.as_posix())

    # 立刻抽音频归档：转写失败（无声视频）也有音频/封面文字可查。
    #
    # v71：丢线程池。`archive()` 里是 PyAV 解码 + libmp3lame 编码。
    #
    # **数字更正（2026-11-27）**：原写「25MB 音频实测 20.9 秒」。实测同一份
    # 62MB / 641 秒的视频，`extract_audio` 只要 **3.9 秒**；13 分 37 秒的
    # MP3 是 4.4 秒。PyAV 是**流式解码且只解音频轨**，所以耗时与文件体积
    # 关系不大、与音频时长同阶。20.9 秒那个数同样是磁盘被占满时的读数。
    #
    # 保留线程池的理由不变：3.9 秒仍然会冻住事件循环，而磁盘一忙就会更长。
    archived_note = await asyncio.to_thread(_archive_uploaded, item_id, target, svc)

    # 只标「采集中」：转写失败要能退回待采集，成功才由 handle_asr 落 extracted。
    # 以前这里直接写 extracted，转写还没跑界面就显示「已采集」。
    #
    # 批次 6 第 4 步：改走 `dispatch()` —— 它把「容量 → 状态 → 入队」
    # 这个顺序收在一处，入队失败时把状态兜回去。原来这里是
    # `transition("extracting")` 然后 `enqueue`，enqueue 抛了就地清条目重抛；
    # 现在还多一层保险：清条目前的回滚由 dispatch 负责。
    from app.services.ingest import dispatch as dispatch_mod

    res = dispatch_mod.dispatch(
        item_id=item_id,
        kind="asr",
        priority=4,
        set_status="extracting",
        svc=svc,
    )
    if not res.ok:
        if res.queue_full:
            # 竞态兜底：预检通过后，并发请求把名额抢完了（批量导入时几路并发）。
            # 刚建的东西只有「条目 + 缓存 md + incoming 文件」，清掉再抛 ——
            # 否则就是那条永远不动的僵尸。
            _rollback_new_upload(item_id, target)
            from app.workers.queue import QueueFull

            raise QueueFull(res.depth, res.limit) from None
        raise HTTPException(status_code=500, detail=res.message)
    return {
        "ok": True,
        "duplicate": False,
        "item_id": item_id,
        "title": title,
        "size": written,
        "message": f"已导入并排队转写{archived_note}",
    }


@router.post("/{item_id}/manual-fill")
async def manual_fill(item_id: int, req: ManualFillRequest) -> dict[str, Any]:
    """extract_failed 的行内手动粘贴兜底 → extracted → 排 ai job。"""
    svc = get_ingest_service()
    ok = svc.manual_fill(item_id, req.text, req.title)
    if not ok:
        raise HTTPException(status_code=400, detail="手动补充失败（内容为空或条目不存在）")
    return {"ok": True, "item": svc.get_item(item_id)}


@router.post("/{item_id}/upload-media")
async def upload_media(item_id: int, file: UploadFile = File(...)) -> dict[str, Any]:
    """上传本地视频/音频 → 排队转写成口播台词。

    100% 可靠的兜底：解析 API 会失效、分享链接会过期、Cookie 会掉登录，
    但用户从 App 保存到电脑的视频文件一定能转。转写全在本机 faster-whisper，
    文件不外发。适用于 extract_failed / raw_ready / extracted 的条目。
    """
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    # 已入库/已归档的条目被静默换掉正文，会和笔记库脱节 —— 明确拒绝。
    if str(item.get("status") or "") in ("reviewed", "archived"):
        raise HTTPException(status_code=400, detail="已入库/已归档的条目请先恢复为待核准再转写")

    # 批次 4：先问队列有没有位置 —— 这条会 transition 到 extracting，
    # 入队失败后状态会卡住（条目已经在了，但没有任何 job 推它）。
    from app.workers.queue import get_queue

    get_queue().ensure_capacity(item_id)

    suffix = _upload_suffix(file)
    if suffix not in _MEDIA_SUFFIXES:
        logger.warning(
            "上传被拒：filename=%r suffix=%r content_type=%r",
            file.filename,
            suffix,
            file.content_type,
        )
        raise HTTPException(status_code=400, detail=f"只支持音视频文件：{', '.join(_MEDIA_SUFFIXES)}")

    from app.core.config import get_config

    cfg = get_config()
    # 落临时区（可清），不再用 item{id}_upload 命名 —— 那个名字会覆盖上一次
    # 上传的文件，而且语义上是「缓存」，用户清缓存就把原始素材丢了。
    incoming = cfg.cache_dir / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    import uuid

    target = incoming / f"upload{item_id}_{uuid.uuid4().hex[:8]}{suffix}"

    limit_mb = max(1, int(cfg.media.max_file_mb))
    max_bytes = limit_mb * 1024 * 1024
    written = 0
    try:
        with target.open("wb") as fh:
            while True:
                # v71：读取也要丢线程池。
                #
                # `starlette.UploadFile.read()` 虽然是 `async def`，内部却是
                # **同步**的 `self.file.read(size)` —— 而且大文件早就被
                # SpooledTemporaryFile 滚到磁盘上了。所以这是同步读盘，
                # 和上面的 write 一样会占着事件循环。
                # `UploadFile.read` 是 async 方法（内部再同步读）——
                # 所以调它必须 await；把"读+写"合成一个同步函数丢线程池。
                chunk = await asyncio.to_thread(_read_chunk, file, 65536)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    fh.close()
                    target.unlink(missing_ok=True)
                    logger.warning(
                        "上传超限：filename=%r written=%.1fMB max=%dMB",
                        file.filename,
                        written / 1024 / 1024,
                        limit_mb,
                    )
                    raise HTTPException(
                        status_code=400,
                        detail=f"文件超过 {limit_mb}MB 上限，请剪辑后再试",
                    )
                # v71：丢线程池写盘（同 upload_new_item 的理由）——
                # `fh.write()` 阻塞，逐块在事件循环里写会让整个上传期间无响应。
                await asyncio.to_thread(fh.write, chunk)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"保存失败：{exc}") from exc
    if written == 0:
        target.unlink(missing_ok=True)
        logger.warning("上传空文件：filename=%r content_type=%r", file.filename, file.content_type)
        raise HTTPException(status_code=400, detail="文件是空的")

    # v71：**整段同步 IO 都要丢线程池**，不只是 archive()。
    #
    # **数字更正（2026-11-27，隔离环境实测）**：这里原本记的是
    #   · `svc.write_inbox(...)`  12.4s（10.4s 在 write_text、2.0s 在 replace）
    #   · `archive(...)`          20.9s（PyAV 解码 + mp3 编码）
    # 两个数都是磁盘被并发部署占满时的读数，**且拆解方向是错的**。实测：
    #   · write_inbox ≈ 2.0s，其中 write_text **1.6 ms**、os.replace **2.0 s**
    #     → 但这 2 秒是助手沙箱的开销（实测在 2 秒~40 秒间浮动），
    #       用户机器上不存在
    #   · extract_audio(62MB / 641s 视频) = **3.9 s**；13:37 的 MP3 = 4.4 s
    #     → PyAV 流式解码且只解音频轨，与体积关系不大、与音频时长同阶
    #
    # 教训不是"数字变了"，而是**当时的拆解把人引向了错误的优化方向**
    # （"write_text 10 秒"会让人去优化写盘）。更正后保留这些数字，是为了
    # 让以后看到"才 2 秒为什么还包线程池"的人知道：不能赌磁盘状态 ——
    # 一被占满它就会回到十几秒，而那时事件循环已经冻住了。
    #
    # 两段都在事件循环里跑 = `/api/health` 完全无响应、前端超时 →
    # 用户看到"上传时界面卡死"。这个结论不受数字更正影响。
    #
    # 只包 archive() 是不够的（第一版就是这么改的，实测 health 仍有
    # 20.6s + 24.2s 两次阻塞）—— 所以把"建占位 + 记 media_url + 归档"
    # 整块放进一个线程函数。它们本来就是一串同步操作，分开包只是多绕几圈。
    archived_note = await asyncio.to_thread(
        _prepare_media_item, svc, item, item_id, target
    )

    # v71aq：补传视频转写期间必须停在「抓取中」（extracting），不能再提前
    # 标成 extracted —— 否则条目会混进待审队列，且转写完成后没有
    # extracting→extracted 跃迁，审阅区不会自动重拉正文，用户看到原文一直空。
    # 转写完成后 handle_asr 会把状态带到「原文就绪」，旧摘要自然失效。
    # 个别状态（如已取消）不允许迁移，这时不阻塞转写本身。
    #
    # 批次 6 第 4 步：补传视频也是"用户提交一个新的转写任务"，
    # 同样受配额约束 —— 原来这条路**完全没查容量**，队列满时照样入队，
    # 等于从一个用户看不到的后门把配额撑爆。
    from app.services.ingest import dispatch as dispatch_mod

    res = dispatch_mod.dispatch(
        item_id=item_id,
        kind="asr",
        priority=5,
        set_status="extracting",
        svc=svc,
    )
    if not res.ok:
        if res.queue_full:
            from app.workers.queue import QueueFull

            raise QueueFull(res.depth, res.limit) from None
        raise HTTPException(status_code=500, detail=res.message)
    reset = True
    return {
        "ok": True,
        "item_id": item_id,
        "size": written,
        "state_reset": reset,
        "message": f"已排队转写{archived_note}，可在「任务状态」页看进度",
    }


@router.post("/{item_id}/retry")
async def retry_item(item_id: int) -> dict[str, Any]:
    """重试失败的条目（extract_failed / ai_failed / raw_ready）。"""
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    status = item.get("status")
    extractor = str(item.get("extractor") or "")
    # v31：**ASR 从没成功过的条目，重试要重跑 extract（那样才会走 ASR）**。
    #
    # 坑：这类条目 extractor 带 "+asr_failed" 后缀，正文只有一句简介。
    # 早先一律按 ai_failed → 重跑 AI，于是 AI 拿着 11 字的简介去摘要 ——
    # 摘要质量当然差，而且用户看到的还是"没转写"。
    #
    # 优先级最高：不管当前是什么状态，只要 ASR 失败过就重跑 extract。
    # （pending_review 也一样 —— 11 字正文生成的摘要没有意义。）
    #
    # 批次 6 第 4 步：三个分支都改走 `dispatch()` —— 它保证
    # 「先问容量 → 再改状态 → 最后入队，失败则把状态兜回去」。
    # 原来这里是手写的 `ensure_capacity` + `transition` + `enqueue` 三段，
    # ai 两个分支**根本没查容量**（只有 extract 那支查了）。
    from app.services.ingest import dispatch as dispatch_mod

    if "asr_failed" in extractor and status in (
        "ai_failed",
        "extracted",
        "raw_ready",
        "pending_review",
    ) or status == "extract_failed":
        # extract 是配额项 —— dispatch 内部会先问容量，
        # 满了就抛 QueueFull（且**什么都没改**）。
        res = dispatch_mod.dispatch(
            item_id=item_id,
            kind="extract",
            set_status="queued",
            svc=svc,
        )
    elif status == "ai_failed":
        res = dispatch_mod.dispatch(
            item_id=item_id,
            kind="ai",
            set_status="extracted",
            svc=svc,
        )
    elif status == "pending_review":
        # 用户对摘要/分区/标签不满意 → 重新分析一次
        # （只重跑 AI 阶段，不动 A 层原文，也不写 B 层）
        res = dispatch_mod.dispatch(
            item_id=item_id,
            kind="ai",
            set_status="extracted",
            svc=svc,
        )
    elif status in ("extracted", "ready_to_parse", "raw_ready"):
        # v69b：**这三个状态一律拒绝**，不再偷偷入 ai 队列。
        #
        # 历史包袱：v44 为了让「失败列表的重试按钮点了不报错」，把
        # extracted / ready_to_parse / raw_ready 统一塞进 ai 队列。
        # 后果是它们绕过了「审核通过」这道门 —— 用户在采集区点一下重试，
        # 素材就直接被 AI 总结、生成 B 层，正是 v69 第 5 条要堵的口子。
        #
        # 而且前端根本不会走到这里：
        #   `frontend/src/composables/review/stageHints.js` 的 REANALYZABLE
        #   只含 pending_review / ai_failed / extract_failed，
        #   所以「重新分析」按钮对这三种状态**不显示**。
        # 也就是说 v44 担心的"点了报错"，在界面上并不存在。
        #
        # 现在明确 400 + 可执行指引：去加工区点「生成 AI 总结」，
        # 那条路径会走 ai_processing 并留下可追溯的过渡状态。
        raise HTTPException(
            status_code=400,
            detail=f"当前状态 {status} 不可重试：原文已就绪，请到「加工区」点「生成 AI 总结」",
        )
    else:
        raise HTTPException(status_code=400, detail=f"当前状态 {status} 不可重试")

    if not res.ok:
        if res.queue_full:
            from app.workers.queue import QueueFull

            raise QueueFull(res.depth, res.limit) from None
        raise HTTPException(status_code=500, detail=res.message)
    return {"ok": True, "item": svc.get_item(item_id)}


def _sync_inbox_meta(
    item: Any, title: str | None, ai_summary: str | None, raw_text: str | None = None
) -> bool:
    """改标题/简介时同步 A 层 md，避免文件与数据库各说各话。"""
    raw = item.get("inbox_path")
    if not raw:
        return False
    path = Path(str(raw))
    if not path.exists():
        return False
    note = vault_mod.read_note(path)
    if note is None:
        return False
    fm = dict(note.frontmatter)
    body = note.body
    if title is not None:
        fm["title"] = title
        lines = body.splitlines(keepends=True)
        if lines and lines[0].startswith("# 原始内容："):
            lines[0] = f"# 原始内容：{title}\n"
            body = "".join(lines)
    if ai_summary is not None:
        fm["ai_summary"] = ai_summary
    # 改正文：**只换正文段**，OCR 段 / 来源段 / 用户自己加的段必须保留。
    #
    # 这里原来是（批次 6 第 3 步修）：
    #     head = f"# 原始内容：{head_title}\n\n"
    #     body = head + raw_text.strip() + "\n"
    # 效果是**整个文件只剩标题行 + 这段正文** —— OCR 段、`## 来源`、
    # 用户手写的 `## 我的笔记` 全部消失，而且完全静默（文件还是合法
    # markdown，只是内容没了）。这就是"编辑正文后画面文字不见了"的根因。
    if raw_text is not None:
        from app.services.ingest import inbox_doc

        doc = inbox_doc.AInboxDoc.parse(body)
        # 标题以调用方给的为准，没给就沿用文档里的（不要写成空）
        doc.title = title or doc.title or str(item.get("title") or "")
        doc.with_transcript(raw_text)
        body = doc.render()
    try:
        vault_mod.write_note_atomic(path, fm, body)
    except OSError:
        return False
    return True


@router.post("/{item_id}/confirm-collect")
async def confirm_collect(item_id: int) -> dict[str, Any]:
    """审阅通过：把"还没审过"的条目落定 → **写进 A 层** → 进加工队列（raw_ready）。

    v70（用户 2026-11-22 重新定义）：
        「待审阅的内容你可以放在与软件相关的缓存文件夹里，逻辑上是
          审阅通过才入库，现在是解析之后即入库」。

    所以这个接口现在是**唯一的 A 层入库动作**：
        1. `ingest.promote_inbox()` —— 把 `cache/review` 里的草稿搬进 `01_Inbox`；
        2. 状态迁移到 `raw_ready`（= 已入 A 层，等加工）。
    采集 worker 只写缓存区（见 pipeline 里的 write_inbox(staged=True)），
    所以「解析之后即入库」这条歧路已经不存在了。

    v71u（用户 2026-11-30）：「你全放审阅区，那核准区是干什么用的」。

    `pending_review` / `ai_failed` **不再出现在审阅区列表里**（它们已在 A 层，
    属于加工区核准区的活）。所以正常的审阅通过**只会**收到 `extracted`。

    但这两个状态仍然留在 `acceptable` 里，作为**兼容/兜底**：
      · 用户已经开着的旧页面还缓存着那几条（前端还没重新拉列表）；
      · 极端情况：条目已经进了 A 层、AI 也跑过，却没有 `raw_ready` 记录
        （历史数据）。这时让用户能把它推进加工区，比抛 409 更实用。

    区别在于：这不再是"设计上鼓励的路径"，而是**异常输入的兜底**。
    新流程里 `extracted` 是唯一入口 —— 见 `_REVIEW_QUEUE_STATUSES`。
    """
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    st = str(item.get("status") or "")
    # 正常路径只有 extracted；另两个是兼容历史/旧页面的兜底，不是设计意图
    acceptable = {"extracted", "pending_review", "ai_failed"}
    if st not in acceptable:
        raise HTTPException(
            status_code=409,
            detail=f"当前状态「{st}」不能作为待审阅条目入库（可接受：{', '.join(sorted(acceptable))}）",
        )
    # 先归位到 extracted，再走正常入库迁移
    if st != "extracted":
        svc.transition(item_id, "extracted")
    # v70：真正的入库 —— 缓存区草稿 → 01_Inbox
    inbox_path = ""
    try:
        inbox_path = svc.promote_inbox(item_id)
    except Exception as exc:  # noqa: BLE001 - 搬文件失败要报出来，不能假装成功
        raise HTTPException(status_code=500, detail=f"写入 A 层失败：{exc}") from exc
    svc.transition(item_id, "raw_ready")
    fresh = svc.get_item(item_id) or {}
    return {
        "ok": True,
        "inbox_path": inbox_path or str(fresh.get("inbox_path") or ""),
        "item": fresh,
    }


@router.patch("/{item_id}")
async def patch_item(item_id: int, body: ItemPatchRequest) -> dict[str, Any]:
    """行内改标题 / 简介（采集阶段觉得标题抓错了不必重新采集）。"""
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    title = body.title.strip() if body.title is not None else None
    if title is not None and not title:
        raise HTTPException(status_code=400, detail="标题不能为空")
    summary = body.ai_summary.strip() if body.ai_summary is not None else None
    raw_text = body.raw_text if body.raw_text is not None else None
    layout_text = body.layout_text if body.layout_text is not None else None
    if title is None and summary is None and raw_text is None and layout_text is None:
        raise HTTPException(status_code=400, detail="没有要修改的字段")

    extra: dict[str, Any] = {}
    if raw_text is not None:
        if not raw_text.strip():
            raise HTTPException(status_code=400, detail="正文不能为空")
        extra["raw_text"] = raw_text.strip()
    # 排版稿允许清空（用户点「无」或把排版稿删干净 → 入库回到原文）
    if layout_text is not None:
        extra["layout_text"] = layout_text.strip()
    svc.update_item(item_id, title=title, ai_summary=summary, **extra)
    synced = _sync_inbox_meta(item, title, summary, raw_text)
    # 标题变了 → A 层 md 文件名跟着改，否则文件永远叫「日期-旧标题」
    renamed_to = None
    if title and title != str(item.get("title") or ""):
        renamed_to = svc.rename_inbox(item_id, title)
    return {
        "ok": True,
        "synced_inbox": synced,
        "renamed_to": renamed_to,
        "item": svc.get_item(item_id),
    }


def _vault_rel(path_value: str) -> str:
    """绝对路径 → 笔记库相对路径（不在库内时返回空串）。"""
    from app.core.config import get_config

    if not path_value:
        return ""
    try:
        ap = Path(path_value).resolve()
        root = Path(get_config().vault.path).resolve()
        return ap.relative_to(root).as_posix()
    except (ValueError, OSError):
        return ""


_WIKILINK_RE = re.compile(r"\[\[([^\]\|#]+)")


def _wikilink_targets(path: Path) -> set[str]:
    """读一个 md 里所有 `[[...]]` 目标（去掉锚点与别名）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return {m.group(1).strip() for m in _WIKILINK_RE.finditer(text)}


def _scan_citation_notes(targets: set[str], skip: set[Path]) -> list[Path]:
    """扫 C 层（03_Notes）里引用了这些成品的笔记。

    `links` 表只在全量重建索引时写入，日常改稿不一定有记录；
    删除是不可逆操作，宁可多扫一遍磁盘也要把引用者列全。
    """
    from app.core.config import get_config

    out: list[Path] = []
    cfg = get_config()
    root = Path(cfg.vault.path) / cfg.vault.notes_dir
    if not root.is_dir() or not targets:
        return out
    for f in root.rglob("*.md"):
        if f.resolve() in skip:
            continue
        links = _wikilink_targets(f)
        if not links:
            continue
        if any(_link_matches(link, targets) for link in links):
            out.append(f)
    return out


def _link_matches(link: str, targets: set[str]) -> bool:
    """`[[02_Processed/2026-11-20-x]]` 与 `[[2026-11-20-x]]` 都算命中。"""
    raw = link[:-3] if link.lower().endswith(".md") else link
    if raw in targets:
        return True
    return Path(raw).name in targets


def _related_files(item: dict[str, Any]) -> dict[str, Any]:
    """v65：一条 A 层素材的派生物清单（删除前要提醒用户）。

    A→B/C 是 1:1 单向关系（用户 2026-11-20 定的）：删 A 素材时，
    它的 B 层成品与引用了该成品的 C 层笔记一起删；反过来删 B/C 不动 A。
    """
    from app.core.config import get_config
    from app.core.db import get_db

    db = get_db()
    out: dict[str, Any] = {
        "item_id": int(item.get("id") or 0),
        "title": str(item.get("title") or ""),
        "inbox": None,
        "audio": None,
        "processed": [],
        "citations": [],
    }
    inbox = str(item.get("inbox_path") or "")
    if inbox:
        p = Path(inbox)
        out["inbox"] = {"path": inbox, "exists": p.is_file(), "size": p.stat().st_size if p.is_file() else 0}
    audio = str(item.get("audio_path") or "")
    if audio:
        p = Path(audio)
        shared = False
        h = str(item.get("audio_hash") or "")
        if h:
            row = db.query_one(
                "SELECT COUNT(*) AS n FROM items WHERE audio_hash = ? AND id <> ?",
                (h, int(item.get("id") or 0)),
            )
            shared = bool(row and row["n"])
        out["audio"] = {
            "path": audio,
            "exists": p.is_file(),
            "size": p.stat().st_size if p.is_file() else 0,
            "shared": shared,
        }
    processed = str(item.get("processed_path") or "")
    if processed:
        b_rel = _vault_rel(processed)
        bp = Path(processed)
        out["processed"].append(
            {"path": processed, "rel": b_rel, "exists": bp.is_file(), "title": str(item.get("title") or "")}
        )
        # 引用了这条 B 层笔记的 C 层（原创）笔记：先查 links 索引，再扫盘兜底
        if b_rel:
            seen: set[Path] = {bp.resolve()}
            targets = {b_rel, b_rel.removesuffix(".md"), bp.name, bp.stem}
            try:
                rows = db.query(
                    "SELECT n.note_path, n.title FROM links l "
                    "JOIN notes b ON b.id = l.dst_note_id "
                    "JOIN notes n ON n.id = l.src_note_id "
                    "WHERE b.note_path IN (?, ?) AND l.kind = 'citation'",
                    (bp.as_posix(), b_rel),
                )
                for r in rows:
                    cpath = str(r["note_path"])
                    cp = Path(cpath)
                    if not cp.is_absolute():
                        cp = Path(get_config().vault.path) / cpath
                    if cp.resolve() in seen:
                        continue
                    seen.add(cp.resolve())
                    out["citations"].append(
                        {"path": str(cp), "exists": cp.is_file(), "title": str(r["title"] or "")}
                    )
            except Exception:  # noqa: BLE001 - 关联查询失败不该阻断删除
                pass
            # links 索引可能没建（只在全量重建时写过），再扫一遍 C 层兜底
            try:
                for f in _scan_citation_notes(targets, seen):
                    seen.add(f.resolve())
                    out["citations"].append(
                        {"path": str(f), "exists": f.is_file(), "title": f.stem}
                    )
            except Exception:  # noqa: BLE001 - 扫描失败不该阻断删除
                logger.warning("扫描 C 层引用失败：%s", b_rel, exc_info=True)
    return out


# 注意：这条必须放在 `/{item_id}` 系列**之前**。
# FastAPI 按注册顺序匹配，`/orphan-cache` 会被 `/{item_id}` 吃掉
# （item_id: int 转换失败 → 422），表现是"接口 404/422"而不是执行。
@router.get("/orphan-cache")
async def list_orphan_cache() -> dict[str, Any]:
    """列出缓存区里没有对应条目的孤儿 md（v71m，只读）。

    用户 2026-11-30：「库删干净了，怎么还有已存在，删除异常？」

    这些孤儿让新采集全被 `vault_hit()` 判成「已存在，跳过」。
    这个接口只列出来，不删；删除走下面的 `POST`。
    """
    svc = get_ingest_service()
    items = svc.find_orphan_cache()
    return {"ok": True, "count": len(items), "items": items}


@router.post("/orphan-cache/purge")
async def purge_orphan_cache() -> dict[str, Any]:
    """把孤儿缓存 md 搬进回收站（v71m，可恢复，不是直接删）。

    为什么不 `unlink`：那些 md 里有正文，用户可能想找回。搬进回收站
    后能在设置页看到并恢复。
    """
    from app.core import trash as trash_mod

    svc = get_ingest_service()
    orphans = svc.find_orphan_cache()
    if not orphans:
        return {"ok": True, "moved": 0, "failed": []}

    moved = 0
    failed: list[dict[str, str]] = []
    for rec in orphans:
        path = Path(str(rec.get("path") or ""))
        try:
            trash_mod.create(
                kind="orphan-cache",
                title=path.name,
                payload={},
                files=[path],
                extra={"reason": "缓存区孤儿 md（无对应条目）"},
            )
            moved += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不中断整批
            logger.warning("孤儿缓存搬运失败：%s", path, exc_info=True)
            failed.append({"name": path.name, "reason": str(exc)[:120]})
    logger.info("孤儿缓存清理：搬走 %s，失败 %s", moved, len(failed))
    return {"ok": True, "moved": moved, "failed": failed}


@router.get("/{item_id}/related")
async def related_files(item_id: int) -> dict[str, Any]:
    """删除前预览：这条素材会连带删掉哪些文件（A 层原文 / 音频 / B 层成品 / 引用它的 C 层）。"""
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    return {"ok": True, "related": _related_files(item)}


@router.delete("/{item_id}")
async def delete_item(item_id: int) -> dict[str, Any]:
    """删除采集素材，并级联删除它的派生物（v65，用户 2026-11-20 定）。

    A→B/C 是 1:1 单向关系：
      · 删 A 素材 → A 层 md / 归档音频 / B 层成品 / 引用了该成品的 C 层笔记 一起删
      · 删 B/C → 不动 A（那是原始素材）
    前端会先调 `GET /{id}/related` 把清单给用户确认，再调这里。
    MP3 是内容寻址共享的：还有别的条目引用同一 hash 时只删记录、保留文件。
    """
    from app.core.config import get_config
    from app.core.db import get_db

    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    db = get_db()
    audio_hash = str(item.get("audio_hash") or "")
    audio_shared = False
    if audio_hash:
        row = db.query_one(
            "SELECT COUNT(*) AS n FROM items WHERE audio_hash = ? AND id <> ?",
            (audio_hash, item_id),
        )
        audio_shared = bool(row and row["n"])

    # v65：先算出派生物清单（含引用 B 层的 C 层笔记），再动数据库
    related = _related_files(item)
    deleted_notes: list[str] = []
    from app.services.notes_service import get_notes_service

    notes_svc = get_notes_service()
    # 批次 9：**先给这条素材建回收站记录**（快照 + 把 A 层 md / 音频搬进去），
    # 再走后面的级联与真删。顺序反了就等于没有回收站。
    #
    # 音频共享时（别的条目也引用同一个 hash）不搬文件，只记路径 ——
    # 搬走会让另一条素材的播放直接断掉。
    trash_id = ""
    try:
        from app.core import trash as trash_mod

        # v71m（用户 2026-11-30）：「库删干净了，怎么还有已存在，删除异常？」
        # ## 根因：删记录时没删「缓存区 md」，留下孤儿把新采集挡在门外
        # 采集阶段的 md 落在 `<data>/cache/review/`（v70 起「审阅通过才
        # 入库」）。删除条目时这里只搬了 `inbox_path`（A 层 md）和音频，
        # **从没碰缓存区那一份** —— 于是：
        #   · 数据库里记录没了、A 层也没有；
        #   · 但 `data/cache/review/xxx.md` 还在；
        #   · `vault_hit()` 判重只看 md 是否存在于磁盘（不考虑有没有对应
        #     items 记录）→ 命中 → 新采集报「已存在，跳过」。
        # 用户看到的是"库都删干净了还说已存在"，而实际上是**缓存区
        # 攒了 20 个孤儿 md**。
        # 修法：删除时把缓存区 md 一起搬进回收站（可恢复），
        # 而不是直接 unlink —— 用户可能想找回内容。
        # 怎么找：`inbox_path` 指向 A 层时，同名文件可能还在
        # `staged_dir()` 里。所以按**文件名**去缓存目录找同名的。

        moved: list[Path] = []
        if item.get("inbox_path"):
            moved.append(Path(str(item["inbox_path"])))
        # 缓存区里同名的那一份（审阅前 md 的真正落点）
        try:
            inbox_p = str(item.get("inbox_path") or "")
            if inbox_p:
                # 复用上面已取到的 svc —— 不要在函数内再 import 同名函数，
                # 那会让 Python 把 `get_ingest_service` 判成本地变量，
                # 前面模块级的调用直接 F823（实测报错）。
                cached = svc.staged_dir() / Path(inbox_p).name
                if cached.is_file() and cached not in moved:
                    moved.append(cached)
        except Exception:  # noqa: BLE001 - 找缓存失败不该阻断删除
            logger.warning("删条目时定位缓存 md 失败：item=%s", item_id, exc_info=True)
        if not audio_shared and item.get("audio_path"):
            moved.append(Path(str(item["audio_path"])))
        media_url = str(item.get("media_url") or "")
        if media_url.startswith("file:"):
            moved.append(Path(media_url[5:]))
        if item.get("source_path"):
            moved.append(Path(str(item["source_path"])))

        meta = trash_mod.create(
            kind="item",
            title=str(item.get("title") or ""),
            payload=trash_mod.snapshot_items(db, item_id),
            files=moved,
            extra={
                "item_id": item_id,
                "audio_shared": audio_shared,
                "related_notes": [
                    str(x.get("rel") or x.get("path")) for x in (related.get("processed") or [])
                ],
            },
        )
        trash_id = str(meta.get("trash_id") or "")
    except Exception:  # noqa: BLE001 - 快照失败不该阻断删除，但要留痕
        logger.warning("素材删除未能存入回收站：item=%s", item_id, exc_info=True)

    # 先删 C 层引用（links 记录会随 B 层一起没掉，必须先取路径）
    # v58 / T2.4：delete_note 内部写 md + 重建 links，必须在线程里跑
    for c in related.get("citations") or []:
        try:
            if await asyncio.to_thread(notes_svc.delete_note, str(c["path"])):
                deleted_notes.append(str(c["path"]))
        except Exception:  # noqa: BLE001 - 单个文件删不掉不该阻断整条删除
            logger.warning("级联删除 C 层笔记失败：%s", c.get("path"), exc_info=True)
    for b in related.get("processed") or []:
        try:
            if await asyncio.to_thread(notes_svc.delete_note, str(b["path"])):
                deleted_notes.append(str(b["rel"] or b["path"]))
        except Exception:  # noqa: BLE001 - 单个文件删不掉不该阻断整条删除
            logger.warning("级联删除 B 层笔记失败：%s", b.get("path"), exc_info=True)

    def _run(conn: Any) -> None:
        conn.execute("DELETE FROM jobs WHERE item_id = ?", (item_id,))
        conn.execute(
            "DELETE FROM ai_suggestions WHERE note_path = ?", (f"item:{item_id}",)
        )
        conn.execute("DELETE FROM items WHERE id = ?", (item_id,))

    # **必须丢线程池**（v71b R7）：`db.write()` 是同步阻塞（最长 120 秒），
    # 在 `async def` 里直接调会冻住整个事件循环 —— 删除要做三次 DELETE
    # （jobs / ai_suggestions / items），条目多时事务本身也不短，
    # 叠上 writer 队列积压就可能几十秒。
    await asyncio.to_thread(db.write, _run)

    removed: list[str] = []
    candidates: list[Path] = []
    media_url = str(item.get("media_url") or "")
    # 批次 9：A 层 md / 音频 / 原视频 已经被 trash.create 搬进回收站了，
    # 这里只处理**不进回收站**的派生产物（分段 JSON / OCR JSON）——
    # 它们能从媒体重新生成，没有保留价值，留着只会越堆越多。
    # 注意 audio_shared 时音频没被搬走，但那也不能删（另一条在用）。
    if audio_hash and not audio_shared:
        media_dir = get_config().media_dir
        candidates.append(media_dir / "asr" / f"{audio_hash}.json")
        candidates.append(media_dir / "ocr" / f"{audio_hash}.json")
    candidates.append(get_config().media_dir / "ocr" / f"item{item_id}.json")

    for path in candidates:
        try:
            if path.is_file():
                path.unlink()
                removed.append(path.name)
        except OSError:
            pass

    return {
        "ok": True,
        "removed_files": len(removed),
        "audio_kept_shared": audio_shared,
        "deleted_notes": deleted_notes,
        "kept_notes": False,
        # 批次 9：告诉界面"东西进了回收站，30 天内可以找回" ——
        # 用户看到「已删除」会以为彻底没了，实际上还能救回来。
        "trash_id": trash_id,
        "recoverable": bool(trash_id),
    }
