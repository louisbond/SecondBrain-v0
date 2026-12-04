"""回收站业务层：列表 / 恢复 / 彻底删除（批次 9）。

`core/trash.py` 只管文件与快照的搬运；这里管**恢复后的一致性** ——
把数据库行插回去之后，索引、向量、图谱都得跟着重建，否则会出现
「条目回来了但搜不到」。

## 恢复的关键难点：id 可能已被占用

`items.id` 是自增主键，`notes.id` 同理。删除之后新采集的素材会复用
这些 id（SQLite 的 AUTOINCREMENT 只在 `INTEGER PRIMARY KEY AUTOINCREMENT`
时才严格递增，本项目没用它）——所以恢复时**不能让快照里的旧 id 直接顶上去**，
那会把一条全新的素材覆盖掉。

做法：恢复 items 时先 `INSERT` 不带 id 的行（拿新 id），再把
`ai_suggestions.note_path` 里的 `item:<旧id>` 改写成 `item:<新id>`。
notes 的 id 只被 links / note_tags / note_partitions 引用，
恢复时按**新 id** 重写这三张表的外键。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.core import trash as trash_mod
from app.core.db import get_db


def list_entries() -> list[dict[str, Any]]:
    return trash_mod.list_entries()


def size_of(trash_id: str) -> int:
    """这条回收站记录占多少字节（界面上有用：视频素材一条就几十 MB）。"""
    root = trash_mod.trash_root() / str(trash_id)
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        if path.is_file():
            try:
                total += path.stat().st_size
            except OSError:
                pass
    return total


def restore(trash_id: str) -> dict[str, Any]:
    """从回收站恢复一条记录。返回 {kind, item_id / note_path, restored_files, warnings}。

    流程固定三步，顺序不能换：
      1. **先把文件搬回原位** —— 数据库行插回去之后文件还没到，
         中间窗口期用户点开就是「读取失败」；
      2. 再插数据库行（items / notes + 关联表）；
      3. 最后重建索引 / 向量，让搜索立刻能用。
    """
    meta = trash_mod.load(trash_id)
    kind = str(meta.get("kind") or "")
    payload = meta.get("payload") or {}
    warnings: list[str] = []

    restored_files, missing_files = trash_mod.restore_files(trash_id, meta)
    if missing_files:
        warnings.append(f"{len(missing_files)} 个文件已不在回收站里，只有条目能恢复")

    db = get_db()
    result: dict[str, Any] = {
        "ok": True,
        "kind": kind,
        "restored_files": len(restored_files),
        "warnings": warnings,
    }

    if kind == "item":
        new_id = _restore_item(db, payload, warnings)
        result["item_id"] = new_id
        if not new_id:
            # 恢复失败 → **必须保留回收站记录**，否则数据真的没了。
            # 这是最容易写错的地方：返回 ok=True 并把 meta 删掉，
            # 用户看到"恢复成功"而实际上什么都没回来。
            result["ok"] = False
            _put_back_files(trash_id, meta, restored_files)
            return result
        _reindex_item(new_id, warnings)
    elif kind == "note":
        note_path = _restore_note(db, payload, warnings)
        result["note_path"] = note_path
        if not note_path:
            result["ok"] = False
            _put_back_files(trash_id, meta, restored_files)
            return result
        _reindex_note(note_path, warnings)
    else:
        warnings.append(f"未知的回收站类型：{kind}")
        result["ok"] = False
        return result

    # 恢复成功后**保留**回收站记录还是删掉？
    # 删掉更符合直觉（"已经还原了"），但用户可能想重复恢复（比如又删了一次）。
    # 这里删除：留着会让列表里堆一堆"已恢复"的幽灵条目，而误删两次的场景
    # 罕见（真遇到再删一次就又进回收站了）。
    trash_mod.drop(trash_id)
    return result


def _restore_item(
    db: Any, payload: dict[str, Any], warnings: list[str]
) -> int | None:
    """恢复一条素材。返回新的 item_id（失败 None）。"""
    rows = payload.get("items") or []
    if not rows:
        warnings.append("快照里没有素材行，无法恢复")
        return None
    old = dict(rows[0])
    old_id = int(old.get("id") or 0)

    # 去掉 id 让它重新分配 —— 见模块注释：旧 id 可能已被新素材占用，
    # 硬塞回去会把那条新素材覆盖掉。
    old.pop("id", None)
    # source_url 有 UNIQUE 约束：重新采集过同一条时会撞。
    # 不覆盖（那是用户新采的内容），改成带后缀的伪 URL 放回去，
    # 并在 warnings 里说清楚 —— 静默失败比这个糟得多。
    src = str(old.get("source_url") or "")
    if src:
        exists = db.query_one("SELECT id FROM items WHERE source_url = ?", (src,))
        if exists is not None:
            old["source_url"] = f"{src}#restored-{old_id}"
            warnings.append(
                "原链接已经有新素材占用，这条以「已恢复」后缀放回（两条会同时存在）"
            )

    cols = list(old.keys())
    placeholders = ",".join("?" for _ in cols)

    def _run(conn: Any) -> int:
        cur = conn.execute(
            f"INSERT INTO items({','.join(cols)}) VALUES({placeholders})",
            [old[c] for c in cols],
        )
        new_id = int(cur.lastrowid or 0)
        # ai_suggestions 挂在 `item:<id>` 上，跟着改成新 id
        for row in payload.get("ai_suggestions") or []:
            r = dict(row)
            r.pop("id", None)
            np = str(r.get("note_path") or "")
            if np == f"item:{old_id}":
                r["note_path"] = f"item:{new_id}"
            c2 = list(r.keys())
            conn.execute(
                f"INSERT INTO ai_suggestions({','.join(c2)}) "
                f"VALUES({','.join('?' for _ in c2)})",
                [r[k] for k in c2],
            )
        return new_id

    try:
        new_id = int(db.write_tx(_run))
    except Exception as exc:  # noqa: BLE001 - 恢复失败要报出来，不能假装成功
        warnings.append(f"写回素材失败：{exc}")
        return None
    if new_id:
        # 文件路径字段指向的还是原来的绝对路径；如果恢复时文件被改名
        # （目标已存在 → 加了「-恢复」后缀），这里把它们对齐。
        _align_item_paths(db, new_id, warnings)
    return new_id or None


def _align_item_paths(db: Any, item_id: int, warnings: list[str]) -> None:
    """把 items 里的路径字段对齐到"文件实际在哪"。

    恢复时如果目标位置已有同名文件，`restore_files` 会把它放成
    `<名>-恢复.<扩展>`。数据库里存的还是旧路径，不对齐的话
    界面上点开就是「文件不存在」。
    """
    row = db.query_one(
        "SELECT inbox_path, audio_path FROM items WHERE id = ?", (item_id,)
    )
    if row is None:
        return
    updates: dict[str, str] = {}
    for field in ("inbox_path", "audio_path"):
        cur = str(row[field] or "")
        if cur and not Path(cur).is_file():
            alt = Path(cur)
            cand = alt.with_name(f"{alt.stem}-恢复{alt.suffix}")
            if cand.is_file():
                updates[field] = str(cand)
    if not updates:
        return

    def _run(conn: Any) -> None:
        sets = ",".join(f"{k} = ?" for k in updates)
        conn.execute(
            f"UPDATE items SET {sets} WHERE id = ?",
            [*updates.values(), item_id],
        )

    try:
        db.write(_run)
        warnings.append("文件已被改名（原地已有同名文件），路径已同步更新")
    except Exception:  # noqa: BLE001
        warnings.append("路径同步失败，条目里的文件路径可能指向旧位置")


def _restore_note(
    db: Any, payload: dict[str, Any], warnings: list[str]
) -> str | None:
    """恢复一条笔记（C 层原创或 B 层成品）。返回 note_path。"""
    rows = payload.get("notes") or []
    if not rows:
        warnings.append("快照里没有笔记行，无法恢复")
        return None
    old = dict(rows[0])
    old_id = int(old.get("id") or 0)
    note_path = str(old.get("note_path") or "")
    old.pop("id", None)

    # note_path 有 UNIQUE 约束：同一路径重新建过就会撞。同样不覆盖，
    # 但这里没有"伪路径"可用 —— 文件本身已经被 restore_files 改名了，
    # 以文件实际位置为准（下面从磁盘反查）。
    if note_path and db.query_one(
        "SELECT id FROM notes WHERE note_path = ?", (note_path,)
    ) is not None:
        alt = Path(note_path)
        cand = alt.with_name(f"{alt.stem}-恢复{alt.suffix}")
        if cand.is_file():
            note_path = str(cand)
            old["note_path"] = note_path
            warnings.append("原路径已有同名笔记，这条以「-恢复」后缀放回")
        else:
            warnings.append("原路径已被另一条笔记占用，且找不到改名后的文件")
            return None

    cols = list(old.keys())
    placeholders = ",".join("?" for _ in cols)

    def _run(conn: Any) -> str:
        cur = conn.execute(
            f"INSERT INTO notes({','.join(cols)}) VALUES({placeholders})",
            [old[c] for c in cols],
        )
        new_id = int(cur.lastrowid or 0)
        # 外键全换成新 id（旧 id 可能已被别的笔记占用）
        for row in payload.get("links") or []:
            r = dict(row)
            if int(r.get("src_note_id") or 0) == old_id:
                r["src_note_id"] = new_id
            if int(r.get("dst_note_id") or 0) == old_id:
                r["dst_note_id"] = new_id
            conn.execute(
                "INSERT OR IGNORE INTO links(src_note_id,dst_note_id,kind) VALUES(?,?,?)",
                (r.get("src_note_id"), r.get("dst_note_id"), r.get("kind")),
            )
        for table, key in (("note_tags", "tag_id"), ("note_partitions", "partition_id")):
            for row in payload.get(table) or []:
                if int(row.get("note_id") or 0) != old_id:
                    continue
                conn.execute(
                    f"INSERT OR IGNORE INTO {table}(note_id,{key}) VALUES(?,?)",
                    (new_id, row.get(key)),
                )
        # FTS 行也照原样写回（note_path 是 UNINDEXED 列，值不变）
        for row in payload.get("notes_fts") or []:
            r = dict(row)
            r["note_path"] = note_path
            c2 = list(r.keys())
            conn.execute(
                f"INSERT INTO notes_fts({','.join(c2)}) "
                f"VALUES({','.join('?' for _ in c2)})",
                [r[k] for k in c2],
            )
        return note_path

    try:
        return str(db.write_tx(_run))
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"写回笔记失败：{exc}")
        return None


def _reindex_item(item_id: int, warnings: list[str]) -> None:
    """恢复后重建索引 + 向量（失败不阻断，只记 warning）。"""
    try:
        from app.services.index_service import get_index_service

        row = get_db().query_one("SELECT inbox_path, processed_path FROM items WHERE id = ?", (item_id,))
        if row is None:
            return
        for field in ("inbox_path", "processed_path"):
            raw = str(row[field] or "")
            if not raw:
                continue
            path = Path(raw)
            if not path.is_file():
                continue
            try:
                get_index_service().reindex_one(path)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"重建索引失败（{path.name}）：{exc}")
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"重建索引失败：{exc}")


def _reindex_note(note_path: str, warnings: list[str]) -> None:
    try:
        from app.services.index_service import get_index_service

        path = Path(note_path)
        if not path.is_file():
            warnings.append("笔记文件不在，索引未重建（正文可能要手动补）")
            return
        get_index_service().reindex_one(path)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"重建索引失败：{exc}")


def _put_back_files(
    trash_id: str, meta: dict[str, Any], restored_files: list[str]
) -> None:
    """恢复失败时把已经搬出去的文件送回回收站。

    为什么需要：`restore()` 第一步就把文件搬回原位了（顺序是先文件后行，
    见上面的理由）。如果后面写数据库失败，文件已经出了回收站、行却没回来
    → 这条记录变成"有文件没条目"，再点恢复会说"快照里没有素材行"，
    而文件留在 vault 里成了孤儿。把它搬回去，记录就还是完整的。
    """
    from app.core import trash as trash_mod

    root = trash_mod.trash_root() / str(trash_id)
    if not root.is_dir():
        return
    rels = {rec.get("rel") or "" for rec in (meta.get("files") or [])}
    for path_str in restored_files:
        path = Path(path_str)
        if not path.is_file():
            continue
        rel = trash_mod._norm_rel(str(path))  # noqa: SLF001 - 同模块协作
        if rel and rel in rels:
            target = root / "files" / rel
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                path.replace(target)
            except OSError:
                pass


def purge(trash_id: str) -> bool:
    """彻底删除（不可恢复）。"""
    return trash_mod.drop(trash_id)


def purge_expired() -> int:
    return trash_mod.purge_expired()
