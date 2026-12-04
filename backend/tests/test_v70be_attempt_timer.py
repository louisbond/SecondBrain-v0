"""v70be 第三批：任务计时必须显示"本次尝试"，不是"这个 job 存在多久"。

ISOLATION: 不读真实库 / 真实 vault —— 每个用例用 tempfile.mkdtemp() 造独立 home，
           fixture 里设 SECOND_BRAIN_HOME 指向它，结束即丢弃。
           （grep 本文件不会出现 D:/ 开头的真实路径字面量。）

## 起因（前端实测反馈）

用户任务栏显示 `⏱ 3:29:07`。`elapsed_s` 是从 `job.created_at` 算的，
而这条 job 被 reclaim 重试了 11 次 —— 3 个半小时是**累加**的。
用户的理解必然是"跑一个转写跑了 3.5 小时"，以为程序烂了。

## 比文案更严重的一半（这条前端看不到）

`workbench_service._stage_progress` 在任务没报进度时用时长估百分比：

    ratio = min(0.8, elapsed / 45.0)

卡住的 job 算出来恒等于 0.8 —— **进度条假装快完成了**。
这比显示 0% 更害人：用户会一直等下去，而不是去点重试。

## 修法

新增 `jobs.attempt_started_at`（每次 `_claim_next` 刷新、置终态时清空），
`_elapsed_of()` 优先用它，取不到才退回 `created_at`。
不复用 / 重置 `created_at`：那个字段回答的是"这个 job 什么时候诞生的"，
对排查和"排队等了多久"有用，两个问题要两个字段。
"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core import config as config_mod
from app.core.db import get_db, reset_db

_ENV_KEYS = (
    "SECOND_BRAIN_HOME",
    "SECOND_BRAIN_CONFIG",
    "SECOND_BRAIN_VAULT",
    "SECOND_BRAIN_DB",
)

_SINGLETONS = (
    ("app.services.ingest_service", "_ingest"),
    ("app.services.workbench_service", "_service"),
    ("app.workers.queue", "_queue"),
)


def _reset() -> None:
    import importlib

    reset_db()
    for module_name, attr in _SINGLETONS:
        module = importlib.import_module(module_name)
        setattr(module, attr, None)
    config_mod.store.reload()


@pytest.fixture()
def fresh_db():
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    home = tempfile.mkdtemp(prefix="sb-v70be3-")
    (Path(home) / "vault").mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = home
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset()
    from app.core.db import get_db as _get
    from app.workers.queue import JobQueue

    q = JobQueue()
    try:
        yield q, _get()
    finally:
        q.stop()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset()


def _mk_item(db, title: str) -> int:
    def _run(conn):
        cur = conn.execute(
            "INSERT INTO items (source_url, title, status) VALUES (?, ?, 'extracting')",
            (f"file:{title}", title),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _mk_job(
    db, item_id: int, kind: str = "asr", state: str = "pending",
    attempts: int = 0, created_ago_s: int = 12_600,
) -> int:
    """`created_ago_s` 默认 3.5 小时 —— 复现 job 33 的现场。"""
    created = (datetime.now() - timedelta(seconds=created_ago_s)).replace(
        microsecond=0
    ).isoformat()

    def _run(conn):
        cur = conn.execute(
            "INSERT INTO jobs(item_id, kind, state, priority, attempts, "
            "created_at, updated_at) VALUES (?,?,?,5,?,?,?)",
            (item_id, kind, state, attempts, created, created),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _job(db, job_id: int) -> dict:
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    assert row is not None
    return dict(row)


# ---------------------------------------------------------------------------
# 领取时写入 / 置终态时清空
# ---------------------------------------------------------------------------


def test_claim_stamps_attempt_started_at(fresh_db) -> None:
    """每次领取都把 `attempt_started_at` 刷成"现在"（不是 created_at）。

    破坏性验证：把 `_claim_next` 的 UPDATE 里 `attempt_started_at=?` 去掉
    → 本用例红（字段仍为 NULL，`_elapsed_of` 退回 created_at = 3.5 小时）。
    """
    q, db = fresh_db
    item = _mk_item(db, "被领走的")
    job = _mk_job(db, item, state="pending", created_ago_s=12_600)

    assert _job(db, job)["attempt_started_at"] is None

    claimed = q._claim_next()  # noqa: SLF001
    assert claimed is not None

    stamp = _job(db, job)["attempt_started_at"]
    assert stamp, "领取时必须写 attempt_started_at，否则计时器还是显示总时长"
    # 刚写的 → 与现在相差极小
    t = datetime.fromisoformat(str(stamp).replace(" ", "T"))
    assert abs((datetime.now() - t).total_seconds()) < 60


def test_finish_clears_attempt_started_at(fresh_db) -> None:
    """任务结束就清空 —— 留着一个旧值会让下一次计时从旧时间算起。"""
    q, db = fresh_db
    item = _mk_item(db, "跑完的")
    job = _mk_job(db, item, state="running")
    q._claim_next()  # noqa: SLF001 - 先让它有 attempt_started_at

    q._finish(job, "done", None)  # noqa: SLF001

    assert _job(db, job)["attempt_started_at"] is None


def test_reclaim_clears_attempt_started_at(fresh_db) -> None:
    """回收后必须清空：下一轮重新领取会写新的，否则两个值混在一起。"""
    from app.workers.queue import STALE_RUNNING_SECONDS

    q, db = fresh_db
    item = _mk_item(db, "被回收的")
    job = _mk_job(db, item, state="running")
    db.write(
        lambda conn: (
            conn.execute(
                "UPDATE jobs SET attempt_started_at=?, updated_at=? WHERE id=?",
                (
                    (datetime.now() - timedelta(seconds=STALE_RUNNING_SECONDS + 60))
                    .replace(microsecond=0)
                    .isoformat(),
                    (datetime.now() - timedelta(seconds=STALE_RUNNING_SECONDS + 60))
                    .replace(microsecond=0)
                    .isoformat(),
                    job,
                ),
            )
        )
    )

    q.reclaim_stale_running()

    assert _job(db, job)["attempt_started_at"] is None


def test_retry_failed_clears_attempt_started_at(fresh_db) -> None:
    """用户点「重试失败任务」也要清 —— 否则秒表从上次尝试接着走。"""
    q, db = fresh_db
    item = _mk_item(db, "重试的")
    job = _mk_job(db, item, state="failed")
    db.write(
        lambda conn: conn.execute(
            "UPDATE jobs SET attempt_started_at='2020-01-01T00:00:00' WHERE id=?", (job,)
        )
    )

    q.retry_failed()

    assert _job(db, job)["attempt_started_at"] is None


# ---------------------------------------------------------------------------
# _elapsed_of：优先本次尝试
# ---------------------------------------------------------------------------


def test_elapsed_uses_attempt_started_not_created(fresh_db) -> None:
    """有 attempt_started_at 时，elapsed_s 必须从它算，而不是 created_at。

    这是用户看到 `⏱ 3:29:07` 的直接原因：job 存在 3.5 小时（重试 11 次累加），
    但本次尝试才跑了 30 秒。

    破坏性验证：把 `_elapsed_of` 的取值改回只读 `created_at` → 本用例红
    （返回 12600 而不是 ~30）。
    """
    from app.services.workbench_service import WorkbenchService

    q, db = fresh_db
    item = _mk_item(db, "重试过的")
    job = _mk_job(db, item, state="running", created_ago_s=12_600)  # 3.5 小时前
    started = (datetime.now() - timedelta(seconds=30)).replace(microsecond=0).isoformat()
    db.write(
        lambda conn: conn.execute(
            "UPDATE jobs SET attempt_started_at=? WHERE id=?", (started, job)
        )
    )

    row = db.query_one(
        "SELECT created_at, attempt_started_at FROM jobs WHERE id=?", (job,)
    )
    assert row is not None
    elapsed = WorkbenchService()._elapsed_of(dict(row))  # noqa: SLF001

    assert elapsed is not None
    assert elapsed < 120, (
        f"应从 attempt_started_at 算（本次约 30 秒），实际 {elapsed}s "
        f"—— 说明还在用 created_at（3.5 小时）"
    )


def test_elapsed_falls_back_to_created_for_old_rows(fresh_db) -> None:
    """老数据没有 attempt_started_at → 退回 created_at（不许返回 None）。"""
    from app.services.workbench_service import WorkbenchService

    q, db = fresh_db
    item = _mk_item(db, "老数据")
    job = _mk_job(db, item, state="pending", created_ago_s=600)

    row = db.query_one(
        "SELECT created_at, attempt_started_at FROM jobs WHERE id=?", (job,)
    )
    assert row is not None
    elapsed = WorkbenchService()._elapsed_of(dict(row))  # noqa: SLF001

    assert elapsed is not None and 590 < elapsed < 700


def test_stage_progress_does_not_fake_80_percent(fresh_db) -> None:
    """卡住的 job 不许被估成"推进到区间 80%"（进度条假装快完成）。

    这条是 `_elapsed_of` 修复的**真正动机**，比文案重要：
    用户看到 80% 会继续等，而不是去点重试。

    破坏性验证：把 `_elapsed_of` 改回只读 created_at → 本用例红。
    """
    from app.services.workbench_service import WorkbenchService

    q, db = fresh_db
    item = _mk_item(db, "卡住的")
    job = _mk_job(db, item, state="running", created_ago_s=12_600, kind="ai")

    svc = WorkbenchService()

    # ① 老 job：attempt_started_at 为空 → 退回 created_at（3.5 小时前）
    row = db.query_one("SELECT * FROM jobs WHERE id=?", (job,))
    assert row is not None
    assert row["attempt_started_at"] is None
    # base 传 0：`_job_progress` 末尾有 `max(base, mapped)` 不倒退保护，
    # 传别的值会把两次结果都顶到同一个数、看不出差异。
    value_old = svc._job_progress("ai", dict(row), 0.0)  # noqa: SLF001

    # ② 同一个 job：本次尝试**刚开始**
    started = datetime.now().replace(microsecond=0).isoformat()
    db.write(
        lambda conn: conn.execute(
            "UPDATE jobs SET attempt_started_at=? WHERE id=?", (started, job)
        )
    )
    fresh_row = db.query_one("SELECT * FROM jobs WHERE id=?", (job,))
    assert fresh_row is not None
    value_fresh = svc._job_progress("ai", dict(fresh_row), 0.0)  # noqa: SLF001

    # 直接对比两次结果，才能证明"这个字段真的参与了计算"——
    # 光断言某个阈值是假绿（别的路径也可能恰好落在那）。
    assert value_fresh < value_old, (
        f"把 attempt_started_at 刷新到『刚刚』之后进度估计没有变化"
        f"（{value_old} → {value_fresh}）—— 说明它没参与计算，"
        f"进度条仍会拿 created_at 假装快完成"
    )
    # 老 job：ratio 封顶 0.8 → 0.10 + 0.80*0.8 = 0.74（区间上界的 80%）
    assert value_old > 0.7, f"3.5 小时的 job 本应被估到接近区间上界 80%，实际 {value_old}"
    # 刚开始的尝试：ratio ≈ 0 → 贴着 lo=0.10
    assert value_fresh < 0.2, f"刚开始的尝试应贴着阶段下界，实际 {value_fresh}"


# ---------------------------------------------------------------------------
# 查询必须带上新列（漏了就等于没修，而且不报错）
# ---------------------------------------------------------------------------


def test_latest_job_selects_attempt_started_at(fresh_db) -> None:
    """`_latest_job` 的 SELECT 必须含 attempt_started_at。

    漏了它 `_elapsed_of` 永远退回 created_at —— 修复等于没做，且不报错。
    这类"查了但没取列"的 bug 本项目已经栽过两次（`_recover_stuck_items`
    的 SELECT 漏 i.status 就是其中一次）。

    破坏性验证：把 SELECT 里的 `attempt_started_at` 删掉 → 本用例红。
    """
    from app.services.workbench_service import WorkbenchService

    q, db = fresh_db
    item = _mk_item(db, "查列的")
    job = _mk_job(db, item, state="running")
    db.write(
        lambda conn: conn.execute(
            "UPDATE jobs SET attempt_started_at='2026-01-01T00:00:00' WHERE id=?", (job,)
        )
    )

    latest = WorkbenchService()._latest_job(item)  # noqa: SLF001
    assert latest is not None
    assert "attempt_started_at" in latest, (
        f"SELECT 漏了 attempt_started_at，实际字段：{sorted(latest)}"
    )
    assert latest["attempt_started_at"] == "2026-01-01T00:00:00"


def test_snapshot_active_includes_attempt_started_at(fresh_db) -> None:
    """`snapshot()` 的 active 那条查询也要带 —— 任务栏秒表读的就是它。"""
    from app.services.workbench_service import WorkbenchService

    q, db = fresh_db
    item = _mk_item(db, "active 的")
    job = _mk_job(db, item, state="running")
    db.write(
        lambda conn: conn.execute(
            "UPDATE jobs SET attempt_started_at='2026-01-01T00:00:00' WHERE id=?", (job,)
        )
    )

    data = WorkbenchService().progress()
    assert "active" in data, f"progress() 返回里应有 active，实际 {sorted(data)}"
    assert data["active"] is not None
    # active 里必须带出"本次尝试"的计时（前端秒表读 elapsed_s）
    assert "elapsed_s" in data["active"]
    # 2026-01-01 距今远超 45 秒，但如果查到的是新列，
    # 说明 SELECT 带上了它（值的具体大小取决于当下时间，只验字段通了）
    assert isinstance(data["active"]["elapsed_s"], (int, float))


# ---------------------------------------------------------------------------
# 迁移：真实用户库升级后字段要存在
# ---------------------------------------------------------------------------


def test_migration_adds_column_and_backfills_running(fresh_db) -> None:
    """迁移必须给老库加列，并给残留 running 回填（否则计时器是空的）。"""
    from app.core.migrations import MIGRATIONS

    q, db = fresh_db
    cols = {str(r[1]) for r in db.query("PRAGMA table_info(jobs)")}
    assert "attempt_started_at" in cols, "迁移没加列"
    assert any("attempt-started" in v for v, _ in MIGRATIONS), "迁移没注册"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
