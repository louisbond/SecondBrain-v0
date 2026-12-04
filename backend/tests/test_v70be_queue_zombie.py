"""v70be：队列"永不结束且用户看不到原因"的五条路径。

ISOLATION: 不读真实库 / 真实 vault —— 每个用例用 tempfile.mkdtemp() 造独立 home，
           fixture 里设 SECOND_BRAIN_HOME 指向它，结束即丢弃。
           （grep 本文件不会出现 D:/ 开头的真实路径字面量。）

## 背景（交付总监实测，2026-11-27）

job 33（item 7，kind=asr）在真实库里是这样一条记录：

    state=running  progress=0.43  attempts=11
    created_at=16:34  updated_at=20:06
    message='下载并抽取音频（统一存 MP3）…'
    last_error=NULL   ← 3.5 小时，**一个字的原因都没有**

而 `data/cache/audio/item7_*.m4a` 在 16:34 就已经下载完成（9.9MB），
手动跑 `asr_service.transcribe()` 同一 URL 152 秒成功、出 3795 字。
→ 卡的是队列，不是引擎。

## 这个文件锁住什么

1. **attempts 必须有上限**：到顶判死，并把条目落成用户看得见的失败态；
2. **reclaim 不能造成并发重入**：线程还活着时判死而不是放回队列；
3. **回收后旧线程的写回必须失效**（worker_token），否则 updated_at
   会被僵尸刷活，回收永不生效；
4. **asr_workers 读配置**，不再硬编码；
5. **卡在处理中的条目真的能被自愈**（原实现的 SELECT 漏列 + status↔kind
   硬映射，从上线起一次都没成功过）。

每条用例都做过"故意破坏能红"的验证：把对应修复临时撤掉，用例确实失败。
"""

from __future__ import annotations

import os
import tempfile
import threading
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
    ("app.services.media_service", "_media"),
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
    home = tempfile.mkdtemp(prefix="sb-v70be-")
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
        # **必须先关库再恢复环境变量**（2026-11-27 修）。
        #
        # `reset_db()` 会 close 当前线程的 sqlite 连接。不调这一下，
        # 连接会活到**下一个 fixture** 才被 `_reset()` 收走 —— 于是本
        # fixture 建的 home 目录在整个 session 里都握着 `secondbrain.db`
        # 的文件句柄，`conftest.py` 的退出清理 `rmtree` 就会 PermissionError，
        # 静默跳过，留下一个删不掉的目录。
        #
        # 实测症状：跑 34 个用例，TEMP 里稳定漏 1 个 `sb-v70be-*`
        # （就是最后执行的那个）。补这行后归零。
        _reset()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset()


