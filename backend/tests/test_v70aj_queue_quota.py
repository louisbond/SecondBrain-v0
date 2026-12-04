"""批次 4：队列配额 + 排队位置。

这些用例锁住三件事：
1. **配额按素材算**，不按 job 算，也不把同一条素材算两次；
2. **只拦采集入口**（extract / asr），pipeline 自动补排的 embed/ocr
   不受影响 —— 否则已经采完的素材会因为"队列里还有别的"而卡在半路；
3. **排队位置与调度器同一口径**（`JobQueue._claim_next`）。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from app.core import config as config_mod
from app.core.db import get_db, reset_db

_ENV_KEYS = ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB")

_SINGLETONS = (
    ("app.services.ingest_service", "_ingest"),
    ("app.services.workbench_service", "_service"),
    # **队列也是全局单例**：漏了它，`_queue_context()` 会沿用上一个测试
    # 创建的 JobQueue（连着旧的 home），查出来永远是空 —— 单跑能过、
    # 全量跑就红，是最难查的那种。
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
    home = tempfile.mkdtemp(prefix="sb-v70aj-")
    (Path(home) / "vault").mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = home
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset()
    try:
        from app.workers.queue import JobQueue

        yield JobQueue(), get_db()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset()


def _mk_item(db, title: str, audio_ms: int = 0) -> int:
    def _run(conn):
        cur = conn.execute(
            "INSERT INTO items (source_url, title, status, audio_ms) VALUES (?, ?, 'queued', ?)",
            (f"file:{title}", title, audio_ms),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _limit(monkeypatch, value: int) -> None:
    """把配额改成 value（0 = 不限制）。"""

    class _Queue:
        max_pending_items = value

    class _Cfg:
        queue = _Queue()

    monkeypatch.setattr("app.workers.queue.get_config", lambda: _Cfg())


def test_defaults_are_sane() -> None:
    from app.core.config import QueueConfig

    cfg = QueueConfig()
    assert cfg.max_pending_items == 50
    assert 0.1 <= cfg.asr_realtime_factor <= 1.0
    assert cfg.default_media_seconds > 0


def test_quota_rejects_extra_items(fresh_db, monkeypatch) -> None:
    """上限 2：第 3 条素材明确报「队列已满」，不是静默入队。"""
    from app.workers.queue import QueueFull

    q, db = fresh_db
    _limit(monkeypatch, 2)
    i1 = _mk_item(db, "第一条")
    i2 = _mk_item(db, "第二条")
    i3 = _mk_item(db, "第三条")

    q.enqueue(i1, "asr")
    q.enqueue(i2, "asr")
    with pytest.raises(QueueFull) as err:
        q.enqueue(i3, "asr")
    assert err.value.limit == 2
    assert err.value.depth == 2
    assert "队列已满" in str(err.value)


def test_quota_does_not_double_count_same_item(fresh_db, monkeypatch) -> None:
    """同一条素材的 extract→asr 不该被自己的前一个任务挤掉。

    这是最容易写错的边界：计数时若不排除自身，导入 2 条素材时
    第 2 条的 asr 会因为"队列里已有 2 条"被拒。
    """
    q, db = fresh_db
    _limit(monkeypatch, 2)
    i1 = _mk_item(db, "第一条")
    i2 = _mk_item(db, "第二条")

    q.enqueue(i1, "extract")
    q.enqueue(i2, "extract")
    # 两条都已经在队列里，各自的 asr 仍然能进去
    q.enqueue(i1, "asr")
    q.enqueue(i2, "asr")


def test_quota_only_blocks_collect_kinds(fresh_db, monkeypatch) -> None:
    """pipeline 自动补排的 embed/ocr/layout 不受配额限制。

    否则一条素材刚转写完、要排 embed 时，因为队列里还有别的素材，
    向量就永远生成不了 —— 而且不报错（异常被 worker 吞掉）。
    """
    q, db = fresh_db
    _limit(monkeypatch, 1)
    i1 = _mk_item(db, "第一条")
    i2 = _mk_item(db, "第二条")
    q.enqueue(i1, "asr")

    # 第 2 条素材的采集入口被拒
    from app.workers.queue import QueueFull

    with pytest.raises(QueueFull):
        q.enqueue(i2, "asr")
    # 但它的后处理任务照常入队
    q.enqueue(i2, "embed")
    q.enqueue(i2, "ocr")
    q.enqueue(i2, "layout")


def test_dedupe_returns_same_job(fresh_db, monkeypatch) -> None:
    """重复入队复用同一个 job，不占额外名额。"""
    q, db = fresh_db
    _limit(monkeypatch, 1)
    i1 = _mk_item(db, "第一条")
    j1 = q.enqueue(i1, "asr")
    j2 = q.enqueue(i1, "asr")
    assert j1 == j2


def test_quota_frees_up_when_job_done(fresh_db, monkeypatch) -> None:
    """前面素材跑完（job 变 done）→ 名额释放。"""
    from app.workers.queue import QueueFull

    q, db = fresh_db
    _limit(monkeypatch, 1)
    i1 = _mk_item(db, "第一条")
    i2 = _mk_item(db, "第二条")
    job = q.enqueue(i1, "asr")
    with pytest.raises(QueueFull):
        q.enqueue(i2, "asr")

    q._finish(job, "done", None)  # noqa: SLF001 - 本测试就是要模拟"跑完"
    q.enqueue(i2, "asr")


def test_limit_zero_means_unlimited(fresh_db, monkeypatch) -> None:
    """0 = 不限制（老用户想恢复「无条件入队」时的退路）。"""
    q, db = fresh_db
    _limit(monkeypatch, 0)
    for i in range(8):
        q.enqueue(_mk_item(db, f"第{i}条"), "asr")


def test_pending_items_follows_dispatch_order(fresh_db, monkeypatch) -> None:
    """`pending_items()` 的顺序必须与调度器一致（先提交的在前）。"""
    q, db = fresh_db
    _limit(monkeypatch, 0)
    i1 = _mk_item(db, "第一条")
    i2 = _mk_item(db, "第二条")
    i3 = _mk_item(db, "第三条")
    q.enqueue(i1, "extract")
    q.enqueue(i2, "extract")
    q.enqueue(i3, "extract")

    rows = q.pending_items()
    assert [int(r["item_id"]) for r in rows] == [i1, i2, i3]

    # 领走第一条（模拟它在跑）→ 它仍排最前（同一素材的剩余任务优先）
    first = q._claim_next()  # noqa: SLF001
    assert first is not None and int(first["item_id"]) == i1
    rows2 = q.pending_items()
    assert int(rows2[0]["item_id"]) == i1, "正在跑的素材必须留在队首"
    assert int(rows2[0]["running_jobs"]) == 1


def test_queue_context_positions_and_eta(fresh_db, monkeypatch) -> None:
    """位置从 1 开始，ETA 按前面素材的音频时长累计。"""
    from app.services.workbench_service import WorkbenchService

    q, db = fresh_db
    _limit(monkeypatch, 0)
    # 60s / 未抽音频(按默认120s) / 120s
    i1 = _mk_item(db, "第一条", audio_ms=60_000)
    i2 = _mk_item(db, "第二条", audio_ms=0)
    i3 = _mk_item(db, "第三条", audio_ms=120_000)
    for iid in (i1, i2, i3):
        q.enqueue(iid, "extract")

    ctx = WorkbenchService()._queue_context()  # noqa: SLF001
    assert ctx["positions"] == {i1: 1, i2: 2, i3: 3}
    assert ctx["pending_items"] == 3
    # 0.35 倍：第一条占 21s；第二条按默认 120s 占 42s
    assert ctx["etas"][i1] == 0
    assert ctx["etas"][i2] == pytest.approx(21, abs=2)
    assert ctx["etas"][i3] == pytest.approx(63, abs=3)
    assert ctx["asr_workers"] >= 1


def test_item_state_exposes_queue_fields(fresh_db, monkeypatch) -> None:
    """`item_state` 要把位置/ETA 带到接口返回里（前端直接读）。"""
    from app.services.workbench_service import WorkbenchService

    q, db = fresh_db
    _limit(monkeypatch, 0)
    i1 = _mk_item(db, "第一条", audio_ms=60_000)
    i2 = _mk_item(db, "第二条", audio_ms=60_000)
    q.enqueue(i1, "asr")
    q.enqueue(i2, "asr")

    svc = WorkbenchService()
    ctx = svc._queue_context()  # noqa: SLF001
    item = {
        "id": i2,
        "title": "第二条",
        "status": "extracting",
        "raw_text": "一段正文",
        "source_name": "",
        "inbox_path": "",
    }
    state = svc.item_state(item, ctx)
    assert state["queue_position"] == 2
    assert state["queue_eta_s"] == pytest.approx(21, abs=2)

    # 不在队列里的条目（已跑完）不该带位置 —— 那是过期信息
    item_done = dict(item, id=999, status="extracted")
    assert svc.item_state(item_done, ctx)["queue_position"] is None
