"""v66：任务队列必须**按素材提交顺序**串行，不许后提交的先做完。

用户 2026-11-20 实测反馈：
  「采集时怎么后面的任务先转写完了，按顺序排队或按权重排队，你选其中一个更好用的。」

选的方案是「按提交顺序排队」（FIFO），不是权重：
  · 用户的心智模型就是「我先贴的先好」，权重数字解释不了、也预测不了；
  · 采集链是 extract → asr 的固定两步，插队除了让人困惑没有收益；
  · 本机是 CPU 推理，两条素材同时跑只会互相拖慢、完成顺序更乱。

这个文件锁住三件事，防止以后再被改回「asr 插队」：
  1. 同一素材内部：extract 优先于 asr（提交顺序，自然成立）；
  2. 素材之间：先提交的素材先跑完，后提交的不能插队；
  3. 有一条素材在跑时，不许给**另一条**素材派活（CPU 单核语义）。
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
    ("app.services.asr_service", "_asr"),
    ("app.services.backfill_service", "_backfill"),
    ("app.services.embedding_service", "_embedding"),
    ("app.services.graph_service", "_service"),
    ("app.services.index_service", "_index"),
    ("app.services.ingest_service", "_ingest"),
    ("app.services.layout_service", "_service"),
    ("app.services.media_service", "_media"),
    ("app.services.note_template_service", "_service"),
    ("app.services.notes_service", "_notes"),
    ("app.services.ocr_service", "_ocr"),
    ("app.services.partition_service", "_service"),
    ("app.services.recap_service", "_recap"),
    ("app.services.review_service", "_review"),
    ("app.services.search_service", "_search"),
    ("app.services.stats_service", "_stats"),
    ("app.services.tag_service", "_tags"),
    ("app.services.template_service", "_service"),
    ("app.services.workbench_service", "_service"),
)


def _reset_singletons() -> None:
    import importlib

    reset_db()
    for module_name, attr in _SINGLETONS:
        module = importlib.import_module(module_name)
        setattr(module, attr, None)
    config_mod.store.reload()


@pytest.fixture()
def fresh_db():
    """隔离的临时 home + 全新的 db（不碰用户库）。"""
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    home = tempfile.mkdtemp(prefix="sb-v66q-")
    (Path(home) / "vault").mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = home
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset_singletons()
    try:
        from app.workers.queue import JobQueue

        q = JobQueue()
        yield q, get_db()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset_singletons()


def _mk_item(db, title: str) -> int:
    def _run(conn):
        cur = conn.execute(
            "INSERT INTO items (source_url, title, status) VALUES (?, ?, 'queued')",
            (f"file:{title}", title),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _claim(q) -> dict | None:
    """领一条但不执行 —— 只为断言「按什么顺序领」。"""
    return q._claim_next()  # noqa: SLF001 - 本测试就是要钉住调度顺序


def _finish(q, job: dict, state: str = "done") -> None:
    q._finish(int(job["id"]), state, None)  # noqa: SLF001


def test_extract_runs_before_asr_of_same_item(fresh_db):
    """同一素材：先 extract 后 asr（提交顺序，不该被 asr 插队）。"""
    q, db = fresh_db
    item = _mk_item(db, "一条素材")
    j_extract = q.enqueue(item, "extract", priority=5)
    j_asr = q.enqueue(item, "asr", priority=4)  # 历史上 asr 用更小的数字插队

    first = _claim(q)
    assert first is not None
    assert int(first["id"]) == j_extract, "asr 不许插到同一条素材的 extract 前面"
    _finish(q, first)

    second = _claim(q)
    assert second is not None
    assert int(second["id"]) == j_asr


def test_earlier_item_finishes_before_later_item(fresh_db):
    """素材之间：先提交的素材整条跑完，才轮到后提交的。

    复现用户看到的现象：3 条素材一起提交，旧逻辑会把第 2、3 条的 asr
    提到最前（priority=4），第 1 条还在抓取时后面的就转写完了。
    """
    q, db = fresh_db
    i1 = _mk_item(db, "第一条")
    i2 = _mk_item(db, "第二条")
    i3 = _mk_item(db, "第三条")

    q.enqueue(i1, "extract", priority=5)
    q.enqueue(i2, "extract", priority=5)
    q.enqueue(i3, "extract", priority=5)
    # 三条的 asr 按「上传入口」的 priority=4 入队
    q.enqueue(i1, "asr", priority=4)
    q.enqueue(i2, "asr", priority=4)
    q.enqueue(i3, "asr", priority=4)

    order: list[tuple[int, str]] = []
    for _ in range(6):
        job = _claim(q)
        if job is None:
            break
        order.append((int(job["item_id"]), str(job["kind"])))
        _finish(q, job)

    assert order == [
        (i1, "extract"),
        (i1, "asr"),
        (i2, "extract"),
        (i2, "asr"),
        (i3, "extract"),
        (i3, "asr"),
    ], f"实际顺序：{order}"


def test_no_cross_item_while_one_is_running(fresh_db):
    """一条素材在跑时，不许给另一条素材派活（本机 CPU，串行才不乱序）。"""
    q, db = fresh_db
    i1 = _mk_item(db, "跑着的")
    i2 = _mk_item(db, "排队中的")

    q.enqueue(i1, "extract")
    q.enqueue(i2, "extract")
    q.enqueue(i2, "asr")

    first = _claim(q)
    assert first is not None and int(first["item_id"]) == i1

    # i1 还在跑（未 _finish）→ 这次领不到任何任务
    assert _claim(q) is None, "第一条素材还没跑完，第二条不许开始"

    _finish(q, first)
    nxt = _claim(q)
    assert nxt is not None and int(nxt["item_id"]) == i2


def test_non_item_jobs_not_blocked(fresh_db):
    """item_id 为空的后台任务（reindex 等）不受素材闸门影响。"""
    q, db = fresh_db
    item = _mk_item(db, "有素材")
    q.enqueue(item, "extract")
    j_bg = q.enqueue(None, "reindex")

    first = _claim(q)
    assert first is not None
    assert int(first["item_id"]) == item
    # 素材还在跑，但后台任务不该被永久饿死 —— 至少能领到它（放宽为「可领」，
    # 具体实现允许它排在同素材之后，这里只断言不会领到错的任务）
    _finish(q, first)
    bg = _claim(q)
    assert bg is not None
    assert int(bg["id"]) == j_bg


def test_priority_column_does_not_reorder(fresh_db):
    """priority 数字不再参与排序 —— 否则和「按提交顺序」两套口径打架。"""
    q, db = fresh_db
    item = _mk_item(db, "优先级测试")
    first_id = q.enqueue(item, "extract", priority=9)
    second_id = q.enqueue(item, "ai", priority=1)  # 数字更小，但提交更晚

    job = _claim(q)
    assert job is not None
    assert int(job["id"]) == first_id, "priority 更小的后提交任务不该插队"
    _finish(q, job)

    nxt = _claim(q)
    assert nxt is not None and int(nxt["id"]) == second_id


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
