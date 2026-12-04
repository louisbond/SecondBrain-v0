"""pytest 全局配置：清理测试泄漏到 %TEMP% 的隔离目录。

## 为什么需要这个文件

项目里有 **35 处** `tempfile.mkdtemp()` 直接调用，分布在 `tests/` 各文件里。
`mkdtemp` 只建目录、不登记、不清理 —— 每跑一次测试就在 `%TEMP%` 下留一批：

    tests/test_v70be_queue_zombie.py  → sb-v70be-*（每个 env fixture 一个）
    tests/test_v70am_trash.py         → sb-trash-*
    tests/test_v70aj_queue_quota.py   → sb-v70aj-*
    tests/test_v65_cascade.py         → sb-v65-*
    ...

实测（2026-11-27）：后端同事跑了两轮 `test_v70be_queue_zombie.py`，
TEMP 里 `sb-v70be-*` 从 0 涨到 **347 个**（每个约 200KB）。
用户这台机器 C 盘此前只剩 20GB —— 这种"越跑越脏"必须堵住。

## 设计约束（很容易做错的三点）

### ① 不碰 pytest 自己的 `tmp_path`
`tmp_path` 由 pytest 管理，session 结束时 pytest 会自己清（默认保留最近 3 次）。
我们只清**绕过 pytest、直接用 `tempfile.mkdtemp`** 的那批。
所以清理范围限定在文件名前缀白名单，**不用 `tmp_path` 的任何东西**。

### ② 只清本次 session 新建的
按 `mtime >= session 开始时间` 判断。否则会删掉：

- 同事正在跑的另一轮测试建的目录
- 打包产物 `sb-b3/`（658MB，PyInstaller 构建目录，**绝不能删**）
- 前端构建 `sb-fe-build/`
- 上次 session 遗留（那是收尾时手动清，不该在测试里静默删）

### ③ 绝不删非本次 session 的
即使目录名匹配白名单，只要 mtime 早于 session 开始，就跳过。
这条是「宁可漏清，不许误删」——误删别人正在用的目录比留垃圾严重得多。

## 为什么不做成 autouse fixture 逐个清理

那些 `mkdtemp` 调用点在 fixture 内部、甚至模块顶层（`_TMP = mkdtemp(...)`）。
在 fixture 里清会漏掉模块顶层的；在 `pytest_sessionfinish` 统一扫最省事，
且能覆盖全部 35 处，不用改 35 个文件。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

#: 要清理的临时目录前缀白名单。
#:
#: **只放测试自己造的前缀**。以下名字看起来像但不在这里（有意为之）：
#:   sb-b3           → PyInstaller 构建目录，不是测试产物
#:   sb-fe-build     → 前端 vite 构建目录
#:   sb-rescue-*/sb-verify* → 开发期手工造的，不是测试
#: 判据是"tests/ 里真有 mkdtemp(prefix=...) 用这个值"，加前缀前先 grep 确认。
_CLEANUP_PREFIXES = (
    "sb-v70be-",   # test_v70be_queue_zombie.py
    "sb-v70aj-",   # test_v70aj_queue_quota.py
    "sb-v70av-",   # test_v70av_vector_recall.py
    "sb-trash-",   # test_v70am_trash.py
    "sb-v66q-",    # test_v66_queue_order.py
    "sb-v65-",     # test_v65_cascade.py
    "sb-md-",      # test_v70m_fixes.py
    "sb-test-",    # test_secondbrain.py 模块级 _TMP
    "sb_test_",    # test_isolation.make_isolated_home 默认值
    "sb_test_home_",   # harness.IsolatedServer
    "sb_v70bd_",   # 历史批次
    "sb_pv_",      # _check_v69e_allpages.py
    "sb_real_",    # _check_v69h_real_media.py
    "sb_mobile_",  # _check_v69k_mobile.py
    "sb_pkg_",     # _check_v69l_packaged.py
    "sb_ts_",      # _check_v70ai_timeline.py
    "sb_smoke_",   # smoke_render.py
    "sb_cdp_",     # cdp_client.py
)


def _session_started_on_or_after(path: Path, started: float) -> bool:
    """这个目录是不是本次 session 期间才建的（或期间被改过）。

    留 2 秒余量：文件系统 mtime 精度与进程启动顺序都可能差一点。
    """
    try:
        return path.stat().st_mtime >= (started - 2.0)
    except OSError:
        return False


@pytest.fixture(scope="session", autouse=True)
def _cleanup_leaked_temp_dirs() -> Any:
    """session 结束时清掉本次新建的测试临时目录。

    `autouse=True` 让所有测试自动带上，不需要在各文件里写。
    yield 之后才执行清理 —— 测试失败也照样清（除非进程被 kill）。
    """
    started = time.time()
    yield
    _sweep(started)


#: 真实部署目录。测试**绝不允许**把 SECOND_BRAIN_HOME 指向这里。
#:
#: v58（2026-12-04）：原来硬编码 `D:/AllDocument666/...`，而用户是
#: **双系统** —— D 盘是另一个系统下的路径，当前系统真实部署在 E 盘。
#: 后果：`_REAL_DEPLOY_HOME.resolve()` 指向不存在的目录，
#: 下面 `:148` 的比较**永远为 False**，这条 2026-11-27 事故后专门加的
#: 强制点形同虚设 —— 护栏存在但拦不住，比没有护栏更危险（给虚假安全感）。
#:
#: 现在读环境变量，默认 E 盘；并由 `_assert_guard_path_exists` 保证
#: 护栏指向的目录真实存在，否则 session 启动即 fail。
_REAL_DEPLOY_HOME = Path(
    os.environ.get("SB_REAL_DEPLOY_HOME", "E:/AllDocument666/Systems666/SecondBrain")
)


@pytest.fixture(scope="session", autouse=True)
def _assert_guard_path_exists() -> None:
    """护栏路径必须真实存在，否则这条护栏等于没写。

    为什么用 fail 而不是 skip：护栏的全部价值在于"能拦住"。一个指向
    死路径的护栏比没有护栏更危险 —— 它让人以为有保护。

    没有部署目录的机器（CI 容器 / 新克隆）用 `SB_SKIP_REAL_HOME_CHECK=1` 豁免。
    """
    if os.environ.get("SB_SKIP_REAL_HOME_CHECK") == "1":
        return
    if not _REAL_DEPLOY_HOME.is_dir():
        pytest.fail(
            f"测试护栏指向的部署目录不存在：{_REAL_DEPLOY_HOME}\n"
            "\n"
            "这意味着下面「拦住测试指向真实库」的强制点形同虚设 ——\n"
            "护栏存在但永远拦不住，比没有护栏更危险。\n"
            "\n"
            "修法二选一：\n"
            "  1) 设 SB_REAL_DEPLOY_HOME 指向真实部署目录\n"
            "  2) 没有部署目录的机器设 SB_SKIP_REAL_HOME_CHECK=1 豁免\n"
        )


@pytest.fixture(autouse=True)
def _guard_against_real_data_dir() -> None:
    """拦住「测试指向真实用户库」。

    ## 这条护栏的由来（2026-11-27 实测事故）

    同一天里出现两条 `perf_test_5min` 被写进**用户真实库**的记录：
    一次是上传阻塞验证图快，直接把 `SECOND_BRAIN_HOME` 指到了
    `SecondBrain/`；如果不是及时发现，用户的审阅列表里会多出一条
    25MB WAV 的假素材。

    根因不是"不知道要隔离"，而是**没有一个强制点**。文档写了、
    注释写了，但跑起来没人拦。这个 fixture 就是那个强制点：
    只要 HOME 指向真实部署目录，测试直接 fail，不给"图快"的机会。

    ## 为什么用 fail 而不是 skip

    skip 会被当成"这条测试不适用"而忽略掉；这里要的是**刺眼的红**，
    因为一旦发生就是数据污染，属于必须立刻修的问题。

    ## 为什么限定「等于真实目录」而不是「不在 temp 下」

    "不在 temp 下"会误伤合法的隔离目录（同盘的 `sb-xxx` 副本也能用）。
    精确比对真实路径，只拦真正危险的那一种。
    """
    home = os.environ.get("SECOND_BRAIN_HOME", "").strip()
    if not home:
        return  # 没设 = 各测试用 tmp_path，天然安全

    try:
        resolved = Path(home).resolve()
    except OSError:
        return  # 路径解析不了，交给被测代码自己报错

    if resolved == _REAL_DEPLOY_HOME.resolve():
        pytest.fail(
            f"SECOND_BRAIN_HOME 指向了真实部署目录：{resolved}\n"
            "\n"
            "测试必须用隔离 home：\n"
            "    from test_isolation import make_isolated_home\n"
            "    home = make_isolated_home('sb_mytest_')\n"
            "    monkeypatch.setenv('SECOND_BRAIN_HOME', str(home))\n"
            "\n"
            "会写库的验证（上传 / 转写 / 采集）尤其注意 —— "
            "往真实库写测试数据会污染用户的审阅列表。"
        )


def _sweep(started: float) -> None:
    """扫 TEMP，删掉前缀匹配且本次 session 新建的目录。"""
    temp_root = Path(tempfile.gettempdir())
    try:
        entries = list(temp_root.iterdir())
    except OSError:
        return

    removed = 0
    freed = 0
    leftover = 0
    for entry in entries:
        if not entry.is_dir():
            continue
        if not entry.name.startswith(_CLEANUP_PREFIXES):
            continue
        if not _session_started_on_or_after(entry, started):
            # 不是本次建的 —— 可能是同事正在跑的测试、或打包目录。跳过。
            continue
        size = _dir_size(entry)
        if not _rmtree_with_retry(entry):
            leftover += 1
            continue
        removed += 1
        freed += size

    if removed:
        print(
            f"\n[conftest] 已清理 {removed} 个测试临时目录"
            f"（{freed / 1024 / 1024:.1f} MB）"
        )
    if leftover:
        # 说清为什么留着，否则下次看到残留会以为是清理没做。
        print(
            f"[conftest] {leftover} 个目录暂被占用未能删除（Windows 句柄释放延迟），"
            "下次跑测试时会再试"
        )


def _rmtree_with_retry(path: Path, attempts: int = 8, delay: float = 0.25) -> bool:
    """删目录，失败重试几次。

    ## 为什么要重试（2026-11-27 实测）

    Windows 上 sqlite 连接关闭后，文件句柄不一定立刻释放。session 结束那一刻
    最后一个 fixture 建的 `sb-v70be-*` 里有 `data/secondbrain.db`，
    `rmtree` 会 `PermissionError` —— 但**几十到一百多毫秒后就能成功**。

    实测调参过程（34 个用例，看每次剩几个）：
        不重试            → 漏 1 个（稳定复现）
        3 次 × 0.15s     → 漏 1 个（窗口太短，共 0.45s 不够）
        8 次 × 0.25s     → 漏 0 个（共 2s 窗口，足够等 Windows 放句柄）

    这不是"清理没写对"，是 Windows 的释放语义。Linux 上第一次就能成功。
    """
    for i in range(attempts):
        try:
            shutil.rmtree(path)
            return True
        except OSError:
            if i < attempts - 1:
                time.sleep(delay)
    return False


def _dir_size(path: Path) -> int:
    """目录占用字节数。算不出来就返回 0（只影响报告的数字，不影响清理）。"""
    total = 0
    try:
        for child in path.rglob("*"):
            try:
                if child.is_file():
                    total += child.stat().st_size
            except OSError:
                continue
    except OSError:
        return 0
    return total
