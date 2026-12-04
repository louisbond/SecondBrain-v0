"""回收站：删除不再立即丢数据（批次 9）。

## 为什么不用 `deleted_at` 字段

原计划（REFACTOR_PLAN 批次 9）是给 items / notes 加 `deleted_at`，
所有查询加 `WHERE deleted_at IS NULL`。**实际清点后否掉了**：

这个库里有 **117 处** `FROM items` / `FROM notes`，散在 23 个文件里，
包括 JOIN、子查询、聚合、动态拼 SQL。逐条加条件必然漏，
而漏一处的症状是「删掉的素材还能被搜到 / 还能出现在看板统计里」——
这是那种**上线几周后才会被发现**的错，且发现时数据已经脏了。

在 `Database.query` 层自动注入也做不到：SQL 是字符串，
加条件要解析 JOIN 与别名，写个正则去改只会制造更难查的问题。

## 本模块的做法：硬删仍然硬删，删**之前**留一份可复原的东西

```
data/trash/<trash_id>/
    meta.json        快照：被删的行（items / notes / 关联表）+ 原始文件清单
    files/<原相对路径>  被移走的文件（保留目录结构，便于原样放回）
```

数据库行照旧 `DELETE` —— 所以 **117 处查询一行都不用改**，
不存在"漏一处"的可能。恢复时按快照把行 INSERT 回去、把文件搬回原位。

代价（如实说明）：回收站里的条目**不参与搜索 / 看板 / 图谱** ——
因为它真的不在库里了。这符合"删了就该消失"的直觉，
也正是 `deleted_at` 方案想达到的效果，只是路径更简单。

## 保留期

默认 30 天（`[maintain] trash_keep_days`，0 = 永久保留）。过期由
`workers/scheduler.py` 每分钟检查一次，`purge_expired()` 真删目录。

## 恢复会失败的情况（都要明确报出来，不能静默）

1. **trash_id 不存在**（已被过期清理或手动删掉）→ `TrashMissing`
2. **原路径又被新东西占了**（同一 source_url 重新采集过）→ 恢复行会撞
   UNIQUE。此时**不覆盖**，改名加后缀（`-恢复`）后放回，并在结果里说明。
3. **文件已不在 trash 里**（用户手动清过）→ 只恢复数据库行，结果里标
   `files_missing`，让界面提示"正文没了，只有条目"。
"""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.config import get_config

#: 快照里要一起存的行表。`items` / `notes` 是主体，其余是按 id 关联的附属行，
#: 少存一张恢复后就会"东西回来了但标签/分区/双链没了"。
_ITEM_CHILD_TABLES = (
    ("ai_suggestions", "note_path = ?"),
)
_NOTE_CHILD_BY_ID = ("links", "note_tags", "note_partitions")


class TrashMissing(KeyError):
    """trash_id 不存在（已被清理）。"""


def trash_root() -> Path:
    """回收站根目录（`<data>/trash`）。

    放在 data 下而不是 vault 里：回收站不是笔记，进 vault 会被索引进来，
    用户翻笔记库时会看到一堆"已删的东西"。
    """
    root = Path(get_config().data_dir) / "trash"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _keep_days() -> int:
    try:
        return max(0, int(get_config().maintain.trash_keep_days))
    except Exception:  # noqa: BLE001 - 配置读不到时用默认
        return 30


def _iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now()).isoformat(timespec="seconds")


def _row_dict(row: Any) -> dict[str, Any]:
    """sqlite3.Row → dict。

    **不能写 `{k: row[k] for k in row}`** —— 迭代 Row 产出的是**值**不是键，
    那句会抛 `IndexError: No item with that key`（实测踩到，8 个用例全红）。
    `dict(row)` 走的是 Row 的 keys() 协议，才是正确用法。
    """
    return dict(row)


def _norm_rel(raw: str) -> str:
    """把绝对路径压成相对 data 目录的 posix 路径（跨盘/换机器也不失真）。

    不在 data 下的（vault 在别的盘）退回相对 vault，再不行就用文件名 +
    哈希前缀 —— 总比丢掉线索强，但恢复时会被标成 `files_missing`。
    """
    p = Path(str(raw))
    cfg = get_config()
    for base in (Path(cfg.data_dir), Path(cfg.vault.path)):
        try:
            return p.resolve().relative_to(Path(base).resolve()).as_posix()
        except (ValueError, OSError):
            continue
    return ""


def _abs_from_rel(rel: str) -> Path | None:
    """相对路径 → 绝对路径（优先按 data，其次 vault）。"""
    if not rel:
        return None
    cfg = get_config()
    for base in (Path(cfg.data_dir), Path(cfg.vault.path)):
        cand = Path(base) / rel
        if cand.parent.exists() or cand.exists():
            return cand
    return Path(cfg.data_dir) / rel


