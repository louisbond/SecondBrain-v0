"""批次 9：回收站（软删除宽限期）。

锁住四件事：
1. 删 → 列表里消失、文件不在原位、但回收站里有；
2. 恢复 → 条目回来、正文回来、搜索能搜到；
3. 彻底删 → 文件与记录都没了；
4. **id 冲突的边界**：删掉一条、又新采一条（占用同一个 id），
   再恢复时不能把新素材覆盖掉。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from app.core import config as config_mod
from app.core.db import get_db, reset_db

_ENV_KEYS = ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB")

_SINGLETONS = (
    ("app.services.ingest_service", "_ingest"),
    ("app.services.notes_service", "_notes"),
    ("app.services.index_service", "_index"),
    ("app.services.embedding_service", "_embedding"),
    ("app.services.trash_service", None),
)


def _reset() -> None:
    import importlib

    reset_db()
    for module_name, attr in _SINGLETONS:
        module = importlib.import_module(module_name)
        if attr:
            setattr(module, attr, None)
    config_mod.store.reload()


@pytest.fixture()
def env():
    """隔离的 home + 全新 db + vault 目录。"""
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    home = Path(tempfile.mkdtemp(prefix="sb-trash-"))
    (home / "vault" / "01_Inbox").mkdir(parents=True, exist_ok=True)
    (home / "vault" / "03_Notes").mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset()
    try:
        yield home, get_db()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset()


def _mk_item(db, home: Path, title: str, body: str = "一段正文") -> tuple[int, Path]:
    """建一条素材 + 它真实的 A 层 md 文件。"""
    md = home / "vault" / "01_Inbox" / f"{title}.md"
    md.write_text(f"# 原始内容：{title}\n\n## 字幕/正文全文\n{body}\n", encoding="utf-8")

    def _run(conn):
        cur = conn.execute(
            "INSERT INTO items(source_url, title, status, raw_text, inbox_path, extractor) "
            "VALUES(?,?,?,?,?,?)",
            (f"file://{title}", title, "extracted", body, md.as_posix(), "file_upload"),
        )
        return int(cur.lastrowid)

    return int(db.write(_run)), md


def _count(db, table: str, where: str = "1=1", params: tuple = ()) -> int:
    row = db.query_one(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", params)
    return int(row["n"]) if row else 0


def test_defaults() -> None:
    from app.core.config import MaintainConfig

    assert MaintainConfig().trash_keep_days == 30


def test_trash_root_is_under_data(env) -> None:
    home, _ = env
    from app.core import trash

    root = trash.trash_root()
    assert root.is_dir()
    assert str(home) in str(root)


def test_delete_moves_file_and_records(env) -> None:
    home, db = env
    from app.core import trash
    from app.services.trash_service import list_entries, restore

    iid, md = _mk_item(db, home, "测试素材")
    assert md.is_file()

    payload = trash.snapshot_items(db, iid)
    meta = trash.create("item", "测试素材", payload, [md])
    tid = str(meta["trash_id"])

    assert not md.is_file(), "文件应该被搬进回收站"
    entries = list_entries()
    assert len(entries) == 1
    assert entries[0]["trash_id"] == tid
    assert entries[0]["files_present"] == 1
    assert entries[0]["days_left"] == 30

    # 真删数据库行（模拟 items 路由做的事）
    def _run(conn):
        conn.execute("DELETE FROM items WHERE id = ?", (iid,))

    db.write(_run)
    assert _count(db, "items") == 0

    res = restore(tid)
    assert res["ok"], res
    assert md.is_file(), "恢复后文件应回到原位"
    assert _count(db, "items") == 1
    row = db.query_one("SELECT title, raw_text, status FROM items")
    assert row["title"] == "测试素材"
    assert row["raw_text"] == "一段正文"
    assert row["status"] == "extracted"


def test_restore_uses_new_id_not_old(env) -> None:
    """删掉一条 + 新采一条（占用同一个 id）+ 恢复 → 新素材不能被覆盖。

    这是本批次最容易出事的边界：SQLite 的 PRIMARY KEY 不带 AUTOINCREMENT
    时会复用已删的最大 id。
    """
    home, db = env
    from app.core import trash
    from app.services.trash_service import restore

    iid, md = _mk_item(db, home, "旧素材")
    meta = trash.create("item", "旧素材", trash.snapshot_items(db, iid), [md])
    tid = str(meta["trash_id"])

    def _del(conn):
        conn.execute("DELETE FROM items WHERE id = ?", (iid,))

    db.write(_del)

    # 新素材（会复用 id）
    def _add(conn):
        cur = conn.execute(
            "INSERT INTO items(source_url, title, status) VALUES(?,?,?)",
            ("file://new", "新素材", "extracted"),
        )
        return int(cur.lastrowid)

    new_id = int(db.write(_add))
    assert new_id == iid, "前提：SQLite 复用了旧 id（不成立的话这个用例没意义）"

    res = restore(tid)
    assert res["ok"], res
    restored_id = int(res["item_id"])
    assert restored_id != new_id, "恢复必须用新 id，不能顶掉新素材"

    # 两条都在，各自内容正确
    rows = {int(r["id"]): dict(r) for r in db.query("SELECT id, title FROM items")}
    assert rows[new_id]["title"] == "新素材", "新素材被覆盖了！"
    assert rows[restored_id]["title"] == "旧素材"
    assert md.is_file()


def test_source_url_collision_is_reported(env) -> None:
    """同一条链接重新采过 → 恢复时不覆盖新内容，而是加后缀并给出警告。"""
    home, db = env
    from app.core import trash
    from app.services.trash_service import restore

    iid, md = _mk_item(db, home, "同链接")
    meta = trash.create("item", "同链接", trash.snapshot_items(db, iid), [md])
    tid = str(meta["trash_id"])

    def _run(conn):
        conn.execute("DELETE FROM items WHERE id = ?", (iid,))
        # 用同一个 source_url 重新采了一条
        conn.execute(
            "INSERT INTO items(source_url, title, status) VALUES(?,?,?)",
            ("file://同链接", "新采的同一条", "extracted"),
        )

    db.write(_run)

    res = restore(tid)
    assert res["ok"], res
    assert res["warnings"], "撞了 UNIQUE 必须给警告，不能静默"
    assert any("占用" in w or "后缀" in w for w in res["warnings"])
    # 新采的那条内容没被动
    row = db.query_one("SELECT title FROM items WHERE source_url = ?", ("file://同链接",))
    assert row is not None and row["title"] == "新采的同一条"


def test_restore_failure_keeps_trash_entry(env) -> None:
    """恢复失败时不能把回收站记录删掉 —— 否则数据真的没了。"""
    home, db = env
    from app.core import trash
    from app.services import trash_service

    iid, md = _mk_item(db, home, "会失败的")
    meta = trash.create("item", "会失败的", trash.snapshot_items(db, iid), [md])
    tid = str(meta["trash_id"])

    # 破坏快照：删掉 items 行，让恢复无据可依
    meta["payload"] = {"items": []}
    (trash.trash_root() / tid / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )
    db.write(lambda conn: conn.execute("DELETE FROM items WHERE id = ?", (iid,)))

    res = trash_service.restore(tid)
    assert res["ok"] is False
    assert res["warnings"]
    # 记录还在（能让用户看到"这条恢复不了"）
    assert (trash.trash_root() / tid).is_dir()


def test_purge_removes_everything(env) -> None:
    home, db = env
    from app.core import trash
    from app.services.trash_service import list_entries, purge

    iid, md = _mk_item(db, home, "要彻底删的")
    meta = trash.create("item", "要彻底删的", trash.snapshot_items(db, iid), [md])
    tid = str(meta["trash_id"])
    db.write(lambda conn: conn.execute("DELETE FROM items WHERE id = ?", (iid,)))

    assert purge(tid) is True
    assert not (trash.trash_root() / tid).exists()
    assert list_entries() == []


def test_purge_expired_only_removes_old(env) -> None:
    """过期清理只清过期的，新的不动。"""
    home, db = env
    from app.core import trash

    iid, md = _mk_item(db, home, "老的")
    meta = trash.create("item", "老的", trash.snapshot_items(db, iid), [md])
    old_tid = str(meta["trash_id"])
    # 手动把它改成过期
    meta["expires_at"] = "2020-01-01T00:00:00"
    (trash.trash_root() / old_tid / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )

    iid2, md2 = _mk_item(db, home, "新的")
    meta2 = trash.create("item", "新的", trash.snapshot_items(db, iid2), [md2])
    new_tid = str(meta2["trash_id"])

    purged = trash.purge_expired()
    assert purged == 1
    assert not (trash.trash_root() / old_tid).exists()
    assert (trash.trash_root() / new_tid).is_dir()


def test_keep_days_zero_means_forever(env, monkeypatch) -> None:
    """`trash_keep_days = 0` → 一条都不清（即使 expires_at 已过）。"""
    home, db = env
    from app.core import trash

    iid, md = _mk_item(db, home, "永久保留")
    meta = trash.create("item", "永久保留", trash.snapshot_items(db, iid), [md])
    tid = str(meta["trash_id"])
    meta["expires_at"] = "2020-01-01T00:00:00"
    (trash.trash_root() / tid / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )

    # 只替换 `_keep_days()` 的结果，其余仍走真实配置 ——
    # 整个 `get_config()` 换成假对象会让 `trash_root()` 也拿不到 data_dir。
    monkeypatch.setattr(trash, "_keep_days", lambda: 0)
    assert trash.purge_expired() == 0
    assert (trash.trash_root() / tid).is_dir()


def test_note_snapshot_restores_links(env) -> None:
    """笔记恢复要连双链一起回来 —— 只回正文会让图谱断掉。"""
    home, db = env
    from app.core import trash
    from app.services.trash_service import restore

    md = home / "vault" / "03_Notes" / "原创.md"
    md.write_text("# 原创\n\n引用了 [[别的]]\n", encoding="utf-8")

    def _add(conn):
        cur = conn.execute(
            "INSERT INTO notes(note_path, level, title) VALUES(?,?,?)",
            (md.as_posix(), "note", "原创"),
        )
        nid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO notes(note_path, level, title) VALUES(?,?,?)",
            ((home / "vault" / "03_Notes" / "别的.md").as_posix(), "note", "别的"),
        )
        other = conn.execute("SELECT id FROM notes WHERE title = '别的'").fetchone()["id"]
        conn.execute(
            "INSERT INTO links(src_note_id, dst_note_id, kind) VALUES(?,?,'citation')",
            (nid, other),
        )
        conn.execute("INSERT INTO notes_fts(note_path, body) VALUES(?,?)", (md.as_posix(), "原创 引用"))
        return nid

    nid = int(db.write(_add))
    payload = trash.snapshot_note(db, md.as_posix())
    assert payload["notes"], "快照必须包含 notes 行"
    assert payload["links"], "快照必须包含双链"

    meta = trash.create("note", "原创", payload, [md])
    tid = str(meta["trash_id"])
    db.write(
        lambda conn: (
            conn.execute("DELETE FROM links", ()),
            conn.execute("DELETE FROM notes_fts", ()),
            conn.execute("DELETE FROM notes WHERE id = ?", (nid,)),
        )
    )

    res = restore(tid)
    assert res["ok"], res
    assert md.is_file()
    assert _count(db, "notes", "title = ?", ("原创",)) == 1
    assert _count(db, "links") == 1, "双链没恢复"


def test_missing_trash_raises(env) -> None:
    from app.core import trash

    with pytest.raises(trash.TrashMissing):
        trash.load("nonexistent-id")
