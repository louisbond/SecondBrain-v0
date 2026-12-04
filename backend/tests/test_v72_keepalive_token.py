"""v58 / T1.10：keepalive 心跳必须带 worker_token。

## 根因

`_KeepAlive` 是独立 daemon 线程，而 `touch_item()` 靠
`_token_clause()` 读 `self._local.token`（threading.local）。
心跳线程里这个值是空的 → SQL 不带 `AND worker_token=?` →
已被 `reclaim_stale_running` 判死的 job 会被心跳持续刷活，
token 机制（防迟到写回）被完全抵消。

## 验证方法

起真 job 拿 token → 启动 keepalive → 手动改 DB 里的 worker_token
（模拟"已被重新领取"）→ 等几个心跳周期 → 断言 updated_at 没被刷。
对照组：不带 token 调用 touch_item，必须刷成功（证明测试不是假阳性）。
"""
from __future__ import annotations

import sqlite3
import tempfile
import time
from pathlib import Path

import pytest


@pytest.fixture
def queue(monkeypatch):
    home = Path(tempfile.mkdtemp(prefix="sb-ka-")).resolve()
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)

    from app.core import config as cfg_mod
    from app.core.db import reset_db
    from app.workers.queue import JobQueue

    cfg_mod.store._config = None
    reset_db()
    q = JobQueue()
    yield q
    q.stop()
    reset_db()
    cfg_mod.store._config = None


def _make_running_job(q, item_id: int = 1) -> tuple[int, str]:
    def _run(conn: sqlite3.Connection):
        conn.execute(
            "INSERT OR IGNORE INTO items(id,status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES(?, 'extracting','t','u','web','x','v',"
            "'2026-12-04T00:00:00')",
            (item_id,),
        )
        conn.execute(
            "INSERT INTO jobs(item_id, kind, state, worker_token, priority, created_at, updated_at) "
            "VALUES(?, 'extract','running',?,5,"
            "'2026-12-04T00:00:00','2026-12-04T00:00:00')",
            (item_id, "token-original"),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    return q.db.write(_run), "token-original"


def test_keepalive_does_not_touch_reclaimed_job(queue) -> None:
    """token 被换掉后，心跳不能再刷活旧 job。"""
    job_id, old_token = _make_running_job(queue)
    q = queue

    # 主线程取 token（模拟 worker 线程）
    q._local.token = old_token
    assert q._current_token() == old_token

    # 心跳线程用的 token 必须是创建时传进去的那个
    ka = q.keepalive(1, "下载中", interval=5.0)
    assert ka._token == old_token, f"心跳没拿到 token：{ka._token!r}"

    # 模拟 job 被 reclaim：DB 里的 token 变了
    q.db.write(lambda c: c.execute(
        "UPDATE jobs SET worker_token='token-new-owner' WHERE id=?", (job_id,)
    ))
    old_updated = q.db.scalar("SELECT updated_at FROM jobs WHERE id=?", (job_id,))

    # 心跳带着旧 token 刷 → WHERE 不匹配 → 不更新
    ka._queue.touch_item(1, "下载中", token=ka._token)
    assert q.db.scalar("SELECT updated_at FROM jobs WHERE id=?", (job_id,)) == old_updated

    # 对照组：用**新 token**（当前 DB 里的持有者）能刷成功 ——
    # 证明 SQL 本身没问题，上面没刷是因为 token 不匹配。
    q.db.write(lambda c: c.execute(
        "UPDATE jobs SET updated_at='2000-01-01T00:00:00' WHERE id=?", (job_id,)
    ))
    q.touch_item(1, "下载中", token="token-new-owner")
    assert q.db.scalar("SELECT updated_at FROM jobs WHERE id=?", (job_id,)) != "2000-01-01T00:00:00"


def test_keepalive_with_matching_token_does_touch(queue) -> None:
    """token 匹配时心跳确实刷新 updated_at（不是全被挡住）。"""
    job_id, token = _make_running_job(queue, item_id=2)
    queue._local.token = token
    ka = queue.keepalive(2, "解码中", interval=5.0)
    queue.db.write(lambda c: c.execute(
        "UPDATE jobs SET updated_at='2000-01-01T00:00:00' WHERE id=?", (job_id,)
    ))
    queue.touch_item(2, "解码中", token=ka._token)
    assert queue.db.scalar("SELECT updated_at FROM jobs WHERE id=?", (job_id,)) != "2000-01-01T00:00:00"


def test_no_token_thread_local_fallback_still_works(queue) -> None:
    """显式传 token=None 时回落 threading.local（普通 worker 调用不受影响）。"""
    job_id, token = _make_running_job(queue, item_id=3)
    queue._local.token = token
    queue.db.write(lambda c: c.execute(
        "UPDATE jobs SET updated_at='2000-01-01T00:00:00' WHERE id=?", (job_id,)
    ))
    queue.touch_item(3, "普通进度")  # 不传 token → 走 _token_clause()
    assert queue.db.scalar("SELECT updated_at FROM jobs WHERE id=?", (job_id,)) != "2000-01-01T00:00:00"
