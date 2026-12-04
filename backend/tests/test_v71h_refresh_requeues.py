"""「刷新」必须真的能救卡住的任务（v71h）。

## 用户的质问

「为什么需要有重启才能解决的问题，那刷新岂不是很鸡肋」

**他说得对。** 之前界面「刷新」只是 `pollAll()` —— 重新拉一次接口数据。
任务卡在 `jobs.state='running'` 时数据库没变，刷新一百次还是"转写中 99%"，
用户只能关程序重开。

现在 `/api/workbench/refresh` 会把停滞 >10 分钟的任务退回队列。
"""

from __future__ import annotations

import importlib
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


@pytest.fixture()
def fresh_db():  # noqa: ANN201
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71hr-"))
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


def _seed(db, minutes_ago: int) -> int:  # noqa: ANN001
    """造一条 running job，updated_at 是 N 分钟前。"""
    ts = (datetime.now() - timedelta(minutes=minutes_ago)).replace(
        microsecond=0
    ).isoformat()

    def _run(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('extracting','停滞任务','u','web','',"
            "'x',?)",
            (ts,),
        )
        iid = int(cur.lastrowid or 0)
        cur2 = conn.execute(
            "INSERT INTO jobs(item_id,kind,state,progress,priority,attempts,"
            "created_at,updated_at) VALUES(?,?,'running',0.74,5,1,?,?)",
            (iid, "asr", ts, ts),
        )
        return int(cur2.lastrowid or 0)

    return db.write(_run)


def _api_refresh(db):  # noqa: ANN001, ANN202
    """直接调路由函数（不起 HTTP 服务，测的是逻辑不是框架）。"""
    from app.api.routes import workbench as wb

    return asyncio_run(wb.refresh())


def asyncio_run(coro):  # noqa: ANN001, ANN201
    import asyncio

    return asyncio.new_event_loop().run_until_complete(coro)


def test_refresh_requeues_stalled_job(fresh_db) -> None:  # noqa: ANN001
    """停滞 15 分钟的任务，点刷新后应退回 pending。"""
    db = fresh_db
    jid = _seed(db, minutes_ago=15)

    res = _api_refresh(db)

    assert res.get("ok") is True
    assert int(res.get("requeued") or 0) >= 1, f"刷新没回收任何任务：{res}"
    row = db.query_one("SELECT state, message FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert row["state"] == "pending", f"job 仍是 {row['state']}，刷新等于没做事"
    assert "重新排队" in str(row["message"] or "")


def test_refresh_does_not_touch_fresh_job(fresh_db) -> None:  # noqa: ANN001
    """**关键**：正常在跑（2 分钟前还有心跳）的任务不能被刷新误杀。"""
    db = fresh_db
    jid = _seed(db, minutes_ago=2)

    res = _api_refresh(db)

    assert int(res.get("requeued") or 0) == 0, "把正常推进的任务误杀了"
    row = db.query_one("SELECT state FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert row["state"] == "running", "刚有进展的任务被改状态了"


def test_threshold_is_10_minutes_not_30(fresh_db) -> None:  # noqa: ANN001
    """阈值必须是 ~10 分钟（与前端 taskStall 的 STALL_MINUTES 对齐）。

    用户看到「⚠ 已 12 分钟没有进展」时点刷新，就该能救回来。
    如果阈值还是 30 分钟，12 分钟的任务点了没反应 —— 那和没做一样。
    """
    db = fresh_db
    jid = _seed(db, minutes_ago=12)

    res = _api_refresh(db)
    assert int(res.get("requeued") or 0) >= 1, (
        "12 分钟的任务没被回收 —— 阈值还是 30 分钟？用户看到警告也救不回来"
    )
    row = db.query_one("SELECT state FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert row["state"] in ("pending", "failed")


def test_refresh_endpoint_not_in_progress(fresh_db) -> None:  # noqa: ANN001
    """**不许把回收塞进 `/progress`** —— 那个接口每 2 秒被轮询一次。

    塞进去等于"每 2 秒自动杀一次卡住的任务"，会误杀正在慢速推进的长任务
    （转写大文件时进度回调本来就可能间隔几分钟）。
    """
    import inspect

    from app.api.routes import workbench as wb

    src = inspect.getsource(wb.progress)
    assert "requeue_stalled" not in src, (
        "progress 接口里做了回收 —— 但它每 2 秒被轮询一次，会误杀慢任务"
    )
