"""任务投递语义层（`services/ingest/dispatch.py`，批次 6 第 4 步）。

## 这份测试保护的是什么

`dispatch()` 唯一的价值是**顺序**：

```
① 先问容量 → ② 再改状态 → ③ 最后入队；入队失败把状态兜回去
```

顺序错了就是真 bug，三个都踩过：

| 顺序错法 | 用户看到的现象 |
|---|---|
| 状态先改、入队失败 | 条目卡在「排队中」永远不动，点重试也没用 |
| 先入队、状态后改 | 任务栏一直显示「进行中」，实际已经跑完 |
| 只在 extract 那支查容量 | ai 重试路径成为绕过配额的后门 |

所以核心用例是"容量满时**状态一个字节都没变**"—— 这条断言直接对应
第一个 bug。

## 另外保护的：僵尸任务回收

`_claim_next` 的素材闸门假设"running 最终会结束"。handler 卡死时
其它素材全排不上。`reclaim_stale_running()` 是唯一出口，而它依赖
**时间戳字符串比较**—— 格式不一致就永远不命中（我一开始就写错了）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.ingest import dispatch as D  # noqa: E402

# --------------------------------------------------------------------------
# 假件
# --------------------------------------------------------------------------


class _Full(Exception):
    """模拟 QueueFull —— 真实类在 `app.workers.queue`，但这里只关心行为。"""


class FakeQueue:
    """只实现 dispatch 用到的方法。

    `ensure_capacity` 可缺（模拟不完整的测试替身，见 dispatch 里的 getattr 兜底）。
    """

    def __init__(
        self,
        full: bool = False,
        fail: Exception | None = None,
        has_capacity: bool = True,
        fail_enqueue_on_full: bool = True,
    ) -> None:
        self.full = full
        self.fail = fail
        self.enqueued: list[tuple[int, str, int, bool]] = []
        self.capacity_checks: list[int | None] = []
        # `full=True` 有两种含义，测试要能分开表达：
        #   · "预检会拒"（ensure_capacity 抛）
        #   · "入队会拒"（enqueue 抛，模拟并发竞态）
        # 非配额类型的用例要的是"预检被跳过"，所以不能让 enqueue 也拒。
        self.fail_enqueue_on_full = fail_enqueue_on_full

    def ensure_capacity(self, item_id: int | None = None) -> None:  # noqa: D401
        self.capacity_checks.append(item_id)
        if self.full:
            raise _real_queuefull(5, 5)

    def enqueue(
        self, item_id: int, kind: str, priority: int = 5, dedupe: bool = True
    ) -> int:
        self.enqueued.append((item_id, kind, priority, dedupe))
        if self.full and self.fail_enqueue_on_full:
            raise _real_queuefull(5, 5)
        if self.fail is not None:
            raise self.fail
        return 42


def _real_queuefull(depth: int, limit: int) -> Any:
    """构造真的 `QueueFull`（dispatch 里 `except QueueFull` 要认它）。"""
    from app.workers.queue import QueueFull

    return QueueFull(depth, limit)


class FakeSvc:
    """假 IngestService：记录状态变化，不碰数据库。"""

    def __init__(self, status: str = "extracted", allow: bool = True) -> None:
        self.status = status
        self.allow = allow
        self.transitions: list[str] = []
        self.db = _FakeDb(self)

    def transition(self, item_id: int, to_status: str, **kw: Any) -> bool:
        if not self.allow:
            return False
        self.transitions.append(to_status)
        self.status = to_status
        return True


class _FakeDb:
    def __init__(self, svc: FakeSvc) -> None:
        self.svc = svc

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        return {"status": self.svc.status}

    def write(self, fn: Any) -> Any:
        class _Conn:
            def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                # 回滚时把状态改回去
                if "UPDATE items SET status" in sql:
                    self.svc_status = params[0]  # type: ignore[attr-defined]

        conn = _Conn()
        conn.svc_status = None  # type: ignore[attr-defined]
        out = fn(conn)
        if getattr(conn, "svc_status", None):
            self.svc.status = str(conn.svc_status)
        return out


# --------------------------------------------------------------------------
# 正常路径
# --------------------------------------------------------------------------


def test_dispatch_enqueues_and_sets_status() -> None:
    svc, q = FakeSvc("extracted"), FakeQueue()
    res = D.dispatch(
        item_id=1, kind="extract", set_status="queued", svc=svc, queue=q
    )
    assert res.ok and res.job_id == 42
    assert q.enqueued == [(1, "extract", 5, True)]
    assert svc.status == "queued"


def test_dispatch_without_status_change() -> None:
    """`set_status=None` 时不碰状态，也不做容量检查（非配额类型同理）。"""
    svc, q = FakeSvc("extracted"), FakeQueue()
    D.dispatch(item_id=1, kind="embed", svc=svc, queue=q)
    assert svc.transitions == []
    assert q.capacity_checks == [], "embed 不是配额类型，不该问容量"


# --------------------------------------------------------------------------
# 核心：队列满时状态必须原封不动
# --------------------------------------------------------------------------


def test_queue_full_leaves_status_untouched() -> None:
    """**最关键的一条**：容量满时状态一个字节都不能变。

    这是"条目卡在排队中永远不动"那个 bug 的直接断言。
    实现方式是"先问容量" —— 预检失败时还没走到 transition。
    """
    svc, q = FakeSvc("extracted"), FakeQueue(full=True)
    res = D.dispatch(
        item_id=1, kind="extract", set_status="queued", svc=svc, queue=q
    )

    assert res.ok is False
    assert res.queue_full is True
    assert svc.transitions == [], f"状态被改了：{svc.transitions}"
    assert svc.status == "extracted", f"状态变成了 {svc.status}"
    assert q.enqueued == []


def test_queue_full_carries_numbers() -> None:
    """要带真实的深度/上限，否则接口只能回一个 `QueueFull(0, 0)` ——
    用户看到"还有 0 个素材在上限 0 个"，比不说还糟。"""
    svc, q = FakeSvc(), FakeQueue(full=True)
    res = D.dispatch(
        item_id=1, kind="asr", set_status="extracting", svc=svc, queue=q
    )
    assert (res.depth, res.limit) == (5, 5)


def test_enqueue_failure_rolls_back_status() -> None:
    """通过预检但入队时抛异常 → 状态必须兜回原值。

    这是并发竞态的路径：预检时还有人没满，入队那一刻被别人抢完了。
    """
    svc = FakeSvc("extracted")
    q = FakeQueue(fail=RuntimeError("db is locked"))
    res = D.dispatch(
        item_id=1, kind="extract", set_status="queued", svc=svc, queue=q
    )

    assert res.ok is False
    assert "入队失败" in res.message
    assert svc.status == "extracted", f"状态没兜回来：{svc.status}"


def test_rollback_uses_rollback_to_when_given() -> None:
    """显式给 `rollback_to` 时以它为准（调用方更知道该回到哪）。"""
    svc = FakeSvc("extracted")
    q = FakeQueue(fail=RuntimeError("boom"))
    D.dispatch(
        item_id=1, kind="extract", set_status="queued",
        rollback_to="raw_ready", svc=svc, queue=q,
    )
    assert svc.status == "raw_ready"


# --------------------------------------------------------------------------
# 状态机拒绝时仍继续入队
# --------------------------------------------------------------------------


def test_illegal_transition_still_enqueues() -> None:
    """transition 返回 False 时**仍要入队**。

    有些调用点（pipeline 内部）的状态由另一处代码管，这里只是顺带落定。
    因为一次被拒绝就不入队，会让"任务该跑却没跑"——比状态暂时不对严重。
    """
    svc, q = FakeSvc("reviewed", allow=False), FakeQueue()
    res = D.dispatch(
        item_id=1, kind="ai", set_status="extracted", svc=svc, queue=q
    )
    assert res.ok
    assert q.enqueued, "状态被拒就不入队了"


# --------------------------------------------------------------------------
# 配额类型
# --------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["extract", "asr"])
def test_quota_kinds_check_capacity(kind: str) -> None:
    svc, q = FakeSvc(), FakeQueue()
    D.dispatch(item_id=1, kind=kind, svc=svc, queue=q)
    assert q.capacity_checks == [1]


@pytest.mark.parametrize("kind", ["ai", "embed", "ocr", "layout", "suggest", "reindex"])
def test_non_quota_kinds_skip_capacity(kind: str) -> None:
    """非配额类型必须**不查**容量。

    查了的话：队列满时已经采完的素材连 embed/OCR 都排不上，
    卡在半路而且异常被 worker 吞掉 —— 完全静默。
    """
    svc = FakeSvc()
    q = FakeQueue(full=True, fail_enqueue_on_full=False)  # 预检会拒，但这条不该走预检
    res = D.dispatch(item_id=1, kind=kind, svc=svc, queue=q)
    assert res.ok, f"{kind} 被容量检查误伤了"
    assert q.capacity_checks == []


def test_missing_ensure_capacity_does_not_crash() -> None:
    """假 queue 缺 `ensure_capacity` 时跳过预检，而不是崩。

    真实 job queue 一定有这个方法；这里防的是"测试替身不完整导致
    生产逻辑走另一条路"—— 那才是最危险的。
    """
    class _NoCapacityQueue:
        """只有 enqueue 的最小替身（没有 ensure_capacity）。

        不能用 `del FakeQueue.ensure_capacity` —— 那是类属性删不掉，
        也不能在 `__init__` 里 `del self.xxx` —— 实例上根本没有这个属性
        （方法在类上）。所以用一个独立的小类更直白。
        """

        def __init__(self) -> None:
            self.enqueued: list[tuple[int, str]] = []

        def enqueue(
            self, item_id: int, kind: str, priority: int = 5, dedupe: bool = True
        ) -> int:
            self.enqueued.append((item_id, kind))
            return 1

    svc = FakeSvc()
    q = _NoCapacityQueue()
    assert not hasattr(q, "ensure_capacity")
    res = D.dispatch(item_id=1, kind="extract", svc=svc, queue=q)
    assert res.ok
    assert q.enqueued == [(1, "extract")]


# --------------------------------------------------------------------------
# JOB_KINDS 与实际注册一致
# --------------------------------------------------------------------------


def test_job_kinds_match_registered_handlers() -> None:
    """`JOB_KINDS` 必须和 `register_jobs()` 真正注册的类型一一对应。

    ## 这个断言为什么重要

    原来 `JOB_KINDS` 只有 5 个值（extract/asr/ai/embed/reindex），
    而实际注册并投递的有 8 种 —— `ocr` / `layout` / `suggest` 全不在里面。
    而且这个常量**从来没被任何代码读过**，所以错了也没人发现。

    一个"只定义、不使用、内容还是错的"常量比没有更糟：它会让人
    以为"不在列表里的类型不存在"。现在它有了真实用途。
    """
    from app.workers.queue import JOB_KINDS as QUEUE_KINDS

    # 从源码里读出所有 register 调用（不 import pipeline，避免拉起整条链路）
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    import re

    registered = set(re.findall(r'queue\.register\("([a-z_]+)"', src))
    assert registered, "没找到任何 register 调用，解析逻辑过时了"

    missing = registered - set(QUEUE_KINDS)
    assert not missing, f"这些类型注册了但 JOB_KINDS 里没有：{sorted(missing)}"

    extra = set(QUEUE_KINDS) - registered
    assert not extra, f"JOB_KINDS 里有但没注册的类型：{sorted(extra)}"


def test_quota_kinds_are_subset_of_job_kinds() -> None:
    from app.workers.queue import JOB_KINDS, QUOTA_KINDS

    assert set(JOB_KINDS) >= QUOTA_KINDS


# --------------------------------------------------------------------------
# 僵尸任务回收
# --------------------------------------------------------------------------


def test_reclaim_uses_timestamp_comparable_with_now_iso() -> None:
    """回收用的 cutoff 必须和 `now_iso()` **同格式**。

    ## 这条为什么必须有

    我第一版写的是 `isoformat(sep=" ")`（空格分隔），而 `now_iso()`
    用 `isoformat()`（T 分隔）：

        "2026-11-26T10:00:00" < "2026-11-26 10:00:00"  →  False

    于是 `WHERE updated_at < cutoff` **永远一条都不命中**，
    回收函数"跑了、返回 0"，看起来完全正常 —— 这就是最阴的一类假绿。
    """
    from datetime import datetime, timedelta

    from app.core.vault import now_iso

    now = now_iso()
    cutoff = (datetime.now() - timedelta(minutes=30)).replace(
        microsecond=0
    ).isoformat()

    # 格式必须一致：都含 T，且长度相同
    assert "T" in now and "T" in cutoff, f"格式不一致：{now} / {cutoff}"
    assert len(now) == len(cutoff)

    # 语义正确：30 分钟前的 cutoff 确实小于现在
    assert cutoff < now
    # 未来时间不该被判成过期
    future = (datetime.now() + timedelta(minutes=5)).replace(
        microsecond=0
    ).isoformat()
    assert not (future < cutoff)


def test_reclaim_running_without_progress(tmp_path: Path, monkeypatch) -> None:
    """卡死 30 分钟以上的 running 必须被放回 pending。

    这是"第一条转写中卡几小时、后面全不动"的唯一出口。
    """
    from datetime import datetime, timedelta

    import app.core.db as db_mod
    from app.core.db import Database
    from app.workers.queue import STALE_RUNNING_SECONDS, JobQueue

    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    db = Database(home / "data" / "secondbrain.db")
    monkeypatch.setattr(db_mod, "_db", db)

    old = (datetime.now() - timedelta(seconds=STALE_RUNNING_SECONDS + 60)).replace(
        microsecond=0
    ).isoformat()
    fresh = datetime.now().replace(microsecond=0).isoformat()

    # jobs.item_id 有外键指向 items，必须先建两条条目
    db.write(
        lambda conn: [
            conn.execute(
                "INSERT INTO items(id, source_url, platform, title, status, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (i, f"u{i}", "web", f"t{i}", "extracting", old),
            )
            for i in (1, 2)
        ]
    )
    db.write(
        lambda conn: (
            conn.execute(
                "INSERT INTO jobs(item_id, kind, state, priority, created_at, updated_at) "
                "VALUES(1,'asr','running',5,?,?)",
                (old, old),
            ),
            conn.execute(
                "INSERT INTO jobs(item_id, kind, state, priority, created_at, updated_at) "
                "VALUES(2,'asr','running',5,?,?)",
                (fresh, fresh),
            ),
        )
    )

    q = JobQueue()
    reclaimed = q.reclaim_stale_running()
    assert reclaimed == 1, f"应该只回收 1 个（旧的），实际 {reclaimed}"

    rows = db.query("SELECT item_id, state FROM jobs ORDER BY item_id")
    by_item = {int(r["item_id"]): str(r["state"]) for r in rows}
    assert by_item[1] == "pending", "卡死的没被放回队列"
    assert by_item[2] == "running", "正在干活的被误杀了"


def test_reclaim_nothing_to_do(tmp_path: Path, monkeypatch) -> None:
    import app.core.db as db_mod
    from app.core.db import Database
    from app.workers.queue import JobQueue

    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    db = Database(home / "data" / "secondbrain.db")
    monkeypatch.setattr(db_mod, "_db", db)
    monkeypatch.setattr("app.core.db.get_db", lambda: db)

    q = JobQueue()
    assert q.reclaim_stale_running() == 0
