"""回收站接口（批次 9）。

三个动作，都只接受 `trash_id`：

| 方法 | 路径 | 做什么 |
|---|---|---|
| GET | `/api/trash` | 列出回收站里的条目（含剩余天数、体积） |
| POST | `/api/trash/{id}/restore` | 恢复：文件搬回 + 行插回 + 重建索引 |
| DELETE | `/api/trash/{id}` | 彻底删除（不可恢复） |
| DELETE | `/api/trash/batch` | 批量彻底删除（单条失败不中断整批） |

为什么不做「批量恢复」：回收站里的东西本来就该是少量误删
（批量删 50 条还能全恢复，说明用户其实想撤回一次批量操作，
那该在删除那一刻给撤销，而不是事后到回收站里挑）。

**批量删除是例外（v71k）**：界面上多选后点「彻底删除」是很自然的动作，
逐条发请求会让 114 项变成 114 次往返（每次都要走一遍 HTTP + 鉴权 + 路由）。
所以补了 `DELETE /api/trash/batch`，但它**只做循环调用同一个 purge**，
不另写一套删除逻辑 —— 两套删除实现迟早会漂移（比如一处清了 vectors、
另一处没清），而这类漂移只能靠"删了之后搜不到/还能搜到"才被发现。

`GET /api/trash/{id}` 返回详情（快照里的标题、当时的失败原因等），
给"到底删了什么"用的 —— 恢复前用户应该能看清。
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/trash", tags=["trash"])


class BatchPurgeRequest(BaseModel):
    """批量删除的请求体。

    `max_length` 是**防滥用**而不是产品限制：一次 DELETE 删掉上万条
    会让磁盘 IO 长时间占满（每条都要 rmtree 一个目录树），
    而这期间其它写操作全在等。超出上限时返回 422 让前端分批。
    """

    # 收 `str | int`：真实的 trash_id 是 `20261127-002457-65bb53d8` 这种字符串，
    # 但前端/外部调用方照数字序号写 `[1,2,3]` 也常见。**宽松收进来再归一化**，
    # 让它落进 `failed` 拿一句人话，而不是 422 让调用方猜哪里不对
    # （422 的报错是 pydantic 的字段路径，前端只能原样甩给用户）。
    ids: list[str | int] = Field(default_factory=list, max_length=2000)


@router.get("")
async def list_trash() -> dict[str, Any]:
    """回收站列表（新的在前）。

    每项带 `days_left`：`null` 表示永久保留（`trash_keep_days = 0`），
    界面据此决定要不要显示"还剩 N 天"。
    """
    from app.services import trash_service

    entries = trash_service.list_entries()
    for e in entries:
        e["size"] = trash_service.size_of(str(e["trash_id"]))
    from app.core.config import get_config

    return {
        "entries": entries,
        "count": len(entries),
        "keep_days": int(get_config().maintain.trash_keep_days),
    }


@router.get("/{trash_id}")
async def get_trash(trash_id: str) -> dict[str, Any]:
    """回收站详情：删了什么、有哪些文件、当时的失败原因。"""
    from app.core import trash as trash_mod

    try:
        meta = trash_mod.load(trash_id)
    except trash_mod.TrashMissing as exc:
        raise HTTPException(status_code=404, detail="回收站里没有这一条（可能已过期清理）") from exc
    payload = meta.get("payload") or {}
    items = payload.get("items") or []
    notes = payload.get("notes") or []
    row = items[0] if items else (notes[0] if notes else {})
    return {
        "ok": True,
        "trash_id": meta.get("trash_id"),
        "kind": meta.get("kind"),
        "title": meta.get("title"),
        "deleted_at": meta.get("deleted_at"),
        "expires_at": meta.get("expires_at"),
        "files": meta.get("files") or [],
        "item": {
            "status": row.get("status"),
            "source_url": row.get("source_url"),
            "error_reason": row.get("error_reason"),
            "extractor": row.get("extractor"),
        }
        if items
        else None,
        "note": {"level": row.get("level"), "note_path": row.get("note_path")} if notes else None,
        # 原始快照原样带出去（排查用；体量不大，一条素材的 items 行就几十个字段）
        "payload_preview": json.loads(json.dumps(payload, ensure_ascii=False, default=str)),
    }


@router.post("/{trash_id}/restore")
async def restore_trash(trash_id: str) -> dict[str, Any]:
    """恢复一条。返回新 id 与 warnings（有 warning 说明没能 100% 还原）。"""
    from app.core import trash as trash_mod
    from app.services import trash_service

    try:
        return trash_service.restore(trash_id)
    except trash_mod.TrashMissing as exc:
        raise HTTPException(status_code=404, detail="回收站里没有这一条（可能已过期清理）") from exc
    except Exception as exc:  # noqa: BLE001 - 恢复失败要报原文，不能吞成 500 无信息
        raise HTTPException(status_code=500, detail=f"恢复失败：{exc}") from exc


@router.delete("/batch")
async def purge_trash_batch(req: BatchPurgeRequest) -> dict[str, Any]:
    """批量彻底删除，不可恢复（v71k）。

    ## 语义（前端已按这个写，字段名不许改）

    请求 `{"ids": ["20261127-...", ...]}` →
    响应 `{"ok": true, "deleted": 3, "failed": [{"id": "...", "reason": "..."}]}`

    ## 三条必须守住的行为

    1. **单条失败不中断整批**：一条记录的文件被外部删掉/权限被拒，
       不该让后面 100 条都删不掉。逐条 try，把失败收集进 `failed`。
    2. **幂等**：同一个 id 删两次，第二次进 `failed` 而不是 500。
       前端连点/重试/网络超时重发都会造成重复 id，抛 500 会让用户
       以为"删除功能坏了"，而实际什么都没坏。
    3. **空数组直接回 0**，不报 400：前端多选后取消全选再点删除，
       发过来就是空数组 —— 那是正常操作不是错误。

    ## 为什么串行而不并发

    每条 purge 内部是 `shutil.rmtree`，属于磁盘同步 IO。并发 rmtree
    在 Windows 上很容易撞到「目录被占用」（杀软/索引服务正在扫），
    表现为随机几条失败 —— 串行反而成功率更高，而且总量小（回收站条目
    本来就是几十到几百条，不是几万条）。

    每条之间 `await asyncio.sleep(0)` 让出事件循环：串行期间
    每删一条都给别的请求一次执行机会，否则一个 114 项的批量删除
    会把整个事件循环冻住（连 /api/health 都要等）。
    """
    import asyncio

    from app.services import trash_service

    ids = [str(i).strip() for i in (req.ids or []) if str(i).strip()]
    if not ids:
        return {"ok": True, "deleted": 0, "failed": []}

    deleted = 0
    failed: list[dict[str, str]] = []
    seen: set[str] = set()
    for trash_id in ids:
        # 同一批里重复的 id：第二条直接算失败（幂等的同一语义），
        # 不进 purge —— 否则第一条已经删掉了，第二条必然 False，结果一样，
        # 但省掉一次无意义的重试与日志噪音。
        if trash_id in seen:
            failed.append({"id": trash_id, "reason": "本批次内重复的 id"})
            continue
        seen.add(trash_id)
        try:
            # purge 内部是同步 IO，丢线程池避免冻住事件循环
            ok = await asyncio.to_thread(trash_service.purge, trash_id)
        except Exception as exc:  # noqa: BLE001 - 单条异常不能带崩整批
            failed.append({"id": trash_id, "reason": f"{type(exc).__name__}: {exc}"})
            continue
        if ok:
            deleted += 1
        else:
            # purge 返回 False 只有一个原因：那个目录不在了（已经删过/已过期清理）。
            # 给一句用户能看懂的话，而不是"失败"两个字。
            failed.append({"id": trash_id, "reason": "回收站里没有这一条（可能已删除或已过期清理）"})
        # 让出事件循环：批量删除期间别的请求还能跑
        await asyncio.sleep(0)

    return {"ok": True, "deleted": deleted, "failed": failed}


@router.delete("/{trash_id}")
async def purge_trash(trash_id: str) -> dict[str, Any]:
    """彻底删除，不可恢复。"""
    from app.services import trash_service

    ok = trash_service.purge(trash_id)
    if not ok:
        raise HTTPException(status_code=404, detail="回收站里没有这一条")
    return {"ok": True, "trash_id": trash_id}