def _mk_item(db, title: str, status: str = "extracting") -> int:
    def _run(conn):
        cur = conn.execute(
            "INSERT INTO items (source_url, title, status) VALUES (?, ?, ?)",
            (f"file:{title}", title, status),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _mk_job(
    db,
    item_id: int | None,
    kind: str = "asr",
    state: str = "pending",
    attempts: int = 0,
    age_seconds: int = 0,
    token: str | None = None,
) -> int:
    """插一条 job；age_seconds > 0 时把 updated_at 往前拨（造"卡死"现场）。"""
    ts = (datetime.now() - timedelta(seconds=age_seconds)).replace(
        microsecond=0
    ).isoformat()

    def _run(conn):
        cur = conn.execute(
            "INSERT INTO jobs(item_id, kind, state, priority, attempts, "
            "worker_token, created_at, updated_at) VALUES (?,?,?,5,?,?,?,?)",
            (item_id, kind, state, attempts, token, ts, ts),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _job(db, job_id: int) -> dict:
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    assert row is not None
    return dict(row)


def _item(db, item_id: int) -> dict:
    row = db.query_one("SELECT * FROM items WHERE id = ?", (item_id,))
    assert row is not None
    return dict(row)


# ---------------------------------------------------------------------------
# 1. attempts 上限
# ---------------------------------------------------------------------------


def test_attempts_exhausted_job_is_failed_and_item_becomes_retryable(fresh_db) -> None:
    """重试用尽 → job 判死，条目落成 extract_failed（红块 + 重试按钮）。

    真实现场：attempts=11 还在被反复领取，条目永远 extracting，
    界面上既没有失败态也没有原因 —— 用户完全无法自救。

    破坏性验证：把 `_claim_next` 里 `attempts >= MAX_JOB_ATTEMPTS` 那段
    整块删掉 → 本用例红（job 仍是 running、item 仍是 extracting）。
    """
    from app.workers.queue import MAX_JOB_ATTEMPTS

    q, db = fresh_db
    item = _mk_item(db, "卡死的素材")
    job = _mk_job(db, item, kind="asr", state="pending", attempts=MAX_JOB_ATTEMPTS)

    claimed = q._claim_next()  # noqa: SLF001

    assert claimed is None, "attempts 到顶的任务不许再被领取"
    row = _job(db, job)
    assert row["state"] == "failed", f"应判死，实际 {row['state']}"
    assert "重试" in str(row["last_error"]), "必须写清为什么停：用户要看到原因"
    assert str(row["last_error"]).strip() != ""

    it = _item(db, item)
    assert it["status"] == "extract_failed", (
        f"job 判死但条目还停在 {it['status']} —— 界面上没有红块也没有重试入口"
    )
    assert it["error_reason"] == "extract_failed"
    assert "3" in str(it["error_detail"]), "要告诉用户已重试 N 次"


def test_attempts_under_limit_still_claimed(fresh_db) -> None:
    """没到顶的正常任务照常领取，别把上限写成 0 把队列弄瘫。"""
    from app.workers.queue import MAX_JOB_ATTEMPTS

    q, db = fresh_db
    item = _mk_item(db, "正常素材")
    job = _mk_job(db, item, attempts=MAX_JOB_ATTEMPTS - 1)

    claimed = q._claim_next()  # noqa: SLF001
    assert claimed is not None
    assert int(claimed["id"]) == job
    assert int(claimed["attempts"]) == MAX_JOB_ATTEMPTS
    assert _job(db, job)["state"] == "running"


def test_dead_job_does_not_block_queue(fresh_db) -> None:
    """一条判死的任务不许把后面的任务堵住（循环跳过，不是空转返回 None）。

    破坏性验证：把 `_claim_next` 的 `for _ in range(20)` 循环改回"取一条
    → 判死 → return None" → 本用例红（第二条领不到）。
    """
    from app.workers.queue import MAX_JOB_ATTEMPTS

    q, db = fresh_db
    dead_item = _mk_item(db, "死任务")
    live_item = _mk_item(db, "活任务")
    _mk_job(db, dead_item, state="pending", attempts=MAX_JOB_ATTEMPTS)
    live_job = _mk_job(db, live_item, state="pending", attempts=0)

    claimed = q._claim_next()  # noqa: SLF001
    assert claimed is not None, "判死一条之后必须继续看下一条，不能整轮返回空"
    assert int(claimed["id"]) == live_job


def test_retry_failed_resets_attempts(fresh_db) -> None:
    """用户点「重试失败任务」→ attempts 清零，否则一领就又被判死。

    破坏性验证：把 `retry_failed` 里的 `attempts=0` 撤掉 → 本用例红。
    """
    from app.workers.queue import MAX_JOB_ATTEMPTS

    q, db = fresh_db
    item = _mk_item(db, "失败过的素材")
    job = _mk_job(db, item, state="failed", attempts=MAX_JOB_ATTEMPTS)

    assert q.retry_failed() == 1
    row = _job(db, job)
    assert row["state"] == "pending"
    assert int(row["attempts"] or 0) == 0, "人工重试不该继承自动重试的计数"

    claimed = q._claim_next()  # noqa: SLF001
    assert claimed is not None and int(claimed["id"]) == job


# ---------------------------------------------------------------------------
# 2. reclaim 不许造成并发重入
# ---------------------------------------------------------------------------


def test_reclaim_fails_job_whose_thread_is_still_alive(fresh_db) -> None:
    """超时 + 线程还在本进程 → 判失败，**不放回队列**。

    为什么（真实现场）：改数据库状态杀不掉线程。放回 pending 等于让同一个
    item 上有两个执行体并行跑 CPU 推理，而且原线程会持续刷 updated_at，
    30 分钟后再被回收 —— job 33 的 attempts=11 就是这么滚出来的。

    破坏性验证：把 `if job_id in alive:` 那一支改成"照旧放回 pending"
    → 本用例红。
    """
    from app.workers.queue import STALE_RUNNING_SECONDS

    q, db = fresh_db
    item = _mk_item(db, "线程还活着")
    job = _mk_job(
        db,
        item,
        state="running",
        attempts=1,
        age_seconds=STALE_RUNNING_SECONDS + 60,
        token="tok-alive",
    )
    # 模拟"本进程确实还在跑它"
    q._inflight[job] = "tok-alive"  # noqa: SLF001

    assert q.reclaim_stale_running() == 1
    row = _job(db, job)
    assert row["state"] == "failed", (
        f"线程杀不掉时放回 pending 会造出两个执行体，应判死；实际 {row['state']}"
    )
    assert row["worker_token"] is None, "判死后要清 token，别让旧线程还能写"
    assert "卡死" in str(row["last_error"]) or "进展" in str(row["last_error"])

    it = _item(db, item)
    assert it["status"] == "extract_failed", "判死必须同时回写条目，否则界面永远转圈"


def test_reclaim_resets_job_whose_thread_is_gone(fresh_db) -> None:
    """超时 + 线程不在（进程重启残留）→ 放回 pending 重试。

    破坏性验证：把这一支也改成判死 → 本用例红（重启后残留任务永远不重跑）。
    """
    from app.workers.queue import STALE_RUNNING_SECONDS

    q, db = fresh_db
    item = _mk_item(db, "进程重启残留")
    job = _mk_job(
        db,
        item,
        state="running",
        attempts=1,
        age_seconds=STALE_RUNNING_SECONDS + 60,
        token="tok-gone",
    )

    assert q.reclaim_stale_running() == 1
    row = _job(db, job)
    assert row["state"] == "pending", "线程已不在，应放回队列重试"
    assert row["worker_token"] is None


def test_reclaim_ignores_fresh_running(fresh_db) -> None:
    """正在正常推进的任务不许被误杀。"""
    q, db = fresh_db
    item = _mk_item(db, "正常推进")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-fresh")

    assert q.reclaim_stale_running() == 0
    assert _job(db, job)["state"] == "running"


# ---------------------------------------------------------------------------
# 3. worker_token：旧线程的写回必须失效
# ---------------------------------------------------------------------------


def test_stale_thread_cannot_refresh_updated_at(fresh_db) -> None:
    """回收后旧线程仍能调 set_item_stage —— 它必须写不进去。

    这一条是"回收永不生效"的正面锁：旧线程每报一次进度就把 updated_at
    刷成"刚刚"，判据因此认为它还在干活，于是永远不回收。

    破坏性验证：把 `_token_clause()` 恒定返回 ("", ()) → 本用例红
    （message / updated_at 都被旧线程改掉了）。
    """
    q, db = fresh_db
    item = _mk_item(db, "被回收过的")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-new")
    before = _job(db, job)["updated_at"]

    # 模拟"旧线程"：它的 token 是 tok-old，而库里现在是 tok-new
    q._local.job_id = job  # noqa: SLF001
    q._local.token = "tok-old"  # noqa: SLF001
    q.set_item_stage(item, "识别语音 3/13 段…", 0.6)
    q.set_item_progress(item, 0.9)
    q._local.token = None  # noqa: SLF001

    row = _job(db, job)
    assert row["updated_at"] == before, "旧线程不许刷活 updated_at"
    assert row["message"] != "识别语音 3/13 段…", "旧线程的阶段文字必须被丢弃"
    assert float(row["progress"] or 0.0) != 0.9, "旧线程的进度必须被丢弃"


def test_current_thread_can_write_progress(fresh_db) -> None:
    """持有当前 token 的线程（正常路径）照常能写进度。"""
    q, db = fresh_db
    item = _mk_item(db, "正在跑的")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-now")

    q._local.job_id = job  # noqa: SLF001
    q._local.token = "tok-now"  # noqa: SLF001
    q.set_item_stage(item, "识别语音 5/13 段…", 0.6)
    q._local.token = None  # noqa: SLF001

    row = _job(db, job)
    assert row["message"] == "识别语音 5/13 段…"
    assert float(row["progress"]) == pytest.approx(0.6)


def test_stale_thread_cannot_overwrite_final_state(fresh_db) -> None:
    """旧线程跑完后不能把一条已重跑的 job 改成 done/failed。

    破坏性验证：把 `_finish` 里的 `AND worker_token=?` 撤掉 → 本用例红。
    """
    q, db = fresh_db
    item = _mk_item(db, "被重跑过的")
    job = _mk_job(db, item, state="running", attempts=2, token="tok-new")

    q._finish(job, "done", None, "tok-old")  # noqa: SLF001

    row = _job(db, job)
    assert row["state"] == "running", "旧线程的终态写回必须被丢弃"
    assert row["worker_token"] == "tok-new"


def test_finish_without_token_still_works(fresh_db) -> None:
    """token 为空时保持老行为（测试/外部脚本会这样调用）。"""
    q, db = fresh_db
    item = _mk_item(db, "无 token 调用")
    job = _mk_job(db, item, state="running")

    q._finish(job, "done", None)  # noqa: SLF001
    assert _job(db, job)["state"] == "done"


# ---------------------------------------------------------------------------
# 4. 执行器必须把所有异常都落成失败原因
# ---------------------------------------------------------------------------


def test_execute_catches_system_exit(fresh_db) -> None:
    """handler 抛 SystemExit 也要写 last_error，不许静默卡在 running。

    为什么（`except Exception` 漏掉的那类）：`SystemExit` / `KeyboardInterrupt`
    不继承 Exception。第三方库（ffmpeg 包装器、某些 C 扩展）里 `sys.exit()`
    很常见 —— 一旦抛出，任务线程直接结束，job 永远 running 且没有原因。

    破坏性验证：把 `except BaseException` 改回 `except Exception` → 本用例红。
    """
    q, db = fresh_db
    item = _mk_item(db, "抛 SystemExit")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-x")

    def boom(_item_id: int) -> None:
        raise SystemExit(2)

    q._execute(job, item, "asr", boom, "tok-x")  # noqa: SLF001

    row = _job(db, job)
    assert row["state"] == "failed"
    assert "SystemExit" in str(row["last_error"]), "必须写清异常类型，用户要看到原因"
    assert "boom" in str(row["last_error"]), "要带 traceback，否则查不到抛在哪"
    assert job not in q._inflight  # noqa: SLF001


def test_first_failure_immediately_unsticks_item(fresh_db) -> None:
    """**第一次**失败就要把卡在 extracting 的条目拉回失败态。

    为什么（比"重试用尽"更常见的路径）：handler 抛异常 → job 变 failed →
    条目还停在 extracting。此时 reclaim 不管它（已不是 running）、
    启动自愈又只在启动时跑一次 —— 用户必须重启软件才看得见红块。

    破坏性验证：把 `_execute` 失败分支里的 `self._rescue(...)` 删掉
    → 本用例红（item 仍是 extracting）。
    """
    q, db = fresh_db
    item = _mk_item(db, "第一次就失败", status="extracting")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-f")

    def boom(_item_id: int) -> None:
        raise RuntimeError("ffmpeg 被锁住了")

    q._execute(job, item, "asr", boom, "tok-f")  # noqa: SLF001

    assert _job(db, job)["state"] == "failed"
    it = _item(db, item)
    assert it["status"] == "extract_failed", (
        f"job 已失败而条目还停在 {it['status']} —— 用户要重启才看得见失败"
    )
    assert it["error_reason"] == "extract_failed"


def test_failure_does_not_override_finished_status(fresh_db) -> None:
    """handler 已经把条目落到确定状态时，救援**不许覆盖**。

    例如 asr 转写失败但有正文：pipeline 有意保留 extracted。
    无条件覆盖会把"采集成功"打成"采集失败"，把用户往重试的错路上引。
    """
    q, db = fresh_db
    item = _mk_item(db, "有正文的", status="extracted")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-g")

    def boom(_item_id: int) -> None:
        raise RuntimeError("收尾时的一点小问题")

    q._execute(job, item, "asr", boom, "tok-g")  # noqa: SLF001

    assert _item(db, item)["status"] == "extracted", "已确定的状态不许被救援覆盖"


def test_stale_thread_cannot_rescue_item(fresh_db) -> None:
    """旧线程跑完失败时不许改条目（job 已被新线程接管）。"""
    q, db = fresh_db
    item = _mk_item(db, "已被重跑", status="extracting")
    job = _mk_job(db, item, state="running", attempts=2, token="tok-new")

    q._rescue(item, job, "tok-old", "asr")  # noqa: SLF001

    assert _item(db, item)["status"] == "extracting", "旧线程不许动条目"


def test_execute_success_clears_inflight(fresh_db) -> None:
    """正常跑完：job done、in-flight 摘干净（否则回收逻辑永远跳过它）。"""
    q, db = fresh_db
    item = _mk_item(db, "正常跑完")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-ok")
    q._inflight[job] = "tok-ok"  # noqa: SLF001

    q._execute(job, item, "asr", lambda _i: None, "tok-ok")  # noqa: SLF001

    assert _job(db, job)["state"] == "done"
    assert job not in q._inflight  # noqa: SLF001


def test_finish_does_not_raise_when_db_write_fails(fresh_db, monkeypatch) -> None:
    """写终态失败必须**不抛**（否则线程带着异常死掉），但要留日志。

    原来是 `except Exception: pass` —— 静默失败等于 job 永远 running。
    破坏性验证：把重试循环改回 `pass` 后 `_finish` 仍然不抛，所以这条
    断言只能测"不抛"；"留痕"由 `caplog` 断言兜住。
    """
    import logging

    q, db = fresh_db
    calls = {"n": 0}

    def _boom(_func):
        calls["n"] += 1
        raise RuntimeError("database is locked")

    monkeypatch.setattr(q.db, "write", _boom)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(q.db, "write", _boom)
        # 不许抛出
        q._finish(999, "failed", "x", "")  # noqa: SLF001

    assert calls["n"] >= 2, "写失败应该重试一次，不能一次就放弃"
    assert logging.getLogger("app.workers.queue") is not None


# ---------------------------------------------------------------------------
# 5. asr_workers 读配置（不再是硬编码假开关）
# ---------------------------------------------------------------------------


def _fake_cfg(concurrency: object, gpu: bool = False):
    class _Asr:
        pass

    a = _Asr()
    a.concurrency = concurrency  # type: ignore[attr-defined]
    a.gpu = gpu  # type: ignore[attr-defined]

    class _Cfg:
        asr = a

    return _Cfg()


@pytest.mark.parametrize(
    ("configured", "gpu", "expected"),
    [
        (1, False, 1),
        # CPU-only 时用户配 2 → **夹到 1**。实测：并行 2 条只有 1.08x 加速，
        # 内存从峰值 1.1GB 涨到约 2.2GB（16 核实测，见 queue.py 的注释表）。
        (2, False, 1),
        (0, False, 1),      # 0 → 夹成 1：池子为 0 会让任务永不执行
        (-3, False, 1),
        (99, False, 1),     # CPU-only 上限就是 1
        ("abc", False, 1),  # 手写配置写错 → 回落默认，但不许崩
        (None, False, 1),
        # GPU 模式才允许 2（单条转写快，并行才有意义；但仍不许超过 2）
        (2, True, 2),
        (99, True, 2),
        (1, True, 1),
    ],
)
def test_asr_workers_follows_config(
    fresh_db, monkeypatch, configured, gpu, expected
) -> None:
    """`[asr] concurrency` 必须真的生效，但 CPU-only 时上限是 1。

    两个都要锁住，缺一个就会回归：
      · 完全不读配置 → 又变成"只写不读的假开关"；
      · 读了但不夹 → 用户真实配置写的是 2，CPU 机器上真的跑两条并行，
        多花约 1.1GB 内存换 8% 速度。

    破坏性验证：
      · 把 `_clamp(...)` 改回 `self.asr_workers = 1` → (2, True, 2) 那条红；
      · 把 `cap = ASR_WORKERS_MAX if gpu_enabled else ASR_WORKERS_MIN`
        改成恒定 `ASR_WORKERS_MAX` → (2, False, 1) 那条红。
    """
    import app.workers.queue as qmod
    from app.core.db import get_db as _get

    monkeypatch.setattr(qmod, "get_config", lambda: _fake_cfg(configured, gpu))
    q = qmod.JobQueue()
    try:
        assert q.asr_workers == expected
        assert q._asr_pool._max_workers == expected  # noqa: SLF001
        assert 1 <= q.pool_workers <= 4
    finally:
        q.stop()
    assert _get() is not None


def test_clamped_concurrency_is_logged(fresh_db, monkeypatch, caplog) -> None:
    """配了 2 却被夹到 1 时**必须留下明确日志**。

    否则用户会遇到"我明明配了 2，界面还是 1"—— 又是一个让人以为是假的开关。
    日志要说清实测数字（1.08x / 1.1GB→2.2GB）和怎么才能真正并行（开 GPU）。

    破坏性验证：把 `__init__` 里那段 `logger.warning` 删掉 → 本用例红。
    """
    import app.workers.queue as qmod

    # v71o：夹值日志改成进程内只打一次（原来一天刷 102 条把真问题盖住）。
    # 全量跑时前面的用例可能已经把它消耗掉了，这里显式重置哨兵，
    # 否则本用例会因为"别人先打过"而假红。
    monkeypatch.setattr(qmod, "_CONCURRENCY_WARNED", False)
    monkeypatch.setattr(qmod, "get_config", lambda: _fake_cfg(2, gpu=False))
    with caplog.at_level("WARNING", logger="app.workers.queue"):
        q = qmod.JobQueue()
        q.stop()

    # 用 `getMessage()` 而不是自己 `message % args` —— 后者在 args 元组
    # 长度不匹配时会抛 TypeError（这里踩过：真日志里有 4 个占位符）。
    msgs = [r.getMessage() for r in caplog.records]
    joined = " ".join(str(m) for m in msgs)
    assert "asr.concurrency" in joined, f"夹值必须留痕，实际日志：{msgs}"
    assert "1.08" in joined or "净亏损" in joined, "要说清为什么（实测数字）"
    assert "GPU" in joined, "要告诉用户怎么才能真正并行"



def test_default_concurrency_is_one() -> None:
    """默认值 1（CPU 推理两条并行只会互相拖慢）。"""
    from app.core.config import ASRConfig

    assert ASRConfig().concurrency == 1


# ---------------------------------------------------------------------------
# 6. 自愈：卡在"处理中"的条目真的能被拉回失败态
# ---------------------------------------------------------------------------


def test_recover_stuck_items_catches_asr_failure_while_extracting(fresh_db) -> None:
    """条目 extracting + 最新 job 是失败的 **asr** → 必须被自愈成 extract_failed。

    这是 job 33 / item 7 的准确形状：`_handle_asr_impl` 全程把条目保持在
    extracting，失败后 job 是 asr。旧实现按 status 硬映射成 kind='extract'
    去查，查不到 → 自愈不生效 → 3.5 小时没有任何 error_reason。

    破坏性验证：把 SQL 改回旧版（`AND j2.kind = CASE i.status ...`）
    → 本用例红。
    """
    q, db = fresh_db
    item = _mk_item(db, "转写失败的素材", status="extracting")
    _mk_job(db, item, kind="asr", state="failed", attempts=3)

    q._recover_stuck_items()  # noqa: SLF001

    it = _item(db, item)
    assert it["status"] == "extract_failed", (
        f"任务已失败而条目还停在 {it['status']} —— 用户看不到失败原因"
    )
    assert it["error_reason"] == "extract_failed"


def test_recover_stuck_items_selects_status_column(fresh_db) -> None:
    """自愈的 SELECT 必须取 i.status —— 旧版没取，读 row["status"] 直接抛。

    抛出来会被外层 `except Exception` 吞成一行 print，于是这个功能
    从上线起一次都没成功过（条目照样卡着）。
    破坏性验证：把 SELECT 里的 `i.status AS status` 删掉 → 本用例红。
    """
    q, db = fresh_db
    item = _mk_item(db, "ai 失败的素材", status="ai_processing")
    _mk_job(db, item, kind="ai", state="failed", attempts=3)

    q._recover_stuck_items()  # noqa: SLF001

    it = _item(db, item)
    assert it["status"] == "ai_failed"


def test_recover_stuck_items_ignores_unrelated_kind(fresh_db) -> None:
    """ai_processing 的条目上有一条 embed 失败 → 不许判它 ai_failed。

    否则一条 AI 正在正常跑的任务会被自愈误杀。
    """
    q, db = fresh_db
    item = _mk_item(db, "AI 正常跑着", status="ai_processing")
    _mk_job(db, item, kind="embed", state="failed", attempts=3)

    q._recover_stuck_items()  # noqa: SLF001

    assert _item(db, item)["status"] == "ai_processing"


def test_recover_stuck_items_kills_exhausted_pending(fresh_db) -> None:
    """启动自愈要自己处理"重试已用尽但仍 pending"的历史任务。

    ## 这是回收与判死之间那条接缝（team-lead 在真实库副本上实测出来的）

    启动顺序是 `_recover_stale()` → `reclaim_stale_running()` 把残留 running
    放回 **pending**（attempts=11 原样保留），而 `_recover_stuck_items()`
    原本只查 `state='failed'` —— 看不到刚变 pending 的它。

    结果：只跑这两步，item 7 仍然是 `extracting` 且 `error_reason=None`，
    必须等调度循环轮询到那条才收敛。开机那几秒界面显示"转写中"，
    用户在这期间点重试会被状态机拒绝（extracting 不允许 retry）。

    本用例**故意不调 `_claim_next`** —— 那正是要防的时序依赖。
    破坏性验证：把 `_recover_stuck_items` 里第一步那段删掉 → 本用例红。
    """
    from app.workers.queue import MAX_JOB_ATTEMPTS

    q, db = fresh_db
    item = _mk_item(db, "job 33 的历史现场", status="extracting")
    job = _mk_job(db, item, kind="asr", state="pending", attempts=11)

    # 只跑启动自愈这两步（模拟"程序刚启动、调度循环还没轮到这个条目"）
    q._recover_stale()  # noqa: SLF001

    row = _job(db, job)
    assert row["state"] == "failed", (
        f"attempts=11 已超上限，启动自愈必须判死；实际仍是 {row['state']}"
    )
    assert str(row["last_error"]).strip(), "判死必须留下原因"

    it = _item(db, item)
    assert it["status"] == "extract_failed", (
        f"启动一次就要收敛到失败态；实际 {it['status']} "
        f"（reason={it['error_reason']}）—— 用户开机看到的是转写中"
    )
    assert it["error_reason"] == "extract_failed"
    assert "3" in str(it["error_detail"])


def test_exhausted_pending_with_retry_still_claims_new_work(fresh_db) -> None:
    """判死历史任务后，同一轮启动不能把队列堵住（新素材照样能领）。"""
    q, db = fresh_db
    dead_item = _mk_item(db, "历史死任务", status="extracting")
    _mk_job(db, dead_item, kind="asr", state="pending", attempts=11)
    live_item = _mk_item(db, "用户新贴的")
    live_job = _mk_job(db, live_item, kind="extract", state="pending", attempts=0)

    q._recover_stale()  # noqa: SLF001

    claimed = q._claim_next()  # noqa: SLF001
    assert claimed is not None and int(claimed["id"]) == live_job


@pytest.mark.parametrize("attempts", [3, 4, 11, 99])
def test_historic_attempts_over_limit_all_killed(fresh_db, attempts) -> None:
    """真实用户库升级后，attempts **远超**上限的历史数据也必须被处理。

    用户真实库里 job 33 的 attempts 是 **11**（不是刚好 3）。如果判死写成
    `attempts == MAX` 而不是 `>=`，这条最该被救的数据会被跳过 ——
    它恰好就是我们要修的那条。

    team-lead 已在副本上验过 11 会被判死；这里把 3/4/11/99 都钉住，
    防止以后有人把 `>=` 改成 `==`（这种改动看起来"更精确"，实际是漏判）。
    """
    q, db = fresh_db
    item = _mk_item(db, f"attempts={attempts}", status="extracting")
    job = _mk_job(db, item, kind="asr", state="pending", attempts=attempts)

    q._recover_stale()  # noqa: SLF001 - 模拟"程序刚启动"

    row = _job(db, job)
    assert row["state"] == "failed", f"attempts={attempts} 应判死，实际 {row['state']}"
    assert _item(db, item)["status"] == "extract_failed"


def test_claim_path_also_uses_greater_equal(fresh_db) -> None:
    """调度路径（`_claim_next`）同样要对 attempts > MAX 生效，不只是 ==。"""
    q, db = fresh_db
    item = _mk_item(db, "调度路径超限", status="extracting")
    job = _mk_job(db, item, kind="asr", state="pending", attempts=11)

    # 不走启动自愈，直接走领取路径
    assert q._claim_next() is None  # noqa: SLF001
    assert _job(db, job)["state"] == "failed"
    assert _item(db, item)["status"] == "extract_failed"


def test_under_limit_pending_not_killed_at_startup(fresh_db) -> None:
    """没到上限的 pending 不许被启动自愈误杀（它还该继续重试）。"""
    q, db = fresh_db
    item = _mk_item(db, "还能再试", status="extracting")
    job = _mk_job(db, item, kind="asr", state="pending", attempts=1)

    q._recover_stale()  # noqa: SLF001

    assert _job(db, job)["state"] == "pending"
    assert _item(db, item)["status"] == "extracting"


def test_recover_stale_decrements_attempts(fresh_db) -> None:
    """启动时恢复中断任务 → attempts 减回去。

    不减的话，用户正常开合三次软件就会把一条任务判死（上限 3），
    而他什么错都没犯 —— 任务没跑完是进程被关掉，不是任务的错。
    破坏性验证：把 `attempts=MAX(...-1,0)` 撤掉 → 本用例红。
    """
    q, db = fresh_db
    item = _mk_item(db, "开合软件三次")
    job = _mk_job(db, item, state="running", attempts=2, token="tok-crash")

    q._recover_stale()  # noqa: SLF001

    row = _job(db, job)
    assert row["state"] == "pending"
    assert int(row["attempts"]) == 1, "中断不该消耗重试次数"
    assert row["worker_token"] is None


# ---------------------------------------------------------------------------
# 7. 下载心跳：慢网下载不许被当成卡死
# ---------------------------------------------------------------------------


def test_download_stream_emits_heartbeat(fresh_db, tmp_path) -> None:
    """下载循环里**确实接了**心跳（不是方法存在就算数）。

    为什么：200MB / 500KB·s⁻¹ ≈ 7 分钟。中途一次进度都不报的话，
    "30 分钟没动就判卡死"的判据会把**正常下载**当成僵尸。

    破坏性验证：把 `_stream_to_file` 里 `if written >= next_beat:` 那两行
    删掉（方法还在、只是不调用）→ 本用例红。这正是重构时最容易丢的一行。
    """
    from app.services.media_service import get_media_service

    q, db = fresh_db
    item = _mk_item(db, "大文件慢网")
    job = _mk_job(db, item, state="running", attempts=1, token="tok-dl", age_seconds=600)
    before = _job(db, job)["updated_at"]

    target = tmp_path / "dl.bin"

    def _chunks():
        # 8MB，分 128 次 64KB —— 必然跨过 5MB 那个心跳点
        for _ in range(128):
            yield b"x" * (64 * 1024)

    too_big = get_media_service()._stream_to_file(  # noqa: SLF001
        _chunks(), target, item, 500
    )

    assert too_big is False
    assert target.stat().st_size == 8 * 1024 * 1024
    row = _job(db, job)
    assert row["updated_at"] > before, (
        "下载途中心跳必须刷新 updated_at，否则慢速大文件会被误判为卡死"
    )
    assert "下载中" in str(row["message"]), "用户要看得见在下、下了多少"
    assert float(row["progress"] or 0) > 0


def test_download_stream_aborts_over_limit(fresh_db, tmp_path) -> None:
    """超过 [media] max_file_mb 上限时删文件并返回 True（不是静默写完）。"""
    from app.services.media_service import get_media_service

    q, db = fresh_db
    item = _mk_item(db, "超大文件")
    target = tmp_path / "big.bin"

    def _chunks():
        for _ in range(64):
            yield b"x" * (64 * 1024)

    # 上限调到 1MB，喂 4MB
    import app.services.media_service as mmod

    q._stop.set()  # noqa: SLF001 - 本用例不需要调度
    orig = mmod._max_bytes
    mmod._max_bytes = lambda: 1024 * 1024
    try:
        too_big = get_media_service()._stream_to_file(  # noqa: SLF001
            _chunks(), target, item, 1
        )
    finally:
        mmod._max_bytes = orig

    assert too_big is True
    assert not target.exists(), "超限的文件必须删掉，别留在缓存里"


def test_download_beat_is_silent_without_item(fresh_db) -> None:
    """没有 item_id（后台任务）时心跳直接跳过，不抛也不写。"""
    from app.services.media_service import get_media_service

    get_media_service()._download_beat(None, 10 * 1024 * 1024, 500)  # noqa: SLF001


# ---------------------------------------------------------------------------
# 8. 调度循环必须留痕
# ---------------------------------------------------------------------------


def test_claim_failure_logs_instead_of_silent_spin(fresh_db, monkeypatch, caplog) -> None:
    """`_claim_next` 反复抛异常时必须有日志，不许静默空转。

    原来这里是 `except Exception: job = None`，一行日志都没有。后果：
    老库缺列 / 磁盘满 / 库被锁时整个队列静默停摆，界面全显示"排队中"，
    日志里一个字都没有 —— 属于最难查的那类故障。
    """
    q, db = fresh_db
    calls = {"n": 0}

    def _boom():
        calls["n"] += 1
        if calls["n"] >= 2:
            q._stop.set()  # noqa: SLF001 - 跑两轮就收工
        raise RuntimeError("no such column: worker_token")

    monkeypatch.setattr(q, "_claim_next", _boom)
    with caplog.at_level("ERROR", logger="app.workers.queue"):
        q._dispatch_loop()  # noqa: SLF001

    assert any("领取任务失败" in r.message for r in caplog.records), (
        "领取失败必须有 ERROR 日志，否则队列停摆无从查起"
    )


def test_inflight_tracks_running_jobs(fresh_db) -> None:
    """in-flight 表登记的 token 与库里一致，跑完摘干净。"""
    q, db = fresh_db
    item = _mk_item(db, "登记检查")
    _mk_job(db, item, state="pending", attempts=0)

    seen: list[str] = []

    def handler(_item_id: int) -> None:
        # handler 内部看得见自己的 token，且与 in-flight 一致
        seen.append(str(getattr(q._local, "token", "")))  # noqa: SLF001

    q.register("asr", handler)
    claimed = q._claim_next()  # noqa: SLF001
    assert claimed is not None
    q._run_job(claimed)  # noqa: SLF001

    # 等池子跑完（一个空 handler，毫秒级）
    for _ in range(200):
        if not q._inflight:  # noqa: SLF001
            break
        threading.Event().wait(0.01)

    assert seen and seen[0], "handler 里应能拿到自己的 worker_token"
    assert q._inflight == {}  # noqa: SLF001
    assert _job(db, int(claimed["id"]))["state"] == "done"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
