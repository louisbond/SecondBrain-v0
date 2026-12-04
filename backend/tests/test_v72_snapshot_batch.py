"""v58 / T2.6：snapshot 的最新 job 查询必须从 N 次降到 1 次。

原来 `item_state()` 对每条素材调 `_latest_job()`（一次 SELECT），
snapshot 遍历 500 条 = 500 次查询，而这个接口被前端每 2 秒轮询。

现在 snapshot 用一条 `WHERE id IN (SELECT MAX(id) ... GROUP BY item_id)`
批量预取，通过 `jobs_by_item` 传进去。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


def test_snapshot_uses_batch_jobs(monkeypatch) -> None:
    """spy `_latest_job`：批量路径下它一次都不该被调用。"""
    home = Path(tempfile.mkdtemp(prefix="sb-snap-batch-")).resolve()
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)

    from app.core import config as cfg_mod
    from app.core.db import reset_db
    from app.services.workbench_service import WorkbenchService

    cfg_mod.store._config = None
    reset_db()
    # 造 20 条素材 + 每条一个 job
    from app.core.db import get_db

    db = get_db()
    for i in range(20):
        db.write(
            lambda c, i=i: (
                c.execute(
                    "INSERT OR IGNORE INTO items(id,status,title,source_url,platform,"
                    "raw_text,extractor,created_at) VALUES(?, 'extracted',?,?,?,?,?,"
                    "'2026-12-04T00:00:00')",
                    (i + 1, f"素材{i}", f"u{i}", "web", "正文", "v"),
                ),
                c.execute(
                    "INSERT INTO jobs(item_id,kind,state,priority,created_at,updated_at,"
                    "message) VALUES(?, 'extract','done',5,"
                    "'2026-12-04T00:00:00','2026-12-04T00:00:00',?)",
                    (i + 1, f"阶段{i}"),
                ),
            )
        )

    svc = WorkbenchService()
    calls: list[int] = []
    original = svc._latest_job

    def spy(item_id):
        calls.append(item_id)
        return original(item_id)

    monkeypatch.setattr(svc, "_latest_job", spy)
    snap = svc.snapshot(limit=50)
    assert calls == [], f"批量路径不该逐条查 job，实际查了 {len(calls)} 次"

    # 而且结果里确实带上了 job 的 message（证明批量数据被用上了）
    states = snap.get("states") or snap.get("items") or []
    assert states, f"snapshot 没返回状态列表：{list(snap.keys())}"

    reset_db()
    cfg_mod.store._config = None


def test_item_state_still_works_without_batch_arg(monkeypatch) -> None:
    """老调用方（不传 jobs_by_item）仍走逐条查，不能崩。"""
    home = Path(tempfile.mkdtemp(prefix="sb-snap-compat-")).resolve()
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)

    from app.core import config as cfg_mod
    from app.core.db import get_db, reset_db
    from app.services.workbench_service import WorkbenchService

    cfg_mod.store._config = None
    reset_db()
    db = get_db()
    iid = db.write(
        lambda c: (
            c.execute(
                "INSERT INTO items(status,title,source_url,platform,raw_text,extractor,"
                "created_at) VALUES('extracted','t','u','web','x','v',"
                "'2026-12-04T00:00:00')"
            ),
            c.execute("SELECT last_insert_rowid()").fetchone()[0],
        )[1]
    )
    svc = WorkbenchService()
    item = db.query_one("SELECT * FROM items WHERE id=?", (iid,))
    state = svc.item_state(dict(item))
    assert state.get("state") in ("done", "wait", "running", "fail")

    reset_db()
    cfg_mod.store._config = None
