"""同一个库不能被两个实例同时写（v71b，2026-11-27 事故后加）。

## 事故

`run.py` 的单实例守卫条件是 `frozen_early and not args.no_browser and ...`
—— **`--no-browser` 完全绕过它**。设计本意是"让自动化能并行开多个实例"，
但没区分"用隔离临时库"和"用用户的真实库"。

当晚：用户双击的实例 + 两个 `--no-browser` 测试实例（其中一个漏了
环境变量落到真实库）同时写同一个 SQLite。SQLite 允许多进程写
（WAL + busy_timeout 重试），所以**不报错**，但表现为：

  · 41 秒的操作延迟
  · md 被别的进程改回去
  · 已修好的条目反复复活

没有异常、没有报错，只有"改了又变回去" —— 最难查的一类故障。

## 判据为什么是库路径而不是进程总数

同时开两个实例读**不同**的库是合理需求（验收时就这么干）。
必须独占的只是**同一个库**。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.single_instance import SingleInstance, db_mutex_name  # noqa: E402


def test_same_db_path_yields_same_mutex() -> None:
    """同一个库路径 → 同一个互斥量名（否则锁形同虚设）。"""
    p = "D:/data/secondbrain.db"
    assert db_mutex_name(p) == db_mutex_name(p)


def test_different_db_paths_yield_different_mutexes() -> None:
    """不同库路径 → 不同互斥量（不同库可以并行，这是合理需求）。"""
    a = db_mutex_name("D:/data/a.db")
    b = db_mutex_name("D:/data/b.db")
    assert a != b


def test_second_instance_on_same_db_is_rejected() -> None:
    """**核心断言**：同一个库，第二个实例拿不到锁。

    这条直接对应事故场景 —— 事故发生时它是绿的（因为没有这道锁）。
    """
    name = db_mutex_name("D:/tmp/v71b-lock-test.db")

    first = SingleInstance(name)
    assert first.acquire() is True, "第一个实例应该拿到锁"
    try:
        second = SingleInstance(name)
        assert second.acquire() is False, (
            "同一个库的第二个实例拿到了锁 —— 会出现两个 writer 互相覆盖状态"
        )
    finally:
        first.release()


def test_lock_released_allows_next_instance() -> None:
    """释放之后别人能拿到（否则退出一次就再也起不来）。"""
    name = db_mutex_name("D:/tmp/v71b-lock-release.db")

    first = SingleInstance(name)
    assert first.acquire() is True
    first.release()

    second = SingleInstance(name)
    assert second.acquire() is True, "上一个实例已释放，新实例应该能启动"
    second.release()


def test_run_py_has_db_level_guard() -> None:
    """run.py 必须真的用了这道锁（防止有人后来把这段删掉）。"""
    src = (BACKEND_DIR / "run.py").read_text(encoding="utf-8")
    assert "db_mutex_name" in src, "run.py 没有按库路径加锁"
    assert "db_guard.acquire()" in src, "run.py 没有调用 acquire"
    # 关键：这段必须在 no_browser 条件**之外**（否则又绕过）。
    #
    # 判据不看"最近的 if"（缩进分析太脆弱，我第一版就写错了）：
    # 改成看**缩进级别**。`db_guard = SingleInstance` 必须是 4 空格缩进
    # （顶层语句），如果它被塞进 `if ...:` 分支，缩进会是 8。
    lines = src.splitlines()
    idx = next(
        (n for n, ln in enumerate(lines) if "db_guard = SingleInstance" in ln), None
    )
    assert idx is not None, "找不到 db_guard 赋值"
    line = lines[idx]
    indent = len(line) - len(line.lstrip())
    assert indent == 4, (
        f"db_guard 缩进是 {indent} 空格（应为 4 = 顶层语句）。"
        f"被写进分支里就会被 --no-browser 绕过，正是事故成因：{line!r}"
    )
    # 再确认它出现在 no_browser 守卫**之后**（顺序也对）
    nb = src.find("not args.no_browser")
    assert nb >= 0 and nb < src.find("db_guard = SingleInstance"), (
        "库级锁应该在 no_browser 守卫之后独立执行，不能挂在它的分支里"
    )
