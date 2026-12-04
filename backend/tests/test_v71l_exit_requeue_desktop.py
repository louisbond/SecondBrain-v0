"""桌面退出路径：`_shutdown` 必须真的把运行中任务退回队列（v71l，2026-11-30）。

## 为什么还要一条测试

`test_v71h_exit_requeue.py` 验的是 `JobQueue.stop()` 本身 —— 它是绿的，
而且**一直是绿的**。因为问题从来不在 `stop()` 里，而在于**它压根没被调用**：

    desktop._shutdown()
        → stop_backend(server)     # 只设 server.should_exit = True
        → os._exit(0)              # 立刻终止，lifespan 的 finally 永远不跑

于是 `queue.stop()` → `_requeue_running_on_exit()` 一次都没执行。
这种「清理代码写得很对，但没人调它」的缺陷，只测清理函数本身永远测不出来。

## 实测证据（本次修复依据）

- 2026-11-30 15:59:29 正常关窗口退出后，`jobs` id=44 的 asr 任务停在 `running`
- 全量 55k 行日志里没有任何一条「退出时把 N 个运行中任务退回队列」

## 这条测试怎么避免假绿

不能只调 `requeue_running_jobs()` 就说通过 —— 那是被测函数自己。
这里顺带断言：`_shutdown` 的源码里 `os._exit` 必须出现在
`requeue_running_jobs` **之后**，且 `stop_backend` 必须带 timeout。
顺序错了就意味着"又变回先硬退"。
"""

from __future__ import annotations

import importlib
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


@pytest.fixture()
def fresh_db():  # noqa: ANN201
    """隔离库 + 重置单例（与 test_v71h 同一套写法，本文件自包含）。"""
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71l-"))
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
    def _run(conn: sqlite3.Connection) -> tuple[int, int]:
        cur = conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('extracting','退出测试','u1','web','',"
            "'x','2026-11-30T15:59:00')"
        )
        iid = int(cur.lastrowid or 0)
        cur2 = conn.execute(
            "INSERT INTO jobs(item_id,kind,state,progress,priority,attempts,"
            "created_at,updated_at,message,worker_token) "
            "VALUES(?,?,'running',0.74,5,1,'2026-11-30T15:59:00',"
            "'2026-11-30T15:59:00','写入笔记…','tok-1')",
            (iid, "asr"),
        )
        return iid, int(cur2.lastrowid or 0)

    return db.write(_run)


