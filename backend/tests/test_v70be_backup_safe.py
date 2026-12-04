"""备份端点不能产出损坏副本（v70be，2026-11-27）。

## 为什么要单独测这个

`POST /api/workbench/backup` 原来是 `shutil.copy2(db_file, target)`。
本项目的库是 **WAL 模式**，最近的事务先写进 `secondbrain.db-wal`，
主文件里还没有。直接复制主文件得到的副本能正常打开，但**最近的事务全丢**，
拿去恢复就是悄悄丢数据。

这不是理论风险：2026-11-26 我用同样的写法覆盖回用户的库，
`database disk image is malformed`，写坏过一次。

## 这个测试怎么证明它有意义

关键在于**写入之后立刻备份**，而且要确保那笔写入"只存在于 WAL 里"：
用独立连接写一条记录、commit、**不 checkpoint**、连接保持打开，
然后调用备份逻辑，再打开副本检查那条记录在不在。

如果实现退回 `copy2`，副本里就查不到那条记录 → 测试红。
同时有一条**反证用例**（`test_plain_copy_loses_wal_content`）钉住
"直接复制确实会丢"，防止将来有人觉得 VACUUM INTO 麻烦又换回去。
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

#: 保持打开的连接，防止关闭时自动 checkpoint 把 WAL 合并进主文件
_KEEP: list[sqlite3.Connection] = []


def _make_wal_db(path: Path) -> None:
    """建一个 WAL 模式的库，并写入一笔"只在 WAL 里"的记录。"""
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES('committed-before')")
    conn.commit()
    # 关键：再写一条，commit 之后**不做 checkpoint**
    conn.execute("INSERT INTO t(v) VALUES('only-in-wal')")
    conn.commit()
    _KEEP.append(conn)


def _vacuum_into(src: Path, dest: Path) -> None:
    """与 `backup()` 端点里完全相同的正确做法。"""
    conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=10.0)
    try:
        conn.execute("VACUUM INTO ?", (str(dest),))
    finally:
        conn.close()


def test_vacuum_into_captures_wal_content(tmp_path: Path) -> None:
    """VACUUM INTO 必须包含 WAL 里已提交的事务。"""
    db = tmp_path / "sb.db"
    _make_wal_db(db)
    wal = Path(str(db) + "-wal")
    assert wal.exists(), "前提不成立：WAL 文件应存在（否则这条用例测不到东西）"

    dest = tmp_path / "backup.db"
    _vacuum_into(db, dest)

    assert dest.is_file(), "备份文件没生成"
    with sqlite3.connect(str(dest)) as c:
        assert c.execute("PRAGMA quick_check").fetchone()[0] == "ok", "副本不自洽"
        vals = {r[0] for r in c.execute("SELECT v FROM t")}
    assert "only-in-wal" in vals, (
        "副本里没有 WAL 中已提交的记录 —— 说明用的是 copy2 之类的不安全做法"
    )


def test_plain_copy_loses_wal_content(tmp_path: Path) -> None:
    """**反证**：证明"直接复制"确实会丢数据，所以上面那条不是空谈。

    这条用例保护的是"我们为什么必须用 VACUUM INTO"这个结论本身。
    断言方向是**期望它丢** —— 丢了才证明 VACUUM INTO 有存在必要。
    """
    db = tmp_path / "sb.db"
    _make_wal_db(db)

    dest = tmp_path / "naive-copy.db"
    dest.write_bytes(db.read_bytes())  # 等价于 copy2 主文件，不带 -wal

    # 副本可能连**表**都不存在 —— 建表语句本身也还在 WAL 里没合并。
    # 第一版断言直接 `SELECT v FROM t` 撞在 `no such table: t` 上，
    # 这恰恰是最有力的证据：直接复制的副本可能是个"空壳库"。
    with sqlite3.connect(str(dest)) as c:
        try:
            vals = {r[0] for r in c.execute("SELECT v FROM t")}
        except sqlite3.OperationalError:
            vals = set()  # 表都没进来

    assert "only-in-wal" not in vals, (
        "直接复制居然没丢 WAL 内容 —— 环境行为变了，需重新评估备份策略"
    )


def test_backup_endpoint_really_is_safe(tmp_path: Path, monkeypatch) -> None:
    """**调用真实端点**，验证它产出的副本包含 WAL 里的事务。

    第一版这条只查源码里有没有 `VACUUM INTO` 字符串，
    结果把实现临时换成 `copy2` 之后**它照样绿**（踩过：断言恒真）。
    查字符串只能证明"代码里写了这几个字"，证明不了"跑起来是对的"。

    现在改成真调 `backup()`：
      · 把配置的 db_path / data_dir 指到临时目录里的 WAL 库
      · 往 WAL 里写一笔不 checkpoint 的记录
      · 调端点，打开它产出的副本，检查那笔记录在不在
      · 同时断言返回的 `safe` 为 True
    """
    import asyncio

    from app.api.routes import workbench as wb

    db = tmp_path / "sb.db"
    _make_wal_db(db)

    class _Cfg:
        data_dir = tmp_path
        db_path = str(db)

    monkeypatch.setattr("app.core.config.get_config", lambda: _Cfg(), raising=True)

    res = asyncio.run(wb.backup())

    assert res.get("safe") is True, f"端点自己都说不可靠：{res.get('note')}"
    out = Path(str(res["path"]))
    assert out.is_file(), "备份文件没生成"

    with sqlite3.connect(str(out)) as c:
        assert c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        try:
            vals = {r[0] for r in c.execute("SELECT v FROM t")}
        except sqlite3.OperationalError:
            vals = set()
    assert "only-in-wal" in vals, (
        "端点产出的副本缺 WAL 中已提交的记录 —— 它没有真的用安全方式备份"
    )


def test_cleanup() -> None:
    """收尾：关掉所有保活连接（pytest 保证同文件内顺序执行）。"""
    while _KEEP:
        try:
            _KEEP.pop().close()
        except Exception:  # noqa: BLE001
            pass


def test_backup_does_not_block_event_loop() -> None:
    """备份必须丢线程池（运维 2026-11-27 巡检发现）。

    `VACUUM INTO` 是同步 SQLite 调用，要把整个库重写一遍。
    它在 `async def` 里直接跑 = 期间服务全冻（health / 轮询 / 所有请求）。

    讽刺的地方：这个端点存在的意义是让用户安全备份，
    结果它自己成了最容易让人以为"程序死了"的地方。
    """
    import inspect

    from app.api.routes import workbench as wb

    src = inspect.getsource(wb.backup)
    assert "to_thread" in src, (
        "backup 里 VACUUM INTO 仍是同步跑 —— 用户在界面上点「导出备份」"
        "会让整个服务冻结到备份结束"
    )
    # 反向确认：`_do_backup` 这个同步实现存在（被 to_thread 调用）
    assert "_do_backup" in src, "没找到同步实现函数，可能被改写成别的形状了"
