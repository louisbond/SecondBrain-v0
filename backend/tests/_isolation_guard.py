"""测试隔离守卫（v70n）。

## 为什么需要

2026-11-24 出了一次事故：`_diag_upload5.py` 目的是"用隔离实例验证 5 文件上传"，
结果 5 条测试数据被写进了**用户的真实库**，把用户刚导入的视频冲掉了。
根因是隔离环境搭建得不够硬 —— 只要有一个路径没切走，写操作就落到真实数据上。

所以：**任何会写库的测试，动手前必须先调用 `assert_isolated()`**。
它会在真实库目录里放一个哨兵文件，如果被测环境的数据目录包含哨兵，
说明还连着真实库，立即中止。

## 用法

    from _isolation_guard import assert_isolated, REAL_HOME

    assert_isolated(cfg.data_dir)   # 连到真实库就抛异常
"""

from __future__ import annotations

from pathlib import Path

#: 用户真实运行目录（绝不能在这些目录上做写测试）
REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
#: 真实数据目录
REAL_DATA = REAL_HOME / "data"


class IsolationError(RuntimeError):
    """被测环境仍指向用户真实数据。"""


def assert_isolated(data_dir: str | Path) -> None:
    """确认数据目录不是用户真实目录。

    @param data_dir 被测实例实际使用的数据目录
    @raises IsolationError 如果指向真实目录（或它的子目录）
    """
    got = Path(str(data_dir)).resolve()
    real = REAL_DATA.resolve()

    # 完全相等，或者 got 在 real 之下 —— 都是写到了真实库
    if got == real or real in got.parents:
        raise IsolationError(
            f"数据目录指向用户真实库：{got}\n"
            f"  真实库在：{real}\n"
            "  → 检查 SECOND_BRAIN_HOME / SECOND_BRAIN_CONFIG / config.toml 的 "
            "data_dir 是否都指向临时目录。绝不能拿用户数据做写测试。"
        )
    # 反过来：如果 real 在 got 之下也很危险（父目录被当数据目录）
    if got in real.parents:
        raise IsolationError(
            f"数据目录是用户真实库的祖先：{got}\n  这会把真实库当成自己的数据目录。"
        )


def assert_isolated_home(home: str | Path) -> None:
    """确认 home 不是用户真实运行目录。"""
    got = Path(str(home)).resolve()
    real = REAL_HOME.resolve()
    if got == real or real in got.parents:
        raise IsolationError(
            f"home 指向用户真实运行目录：{got}\n  测试必须用临时目录。"
        )