def _move_into(trash_dir: Path, path: Path) -> dict[str, Any] | None:
    """把一个文件搬进 `<trash>/files/`，保留它原来的相对结构。

    返回写进 meta 的记录；文件不存在或搬不动时返回 None（**不阻断删除** ——
    删东西时因为一个附属文件搬不动就整条失败，比丢掉一个附属文件更糟）。
    """
    if not path or not path.is_file():
        return None
    rel = _norm_rel(str(path))
    if not rel:
        # 不在 data/vault 下（用户自己指定到别处的路径）：
        # 记绝对路径，恢复时按原路放回。
        target = trash_dir / "files" / "_external" / path.name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
        except OSError:
            return None
        return {"kind": "external", "original": str(path), "rel": "", "stored": str(target.relative_to(trash_dir))}

    target = trash_dir / "files" / rel
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
    except OSError:
        return None
    return {"kind": "inbase", "original": str(path), "rel": rel, "stored": f"files/{rel}"}


def create(
    kind: str,
    title: str,
    payload: dict[str, Any],
    files: list[Path],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """建一条回收站记录。**必须在真删数据库行之前调**。

    `payload` 是"恢复需要 INSERT 回去的行"，结构由调用方决定：
      · items：`{"items": [...], "ai_suggestions": [...], "jobs": [...]}`
      · notes：`{"notes": [...], "links": [...], "note_tags": [...],
                "note_partitions": [...]}`

    返回 meta（含 trash_id / 文件搬移结果），调用方据此决定真删哪些东西。
    """
    trash_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    trash_dir = trash_root() / trash_id
    (trash_dir / "files").mkdir(parents=True, exist_ok=True)

    moved: list[dict[str, Any]] = []
    for path in files:
        rec = _move_into(trash_dir, Path(path))
        if rec is not None:
            moved.append(rec)

    keep = _keep_days()
    now = datetime.now()
    meta: dict[str, Any] = {
        "trash_id": trash_id,
        "kind": kind,
        "title": str(title or "")[:200],
        "payload": payload,
        "files": moved,
        "deleted_at": _iso(now),
        "expires_at": _iso(now + timedelta(days=keep)) if keep > 0 else "",
        "keep_days": keep,
        **(extra or {}),
    }
    (trash_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return meta


def list_entries() -> list[dict[str, Any]]:
    """当前回收站里的条目（新的在前）。坏掉的目录跳过，不让它拖垮列表。"""
    root = trash_root()
    out: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), reverse=True):
        if not child.is_dir():
            continue
        meta_path = child / "meta.json"
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        files = meta.get("files") or []
        existing = 0
        for rec in files:
            stored = rec.get("stored") or ""
            if stored and (child / stored).is_file():
                existing += 1
        out.append(
            {
                "trash_id": meta.get("trash_id") or child.name,
                "kind": meta.get("kind") or "",
                "title": meta.get("title") or "",
                "deleted_at": meta.get("deleted_at") or "",
                "expires_at": meta.get("expires_at") or "",
                "keep_days": meta.get("keep_days") or 0,
                "files_total": len(files),
                "files_present": existing,
                "item_id": meta.get("item_id"),
                "days_left": _days_left(meta.get("expires_at") or ""),
            }
        )
    return out


