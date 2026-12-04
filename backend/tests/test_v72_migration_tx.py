"""v58 / T1.6：迁移必须 per-migration 事务 + 失败即停 + 迁移前快照。

核心证明：在 `DROP TABLE` **之后**注入异常，ROLLBACK 后旧表和数据必须都在。
这正是原来 autocommit 下会丢表的场景（SQLite DDL 在事务内可回滚，已实测）。
"""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def mig(monkeypatch):
    """隔离的迁移模块：MIGRATIONS 换成测试用的三个版本。"""
    import app.core.migrations as m

    saved = list(m.MIGRATIONS)
    monkeypatch.setattr(m, "MIGRATIONS", [])
    yield m
    monkeypatch.setattr(m, "MIGRATIONS", saved)


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(Path(tempfile.mkdtemp()) / "m.db", isolation_level=None)
    c.execute("CREATE TABLE schema_migrations(version TEXT PRIMARY KEY, applied_at TIMESTAMP)")
    return c


def test_per_migration_rollback_keeps_drop_table_data(mig) -> None:
    """在 DROP TABLE 之后抛错 → 旧表与数据必须完整回滚。"""
    conn = _conn()
    conn.execute("CREATE TABLE partitions(id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO partitions VALUES(1, '旧分区')")

    @mig.register("t1")
    def good(conn):
        conn.execute("CREATE TABLE marker1(x INTEGER)")

    @mig.register("t2")
    def destructive(conn):
        conn.execute("CREATE TABLE partitions_new(id INTEGER PRIMARY KEY, name TEXT, path TEXT)")
        conn.execute("INSERT INTO partitions_new SELECT id, name, '' FROM partitions")
        conn.execute("DROP TABLE partitions")
        raise RuntimeError("注入：RENAME 之前失败")

    @mig.register("t3")
    def never_run(conn):
        conn.execute("CREATE TABLE marker3(x INTEGER)")

    with pytest.raises(RuntimeError, match="注入"):
        mig.run_migrations(conn)

    # ① t1 已成功提交
    assert conn.execute("SELECT COUNT(*) FROM marker1").fetchone()[0] == 0
    assert "t1" in {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    # ② t2 完全回滚 —— 旧表在、数据没丢、新表没残留
    assert conn.execute("SELECT name FROM partitions").fetchall() == [("旧分区",)]
    assert not conn.execute(
        "SELECT name FROM sqlite_master WHERE name='partitions_new'"
    ).fetchall()
    assert "t2" not in {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    # ③ t3 没执行（失败即停）
    assert not conn.execute(
        "SELECT name FROM sqlite_master WHERE name='marker3'"
    ).fetchall()


def test_migration_sequence_stops_at_first_failure(mig) -> None:
    """第 2 个失败 → 第 3 个绝不执行。"""
    conn = _conn()
    order: list[str] = []

    @mig.register("a")
    def a(conn):
        order.append("a")

    @mig.register("b")
    def b(conn):
        order.append("b")
        raise ValueError("注入：第二个失败")

    @mig.register("c")
    def c(conn):
        order.append("c")

    with pytest.raises(ValueError, match="注入"):
        mig.run_migrations(conn)
    assert order == ["a", "b"], f"失败后不该继续：{order}"


def test_migration_is_idempotent_on_second_run(mig) -> None:
    """第二次跑只执行未应用的版本。"""
    conn = _conn()
    calls: list[str] = []

    @mig.register("x")
    def x(conn):
        calls.append("x")
        conn.execute("CREATE TABLE IF NOT EXISTS tx(x INTEGER)")

    mig.run_migrations(conn)
    mig.run_migrations(conn)
    assert calls == ["x"], f"已应用的迁移不该重跑：{calls}"


def test_snapshot_created_only_when_pending(mig, monkeypatch) -> None:
    """有待应用迁移时才拍快照；无 pending 时零开销。"""
    conn = _conn()
    calls = []
    monkeypatch.setattr(mig, "_snapshot_before_migration", lambda c: calls.append(1))

    mig.run_migrations(conn)  # 无迁移 → 不拍
    assert calls == []

    @mig.register("y")
    def y(conn):
        pass

    mig.run_migrations(conn)  # 有迁移 → 拍一次
    assert calls == [1]
