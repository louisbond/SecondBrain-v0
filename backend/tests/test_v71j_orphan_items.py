"""「刷新」要能救「没有 job 的卡死条目」（v71j）。

## 为什么单独一个测试

v71h 已经让 `/api/workbench/refresh` 真的调用 `requeue_stalled()` 了，
但用户 2026-11-29 仍然报「点击刷新没用，重启有用」。

原因是一类**jobs 表里看不见的卡死**：`requeue_stalled()` 只扫
`jobs.state='running'`，而当条目停在 `extracting` 却**没有任何
running/pending job** 时，那段的 SELECT 返回 0 行 —— 刷新等于没做事。

这类条目恰好会被**重启**兜住（`_recover_stuck_items()` 在启动时扫
`items.status IN ('ai_processing','extracting',...)`），所以表现就是
「刷新没用、重启有用」——和用户的描述逐字对应。

## 测什么

1. 孤儿条目（extracting + 无 job）→ 刷新后落成 `extract_failed`，
   带可读的 `error_reason`，用户能重试。
2. **反向**：有 running job 的条目不能被误判（它会被主逻辑按 10 分钟
   阈值单独处理，不该被这个兜底顺手打失败）。
3. **反向**：刚创建、还没到阈值的孤儿条目不动（避免误杀正在起跑的）。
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
    home = Path(tempfile.mkdtemp(prefix="sb-v71jo-"))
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


def _seed_item(db, status: str, minutes_ago: int, title: str) -> int:  # noqa: ANN001
    ts = (datetime.now() - timedelta(minutes=minutes_ago)).replace(microsecond=0).isoformat()

    def _run(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES(?,?,'u','web','','x',?)",
            (status, title, ts),
        )
        return int(cur.lastrowid or 0)

    return db.write(_run)


def _seed_job(db, item_id: int, state: str, minutes_ago: int, kind: str = "extract") -> int:  # noqa: ANN001
    ts = (datetime.now() - timedelta(minutes=minutes_ago)).replace(microsecond=0).isoformat()

    def _run(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO jobs(item_id,kind,state,progress,priority,attempts,"
            "created_at,updated_at) VALUES(?,?,?,0.2,5,1,?,?)",
            (item_id, kind, state, ts, ts),
        )
        return int(cur.lastrowid or 0)

    return db.write(_run)


def _refresh():  # noqa: ANN202
    """走真实路由（与 v71h 测试同一路径：测逻辑不测框架）。"""
    import asyncio

    from app.api.routes import workbench as wb

    return asyncio.new_event_loop().run_until_complete(wb.refresh())


def test_orphan_extracting_item_is_failed(fresh_db) -> None:  # noqa: ANN001
    """extracting 但没有任何 job 的条目 —— 刷新必须救回来。

    这就是用户「刷新没用、重启有用」的那类：jobs 表里查不到任何东西，
    v71h 的 requeue_stalled 扫了个空。
    """
    db = fresh_db
    iid = _seed_item(db, "extracting", minutes_ago=45, title="孤儿转写")

    res = _refresh()

    assert res.get("ok") is True
    assert int(res.get("requeued") or 0) >= 1, f"孤儿条目没被救：{res}"
    row = db.query_one("SELECT status, error_reason, error_detail FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "extract_failed", f"条目仍是 {row['status']}，刷新等于没做事"
    # 原因必须可读、可归因 —— 不能让用户看到一个空字符串
    assert row["error_reason"] == "job_lost"
    assert "重试" in str(row["error_detail"] or ""), row["error_detail"]


def test_orphan_ai_processing_goes_to_ai_failed(fresh_db) -> None:  # noqa: ANN001
    """ai_processing 的孤儿应该落 ai_failed，不是 extract_failed。

    落错状态会把"AI 那一步失败"说成"采集失败"，用户会去重采链接 ——
    白费一次抓取。与 `_recover_stuck_items` 的口径必须一致。
    """
    db = fresh_db
    iid = _seed_item(db, "ai_processing", minutes_ago=45, title="孤儿 AI")

    _refresh()

    row = db.query_one("SELECT status FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "ai_failed", row["status"]


def test_running_job_item_not_touched(fresh_db) -> None:  # noqa: ANN001
    """**反向**：有 running job 的条目不能被这个兜底打失败。

    那种条目由主逻辑（按 jobs.updated_at 10 分钟阈值）处理；如果这里
    也动手，一条**刚开始跑**（job 创建 8 分钟、进度在推）的正常任务会被
    顺手判死 —— 比卡住更糟。
    """
    db = fresh_db
    iid = _seed_item(db, "extracting", minutes_ago=45, title="正常在跑")
    _seed_job(db, iid, "running", minutes_ago=2)  # 2 分钟前还有心跳

    _refresh()

    row = db.query_one("SELECT status FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "extracting", "把正常在跑的任务误杀了"


def test_fresh_orphan_not_touched(fresh_db) -> None:  # noqa: ANN001
    """**反向**：刚创建、还没到阈值的孤儿不动（可能是正在起跑的空隙）。

    `enqueue` 与 worker 真正开始跑之间有几百毫秒，这段时间条目已经是
    extracting 而 job 还没落库。按 10 分钟阈值就完全避开这个窗口。
    """
    db = fresh_db
    iid = _seed_item(db, "extracting", minutes_ago=0, title="刚起跑")

    res = _refresh()

    row = db.query_one("SELECT status FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "extracting", (
        f"刚创建的条目被误判成孤儿（返回 {res}）—— 会误杀正在起跑的任务"
    )


def test_done_job_orphan_is_fixed(fresh_db) -> None:  # noqa: ANN001
    """job 已 done 但条目还停在 extracting —— 收尾迁移失败的典型。

    `pipeline._mark_raw_ready` 里 transition 抛异常时，job 已经是 done，
    items 却回不去。这种在 jobs 表里完全查不到 running，只能靠本兜底。
    """
    db = fresh_db
    iid = _seed_item(db, "extracting", minutes_ago=30, title="收尾失败")
    _seed_job(db, iid, "done", minutes_ago=30)

    _refresh()

    row = db.query_one("SELECT status FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "extract_failed", row["status"]