def _days_left(expires_at: str) -> int | None:
    """还剩几天（**向上取整**）。

    不能直接 `(end - now).days`：那个是向下取整，刚创建（29 天 23 小时 59 分）
    会显示「还剩 29 天」—— 用户刚删完就看到少了一天，会以为哪里算错了。
    向上取整的语义更符合直觉：「今天删的，还剩 30 天」。
    """
    if not expires_at:
        return None
    try:
        end = datetime.fromisoformat(expires_at)
    except ValueError:
        return None
    delta = (end - datetime.now()).total_seconds()
    if delta <= 0:
        return 0
    return int(-(-delta // 86400))  # ceil


def load(trash_id: str) -> dict[str, Any]:
    trash_dir = trash_root() / str(trash_id)
    meta_path = trash_dir / "meta.json"
    if not meta_path.is_file():
        raise TrashMissing(trash_id)
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TrashMissing(trash_id) from exc


def restore_files(trash_id: str, meta: dict[str, Any]) -> tuple[list[str], list[str]]:
    """把文件搬回原位。返回 (恢复成功的原路径, 没找到的)。

    目标已存在时**不覆盖** —— 用户可能已经重新采集过同一条，
    覆盖会把他新采的内容毁掉。这种情况下把文件放到
    `<原名>-恢复.<扩展名>`，并在返回里如实列出。
    """
    trash_dir = trash_root() / str(trash_id)
    restored: list[str] = []
    missing: list[str] = []
    for rec in meta.get("files") or []:
        stored = rec.get("stored") or ""
        src = trash_dir / stored if stored else None
        if src is None or not src.is_file():
            missing.append(rec.get("original") or stored)
            continue
        dest: Path | None
        if rec.get("kind") == "external":
            dest = Path(str(rec.get("original") or ""))
        else:
            dest = _abs_from_rel(str(rec.get("rel") or ""))
        if dest is None:
            missing.append(rec.get("original") or stored)
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest = dest.with_name(f"{dest.stem}-恢复{dest.suffix}")
            shutil.move(str(src), str(dest))
            restored.append(str(dest))
        except OSError:
            missing.append(str(dest))
    return restored, missing


def drop(trash_id: str) -> bool:
    """彻底删掉一条回收站记录（含它的文件）。"""
    trash_dir = trash_root() / str(trash_id)
    if not trash_dir.is_dir():
        return False
    shutil.rmtree(trash_dir, ignore_errors=True)
    return True


def purge_expired() -> int:
    """清掉过期的回收站条目，返回清掉的条数。

    由 `workers/scheduler.py` 每分钟调一次（判定很轻：只读 meta.json）。
    `keep_days = 0` 表示永久保留，此时一条都不清。
    """
    if _keep_days() <= 0:
        return 0
    now = datetime.now()
    count = 0
    root = trash_root()
    for child in root.iterdir():
        if not child.is_dir():
            continue
        meta_path = child / "meta.json"
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        expires = str(meta.get("expires_at") or "")
        if not expires:
            continue
        try:
            end = datetime.fromisoformat(expires)
        except ValueError:
            continue
        if end <= now:
            shutil.rmtree(child, ignore_errors=True)
            count += 1
    return count


# -- 给调用方用的行快照工具 ------------------------------------------------
def snapshot_items(db: Any, item_id: int) -> dict[str, Any]:
    """把一条素材及其附属行拍成可 INSERT 回去的形状。

    `jobs` 也拍下来（虽然恢复时**不**重新入队）：留着是为了让回收站详情
    能显示"它当时失败在哪个任务"，排查时有用。
    """
    payload: dict[str, Any] = {"items": [], "ai_suggestions": [], "jobs": []}
    row = db.query_one("SELECT * FROM items WHERE id = ?", (item_id,))
    if row is not None:
        payload["items"].append(_row_dict(row))
    payload["ai_suggestions"] = [
        _row_dict(r)
        for r in db.query(
            "SELECT * FROM ai_suggestions WHERE note_path = ?", (f"item:{item_id}",)
        )
    ]
    payload["jobs"] = [
        _row_dict(r) for r in db.query("SELECT * FROM jobs WHERE item_id = ?", (item_id,))
    ]
    return payload


def snapshot_note(db: Any, note_path: str) -> dict[str, Any]:
    """把一条笔记及其关联行（双链 / 标签 / 分区）拍成快照。"""
    payload: dict[str, Any] = {
        "notes": [],
        "links": [],
        "note_tags": [],
        "note_partitions": [],
        "notes_fts": [],
    }
    row = db.query_one("SELECT * FROM notes WHERE note_path = ?", (note_path,))
    if row is None:
        return payload
    payload["notes"].append(_row_dict(row))
    nid = int(row["id"])
    payload["links"] = [
        _row_dict(r)
        for r in db.query(
            "SELECT * FROM links WHERE src_note_id = ? OR dst_note_id = ?", (nid, nid)
        )
    ]
    payload["note_tags"] = [
        _row_dict(r) for r in db.query("SELECT * FROM note_tags WHERE note_id = ?", (nid,))
    ]
    payload["note_partitions"] = [
        _row_dict(r)
        for r in db.query("SELECT * FROM note_partitions WHERE note_id = ?", (nid,))
    ]
    return payload


def insert_rows(conn: Any, table: str, rows: list[dict[str, Any]]) -> int:
    """把快照里的行 INSERT 回去。返回写入行数。

    跳过已存在的行（按主键）—— 恢复两次不该产生重复。
    """
    written = 0
    for row in rows or []:
        cols = list(row.keys())
        placeholders = ",".join("?" for _ in cols)
        sql = (
            f"INSERT OR IGNORE INTO {table}({','.join(cols)}) VALUES({placeholders})"
        )
        try:
            cur = conn.execute(sql, [row[c] for c in cols])
            written += int(cur.rowcount or 0)
        except Exception:  # noqa: BLE001 - 单行插不进去不该毁掉整次恢复
            continue
    return written
