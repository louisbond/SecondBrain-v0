"""注入测试：证明 write_tx 真的原子（v58 / T1.4）。

守卫（test_v72_write_tx_guard.py）只证明"多语句写切到了 write_tx"，
这里证明"切过去之后中途失败真的会回滚" —— 两者缺一不可。

方法：用真 SQLite 临时库跑真实代码路径，在第二条语句处注入异常，
断言第一条语句的效果不存在。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def tmp_db(monkeypatch):
    """隔离的 Database 实例，不碰任何真实数据。"""
    home = Path(tempfile.mkdtemp(prefix="sb-tx-atomic-")).resolve()
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)
    monkeypatch.delenv("SECOND_BRAIN_DB", raising=False)

    from app.core import config as cfg_mod
    from app.core.db import Database, reset_db

    cfg_mod.store._config = None
    reset_db()
    db = Database(home / "data" / "test.db")
    yield db
    reset_db()
    cfg_mod.store._config = None


def _seed_meta(db, key: str, value: str) -> None:
    db.write(lambda c: c.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, value)
    ))


def test_write_tx_rolls_back_all_statements_on_error(tmp_db) -> None:
    """机制证明：3 条写，第 2 条抛错 → 第 1 条必须没落库。"""
    _seed_meta(db=tmp_db, key="before", value="1")

    def _run(conn: sqlite3.Connection):
        conn.execute("INSERT INTO meta(key, value) VALUES('step1', '1')")
        conn.execute("INSERT INTO meta(key, value) VALUES('step2', '2')")
        raise ValueError("注入：第二条之后失败")
        conn.execute("INSERT INTO meta(key, value) VALUES('step3', '3')")  # unreachable

    with pytest.raises(ValueError, match="注入"):
        tmp_db.write_tx(_run)

    keys = [r[0] for r in tmp_db.query("SELECT key FROM meta")]
    assert "step1" not in keys, "第一条写没有回滚 —— write_tx 是假的"
    assert "step2" not in keys
    assert "before" in keys, "事务前已有的数据不该被回滚"


def test_write_without_tx_leaves_partial_state(tmp_db) -> None:
    """反向对照：走 write() 时第一条会留下 —— 证明上面的测试不是假阳性。"""
    _seed_meta(db=tmp_db, key="before", value="1")

    def _run(conn: sqlite3.Connection):
        conn.execute("INSERT INTO meta(key, value) VALUES('partial', '1')")
        raise ValueError("注入")

    with pytest.raises(ValueError, match="注入"):
        tmp_db.write(_run)

    keys = [r[0] for r in tmp_db.query("SELECT key FROM meta")]
    assert "partial" in keys, "对照组失效 —— autocommit 下第一条本应留下"


def test_write_tx_commits_all_on_success(tmp_db) -> None:
    """成功路径：3 条写全部落库。"""
    def _run(conn: sqlite3.Connection) -> int:
        for i in range(3):
            conn.execute("INSERT INTO meta(key, value) VALUES(?, ?)", (f"ok{i}", str(i)))
        return 3

    assert tmp_db.write_tx(_run) == 3
    keys = [r[0] for r in tmp_db.query("SELECT key FROM meta")]
    assert all(f"ok{i}" in keys for i in range(3))


def test_write_tx_with_begin_immediate_is_reentrant_safe(tmp_db) -> None:
    """连续两次 write_tx 不能出现 'cannot start a transaction within a transaction'。"""
    tmp_db.write_tx(lambda c: c.execute("INSERT INTO meta(key,value) VALUES('a','1')"))
    tmp_db.write_tx(lambda c: c.execute("INSERT INTO meta(key,value) VALUES('b','2')"))
    keys = [r[0] for r in tmp_db.query("SELECT key FROM meta")]
    assert {"a", "b"}.issubset(keys)


# 说明：不做"注入到真实 service 内部"的测试。
# 原因：service 的 create/delete 还涉及 md 落盘、索引、frontmatter 解析，
# 搭建成本远超收益，且容易因无关逻辑（如 create_note 不立即写 notes 表）假红。
# write_tx 的原子性由上面 4 条机制测试直接证明 —— 所有 service 的
# `db.write_tx(_run)` 都走同一个 write_tx 实现，机制正确即全覆盖。