def test_requeue_running_jobs_works(fresh_db) -> None:  # noqa: ANN001
    """兜底函数本身要能把 running 退回 pending。"""
    db = fresh_db
    _iid, jid = _seed_running_job(db)

    from app.desktop import requeue_running_jobs

    n = requeue_running_jobs()
    assert n == 1, f"应退回 1 条，实际 {n}"

    row = db.query_one("SELECT state, attempts, message, worker_token FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert row["state"] == "pending", f"仍是 {row['state']} —— 重启后要等 30 分钟才自愈"
    assert int(row["attempts"]) == 0, "attempts 没减回去（这是进程的错，不是任务的错）"
    assert not row["worker_token"], "worker_token 没清空"
    assert "退回队列" in str(row["message"] or "")


def test_requeue_is_idempotent(fresh_db) -> None:  # noqa: ANN001
    """退出路径可能被调两次（lifespan 一次 + 兜底一次），不能减成负数。"""
    db = fresh_db
    _iid, jid = _seed_running_job(db)

    from app.desktop import requeue_running_jobs

    assert requeue_running_jobs() == 1
    assert requeue_running_jobs() == 0, "第二次不该再有 running 需要处理"

    row = db.query_one("SELECT attempts FROM jobs WHERE id=?", (jid,))
    assert row is not None
    assert int(row["attempts"]) == 0, f"attempts 被重复递减成 {row['attempts']}"


def test_requeue_ignores_non_running(fresh_db) -> None:  # noqa: ANN001
    """只动 running，排队中的 attempts 不能被动。"""
    db = fresh_db

    def _run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('queued','排队中','u2','web','',"
            "'x','2026-11-30T15:00:00')"
        )
        conn.execute(
            "INSERT INTO jobs(item_id,kind,state,priority,attempts,created_at,"
            "updated_at) VALUES(1,'asr','pending',5,2,'2026-11-30T15:00:00',"
            "'2026-11-30T15:00:00')"
        )

    db.write(_run)

    from app.desktop import requeue_running_jobs

    assert requeue_running_jobs() == 0

    row = db.query_one("SELECT state, attempts FROM jobs WHERE kind='asr'")
    assert row is not None
    assert row["state"] == "pending"
    assert int(row["attempts"]) == 2, "pending 任务的 attempts 被误减了"


def test_shutdown_order_exit_after_requeue() -> None:
    """**结构性断言**：`_shutdown` 里 `os._exit` 必须在退回之后。

    这是本缺陷的灵魂 —— 清理函数再正确，只要 `os._exit` 抢在前面就是白写。
    只看函数体顺序，不需要真起服务。
    （真起 uvicorn 再 os._exit 会杀掉 pytest 进程，测不了。）
    """
    src = (BACKEND_DIR / "app" / "desktop.py").read_text(encoding="utf-8")
    m = re.search(r"def _shutdown\(.*?\n(?=    try:)", src, re.S)
    assert m, "没找到 _shutdown 函数体"
    raw = m.group(0)

    # 只留可执行行：docstring 里也写着 "os._exit"，不排除它就会假红
    # （第一版就是这么红的：i_exit 命中注释里的 138，i_requeue 是 807）。
    lines = raw.splitlines()
    code_lines: list[str] = []
    in_doc = False
    for line in lines:
        stripped = line.strip()
        # 三引号开合都在同一行（"""..."""）的整行跳过
        if stripped.count('"""') >= 2:
            continue
        if stripped.startswith('"""') or stripped.startswith("'''"):
            in_doc = not in_doc
            continue
        if in_doc:
            continue
        if stripped.startswith("#"):
            continue
        code_lines.append(line)
    body = "\n".join(code_lines)

    i_requeue = body.find("requeue_running_jobs")
    i_exit = body.find("os._exit")
    assert i_requeue != -1, "_shutdown 的代码里没有调 requeue_running_jobs —— 又变回硬退了"
    assert i_exit != -1, "_shutdown 的代码里没有 os._exit"
    assert i_requeue < i_exit, (
        "os._exit 出现在退回队列之前 —— 这正是丢进度的原始缺陷"
    )


def test_stop_backend_waits() -> None:
    """`stop_backend` 必须 join 后端线程，而不是设个标志就走。"""
    src = (BACKEND_DIR / "app" / "desktop.py").read_text(encoding="utf-8")
    m = re.search(r"def stop_backend\(.*?\n(?=\ndef |\n@)", src, re.S)
    assert m, "没找到 stop_backend"
    body = m.group(0)
    assert "join(" in body, "stop_backend 没有 join 后端线程，lifespan 收尾会被抢掉"
    assert "timeout" in body, "stop_backend 的 join 没有超时，可能永久卡住"


def test_shutdown_flushes_logs_before_exit() -> None:
    """`os._exit` 之前必须 flush 日志（v71p，上机实测发现）。

    ## 这个 bug 是怎么发现的

    打包部署后关窗口，`app.log` 停在最后一条 HTTP 请求上，
    `_shutdown` 里那三行 `logger.info`（"后端已正常收尾" /
    "退出时没有运行中的任务需要退回"）**一条都没落盘**。

    一开始我以为是退出逻辑没执行 —— 实际执行了，只是日志丢了：
    `RotatingFileHandler` 默认不带 autoflush，`os._exit(0)` 直接丢弃缓冲区。

    **"代码是对的但日志丢了" 和 "代码根本没跑" 在现象上完全一样**，
    这条测试就是防止再被这个假象骗一轮。

    破坏性验证：删掉 `_shutdown` 里的 flush 循环 → 本用例红。
    """
    src = (BACKEND_DIR / "app" / "desktop.py").read_text(encoding="utf-8")
    m = re.search(r"def _shutdown\(.*?\n(?=    try:)", src, re.S)
    assert m, "没找到 _shutdown"
    raw = m.group(0)

    # 剥掉 docstring 和注释 —— 里面也写着 `os._exit`，
    # 不排除就会假红/假绿（同一份文件里已经踩过一次）。
    code_lines: list[str] = []
    in_doc = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.count('"""') >= 2:
            continue
        if stripped.startswith('"""') or stripped.startswith("'''"):
            in_doc = not in_doc
            continue
        if in_doc or stripped.startswith("#"):
            continue
        code_lines.append(line)
    body = "\n".join(code_lines)

    i_flush = body.find(".flush()")
    i_exit = body.find("os._exit")
    assert i_flush != -1, (
        "_shutdown 里没有 flush 日志 —— os._exit 会把缓冲区里的日志全丢掉，"
        "退出流程执行了也看不出来"
    )
    assert i_exit != -1, "_shutdown 的代码里没有 os._exit"
    assert i_flush < i_exit, "flush 出现在 os._exit 之后 —— 那时进程已经没了，等于没写"
