"""程序退出时，正在跑的任务必须退回队列（v71h，用户 2026-11-29）。

## 用户实测到的现象

01:08:36 关窗口时，`job=26` 正在「写入笔记」：
  · md 正文已经写成功（3154 字）
  · 但 `items.status` 停在 `extracting`
  · `jobs.state` 停在 `running`、`updated_at` 不再更新

重启后这条既不在「待审阅」也不在「失败」—— 界面显示「语音转写 99%」
永远不动。要等 `reclaim_stale_running()` 的 **30 分钟**阈值才会回收，
用户会以为程序坏了。

## 为什么需要专门一条测试

`stop()` 里原本只有 `shutdown(wait=False, cancel_futures=True)` —— 那是
**直接放弃**在跑的线程，不写任何收尾。这个行为不会报错、不会留日志，
只有"重启后有条任务永远卡着"这一种表现，极其难在代码 review 里发现。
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
    """隔离库 + 重置单例（本文件自包含，不依赖 conftest 的 fixture）。"""
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71h-"))
    for sub in ("data", "vault", "data/cache/review"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        for mod_name, attr in (
            ("app.core.db", "_db"),
            ("app.workers.queue", "_queue"),
        ):
            try:
                mod = importlib.import_module(mod_name)
                if hasattr(mod, attr):
                    setattr(mod, attr, None)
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


def _seed_running_job(db) -> tuple[int, int]:  # noqa: ANN001
    """造一条 items + running job，返回 (item_id, job_id)。"""
    def _run(conn: sqlite3.Connection) -> tuple[int, int]:
        cur = conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('extracting','退出测试','u1','web','',"
            "'x','2026-11-29T01:08:00')"
        )
        iid = int(cur.lastrowid or 0)
        cur2 = conn.execute(
            "INSERT INTO jobs(item_id,kind,state,progress,priority,attempts,"
            "created_at,updated_at,message,worker_token) "
            "VALUES(?,?,'running',0.74,5,1,'2026-11-29T01:08:00',"
            "'2026-11-29T01:08:00','写入笔记…','tok-1')",
            (iid, "asr"),
        )
        return iid, int(cur2.lastrowid or 0)

    return db.write(_run)


def test_exit_requeues_running_job(fresh_db) -> None:  # noqa: ANN001
    """**核心断言**：`stop()` 之后，running 必须变 pending。

    事故发生时这条会是红的（job 停在 running，`updated_at` 不再变）。
    """
    db = fresh_db
    _iid, jid = _seed_running_job(db)

    from app.workers.queue import JobQueue

    q = JobQueue()
    q.stop()

    row = db.query_one("SELECT state, attempts, message FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert row["state"] == "pending", (
        f"退出后 job 仍是 {row['state']} —— 重启后要等 30 分钟回收才会自愈"
    )
    # attempts 要减一：这是进程的错，不是任务的错（同 _recover_stale 的理由）
    assert int(row["attempts"]) == 0, f"attempts 没减回去：{row['attempts']}"
    assert "退回队列" in str(row["message"] or "")


def test_exit_clears_worker_token(fresh_db) -> None:  # noqa: ANN001
    """退回时要清 worker_token —— 上一轮的 token 已无效，留着让排查更迷惑。"""
    db = fresh_db
    _iid, jid = _seed_running_job(db)

    from app.workers.queue import JobQueue

    q = JobQueue()
    q.stop()

    row = db.query_one("SELECT worker_token FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert not row["worker_token"], "worker_token 没清空"


def test_exit_does_not_touch_pending_or_done(fresh_db) -> None:  # noqa: ANN001
    """只动 running，别把本来就在排队的任务 attempts 再减一次。"""
    db = fresh_db

    def _run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('queued','排队中','u2','web','',"
            "'x','2026-11-29T01:00:00')"
        )
        conn.execute(
            "INSERT INTO jobs(item_id,kind,state,priority,attempts,created_at,"
            "updated_at) VALUES(1,'asr','pending',5,2,'2026-11-29T01:00:00',"
            "'2026-11-29T01:00:00')"
        )

    db.write(_run)

    from app.workers.queue import JobQueue

    q = JobQueue()
    q.stop()

    row = db.query_one("SELECT state, attempts FROM jobs WHERE kind='asr'")
    assert row is not None
    assert row["state"] == "pending"
    assert int(row["attempts"]) == 2, "pending 任务的 attempts 被误减了"


def test_stop_is_idempotent(fresh_db) -> None:  # noqa: ANN001
    """重复 stop 不能报错、不能把 attempts 减成负数。"""
    db = fresh_db
    _iid, jid = _seed_running_job(db)

    from app.workers.queue import JobQueue

    q = JobQueue()
    q.stop()
    q.stop()  # 第二次：此时已经没有 running，应无事发生

    row = db.query_one("SELECT attempts FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert int(row["attempts"]) == 0, f"重复 stop 把 attempts 减成 {row['attempts']}"
