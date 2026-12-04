"""v58 / T2.5：补索引 + 修 date(created_at) 索引失效。

两个必须同时验证的点：
1. 新索引真的存在，且 EXPLAIN QUERY PLAN 从 SCAN 变 SEARCH；
2. **口径一致** —— 改前 date() 和改后字符串范围比较，结果必须完全相同。
   统计数字变了就是回归（用户会看到"今日采集数"突然变化）。
"""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest


def _db() -> sqlite3.Connection:
    c = sqlite3.connect(Path(tempfile.mkdtemp()) / "t.db")
    c.execute(
        "CREATE TABLE items(id INTEGER PRIMARY KEY, created_at TEXT, "
        "inbox_path TEXT, processed_path TEXT, status TEXT)"
    )
    c.execute("CREATE INDEX idx_items_created ON items(created_at)")
    return c


def test_string_range_uses_index_but_date_does_not() -> None:
    """EXPLAIN：date(created_at) 走 SCAN，范围比较走 SEARCH。"""
    conn = _db()
    old = conn.execute(
        "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM items WHERE date(created_at) = '2026-12-04'"
    ).fetchall()
    new = conn.execute(
        "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM items "
        "WHERE created_at >= '2026-12-04' AND created_at < '2026-12-05'"
    ).fetchall()
    old_plan = " ".join(str(r[3]) for r in old)
    new_plan = " ".join(str(r[3]) for r in new)
    assert "SCAN" in old_plan, old_plan
    assert "SEARCH" in new_plan and "idx_items_created" in new_plan, new_plan


def test_date_range_semantics_identical() -> None:
    """两种 created_at 格式（空格 / T 分隔）下，新旧查询口径必须一致。"""
    conn = _db()
    rows = [
        ("2026-12-03 08:00:00",),
        ("2026-12-04T09:00:00",),   # ISO T 分隔
        ("2026-12-04 23:59:59",),
        ("2026-12-05 00:00:01",),
        ("bad-timestamp",),
    ]
    conn.executemany("INSERT INTO items(created_at) VALUES(?)", rows)
    conn.commit()

    for start, end in [
        ("2026-12-03", "2026-12-03"),
        ("2026-12-04", "2026-12-04"),
        ("2026-12-03", "2026-12-05"),
    ]:
        from datetime import datetime, timedelta
        next_day = (datetime.strptime(end, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        old = conn.execute(
            "SELECT COUNT(*) FROM items WHERE date(created_at) BETWEEN ? AND ?",
            (start, end),
        ).fetchone()[0]
        new = conn.execute(
            "SELECT COUNT(*) FROM items WHERE created_at >= ? AND created_at < ?",
            (start, next_day),
        ).fetchone()[0]
        assert old == new, f"{start}~{end}: date()={old}, 范围={new}"


def test_missing_indexes_exist_in_real_db() -> None:
    """真实库必须包含 T2.5 新增的三个索引。"""
    from app.core.db import get_db
    from app.core.migrations import run_migrations

    db = get_db()
    run_migrations(db.conn)
    names = {
        r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type='index'")
    }
    for expected in (
        "idx_sugg_note_path",
        "idx_items_inbox_path",
        "idx_items_processed_path",
    ):
        assert expected in names, f"缺索引 {expected}"
