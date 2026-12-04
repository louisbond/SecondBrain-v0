"""`note_partitions` / `note_tags` 必须真有唯一约束（v71k）。

## 用户 2026-11-29 实测到的现象

分区落地迁移后，真实库里：

    note_partitions 总行数: 10
    去重后:                1        ← 同一篇挂了同一个分区 10 次

## 根因（这条值得单独记住）

所有写入点**早就都是 `INSERT OR IGNORE`** 了，代码看着完全安全。
但两张表**从来没有唯一约束** ——

    PRAGMA table_info(note_partitions) → (note_id, partition_id) 无 PK 无 UNIQUE

**在没有唯一约束的表上，`INSERT OR IGNORE` 等价于普通 `INSERT`。**
没有约束可违反，自然没什么可忽略。那个"幂等"写法一直是假保护。

这个 bug 的可怕之处：代码 review 看不出来（`OR IGNORE` 摆在那儿），
只有查真实数据的行数才暴露。所以测试必须直接断言**索引存在**，
而不是断言"代码里写了 OR IGNORE"。
"""

from __future__ import annotations

import importlib
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


@pytest.fixture()
def fresh_db():  # noqa: ANN201
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71ku-"))
    for sub in ("data", "vault", "data/cache/review"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        try:
            mod = importlib.import_module("app.core.db")
            if hasattr(mod, "_db"):
                mod._db = None
        except Exception:  # noqa: BLE001
            pass
        config_mod.store.reload()
        from app.core.db import get_db

        yield get_db()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _indexes(db, table: str) -> set[str]:  # noqa: ANN001
    rows = db.query(f"PRAGMA index_list({table})")
    return {str(r["name"]) for r in rows}


def test_note_partitions_has_unique_index(fresh_db) -> None:  # noqa: ANN001
    """迁移后必须有唯一索引 —— 这是 `INSERT OR IGNORE` 真正生效的前提。"""
    assert "idx_note_partitions_uniq" in _indexes(fresh_db, "note_partitions"), (
        "note_partitions 没有唯一索引 —— INSERT OR IGNORE 是假保护，每插一次多一行"
    )


def test_note_tags_has_unique_index(fresh_db) -> None:  # noqa: ANN001
    """`note_tags` 同一处代码模式，同样要有约束（它碰巧还没脏，不代表安全）。"""
    assert "idx_note_tags_uniq" in _indexes(fresh_db, "note_tags"), (
        "note_tags 没有唯一索引 —— 下次反复写就会和 note_partitions 一样脏"
    )


def test_insert_or_ignore_is_actually_idempotent(fresh_db) -> None:  # noqa: ANN001
    """同一 (note_id, partition_id) 插 5 次，只能有 1 行。"""
    db = fresh_db

    def _run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO notes(note_path,title,level,created_at) "
            "VALUES('/tmp/a.md','A','note','2026-11-29T00:00:00')"
        )
        conn.execute(
            "INSERT INTO partitions(path,name) VALUES('速度','速度')"
        )
        for _ in range(5):
            conn.execute(
                "INSERT OR IGNORE INTO note_partitions(note_id, partition_id) VALUES(1, 1)"
            )

    db.write(_run)
    n = db.scalar("SELECT COUNT(*) FROM note_partitions")
    assert int(n or 0) == 1, f"插 5 次得到 {n} 行 —— OR IGNORE 没起作用"


def test_migration_dedupes_existing_duplicates() -> None:
    """**核心**：已有 10 条重复的库，跑迁移必须变成 1 条。

    这条直接复现用户当前真实库的状态。造一个"历史脏库"再跑迁移，
    证明迁移能治好它 —— 而不只是"以后不再脏"。
    """
    # 手工建一个和线上同构的库（无唯一索引），塞 10 条重复
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE notes(id INTEGER PRIMARY KEY, note_path TEXT);
        CREATE TABLE partitions(id INTEGER PRIMARY KEY, path TEXT);
        CREATE TABLE note_partitions(note_id INTEGER, partition_id INTEGER);
        CREATE TABLE note_tags(note_id INTEGER, tag_id INTEGER);
        INSERT INTO notes(id,note_path) VALUES(14,'/tmp/x.md');
        INSERT INTO partitions(id,path) VALUES(1,'速度');
        """
    )
    for _ in range(10):
        conn.execute("INSERT INTO note_partitions VALUES(14,1)")
    for _ in range(7):
        conn.execute("INSERT INTO note_tags VALUES(14,3)")
    assert conn.execute("SELECT COUNT(*) FROM note_partitions").fetchone()[0] == 10
    assert conn.execute("SELECT COUNT(*) FROM note_tags").fetchone()[0] == 7

    from app.core.migrations import MIGRATIONS

    fn = next(f for v, f in MIGRATIONS if v == "2026-11-29-note-relations-unique")
    fn(conn)

    assert conn.execute("SELECT COUNT(*) FROM note_partitions").fetchone()[0] == 1, (
        "10 条重复没有清成 1 条"
    )
    assert conn.execute("SELECT COUNT(*) FROM note_tags").fetchone()[0] == 1, (
        "note_tags 的 7 条重复没有清成 1 条"
    )

    # 索引必须真的建上了，否则下次又脏
    # PRAGMA index_list 的列是 (seq, name, unique, origin, partial)——
    # 第 0 列是序号，不是名字。这里取第 1 列。
    names = {r[1] for r in conn.execute("PRAGMA index_list(note_partitions)")}
    assert "idx_note_partitions_uniq" in names

    # 清完之后 OR IGNORE 必须真的幂等
    conn.execute("INSERT OR IGNORE INTO note_partitions VALUES(14,1)")
    conn.execute("INSERT OR IGNORE INTO note_partitions VALUES(14,1)")
    assert conn.execute("SELECT COUNT(*) FROM note_partitions").fetchone()[0] == 1


def test_migration_is_rerunnable() -> None:
    """迁移重复执行不能报错（`CREATE UNIQUE INDEX IF NOT EXISTS` + 幂等 DELETE）。"""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE note_partitions(note_id INTEGER, partition_id INTEGER);
        CREATE TABLE note_tags(note_id INTEGER, tag_id INTEGER);
        INSERT INTO note_partitions VALUES(1,1);
        INSERT INTO note_partitions VALUES(1,1);
        """
    )
    from app.core.migrations import MIGRATIONS

    fn = next(f for v, f in MIGRATIONS if v == "2026-11-29-note-relations-unique")
    fn(conn)
    fn(conn)  # 第二次：不能抛「index already exists」

    assert conn.execute("SELECT COUNT(*) FROM note_partitions").fetchone()[0] == 1


def test_migration_handles_already_clean_table() -> None:
    """本来就没重复的库（如 note_tags 空表）也要能正常跑完。"""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE note_partitions(note_id INTEGER, partition_id INTEGER);
        CREATE TABLE note_tags(note_id INTEGER, tag_id INTEGER);
        """
    )
    from app.core.migrations import MIGRATIONS

    fn = next(f for v, f in MIGRATIONS if v == "2026-11-29-note-relations-unique")
    fn(conn)  # 空表，不能报错
    names = {r[1] for r in conn.execute("PRAGMA index_list(note_tags)")}
    assert "idx_note_tags_uniq" in names, "空表时也要建索引"
