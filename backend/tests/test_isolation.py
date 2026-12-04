"""隔离测试的配置构造（v69l 抽出）。

## 为什么需要这个模块

真实 `config/config.toml` 里有**三类绝对路径**：

    path      = "D:/.../ChaoNaoKu"                    ← vault（笔记库）
    data_dir  = ""                                    ← 空 = 用 exe 同级默认
    db_path   = ""                                    ← 空 = 用 data_dir 下默认
    [ai.embedding] model_dir = "D:/.../data/models/bge-small-zh"
    [asr]          model_dir = "D:/.../data/models/faster-whisper-small"

隔离测试普遍只改了 `path` / `data_dir` / `db_path`，**漏掉了后两个 `model_dir`**。
后果（2026-11-22 实测踩到）：跑「嵌入模型下载」测试时，下载落到了
**真实运行目录** `SecondBrain/data/models/`，在用户机器上留下个空目录。
更糟的情况是下载到一半被取消、或覆盖了正在用的模型。

## 用法

    from test_isolation import make_isolated_home
    home = make_isolated_home("sb_mytest_")
    # home/config.toml 已把所有路径指向 home 内，可直接给服务用
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import tempfile
from pathlib import Path

#: 本进程造出来的隔离 home，进程退出时统一清掉。
#:
#: **为什么在模块里登记而不是只靠 conftest**：`make_isolated_home` 也被
#: `tests/_check_*.py` 这类脚本单独调用（不经过 pytest），那些场景没有
#: `conftest.py` 兜底。模块级 atexit 两者都覆盖。
#:
#: 实测（2026-11-27）：光 `test_v70be_queue_zombie.py` 跑两轮就在 %TEMP%
#: 留下 347 个 `sb-v70be-*`（每个约 200KB），用户 C 盘此前只剩 20GB。
#: 「每跑一次测试多一批」比一次留个大文件更难发现。
_TRACKED_HOMES: list[Path] = []


def _cleanup_tracked_homes() -> None:
    """进程退出时清掉自己造的隔离目录。失败不报错（被占用就留着）。"""
    for home in _TRACKED_HOMES:
        shutil.rmtree(home, ignore_errors=True)
    _TRACKED_HOMES.clear()


atexit.register(_cleanup_tracked_homes)

#: 真实部署目录（含 config.toml 与 secrets.json 的模板来源）
#:
#: v58（2026-12-04）：原来硬编码 `D:/AllDocument666/...`。用户是**双系统** ——
#: D 盘是另一个系统下的路径，当前系统真实部署在 E 盘。后果是
#: `make_isolated_home()` 里 `real_cfg.exists()` 恒为 False → `text = ""` →
#: 生成**空 config.toml**，8 个依赖它的测试在无配置下运行。
#: 现在读环境变量，默认 E 盘。
REAL_HOME = Path(
    os.environ.get("SB_REAL_DEPLOY_HOME", "E:/AllDocument666/Systems666/SecondBrain")
)

#: 仓库内的配置模板 —— 读不到真实 config 时的兜底。
#:
#: 为什么不用空串：空 config.toml 会让被测代码全部落到**默认路径**
#: （`PROJECT_ROOT/data` 等），那正是隔离要防的事。宁可少几个键，
#: 也不能给一份"什么都不配"的配置。
EXAMPLE_CFG = Path(__file__).resolve().parents[2] / "config" / "config.example.toml"

#: 配置里所有需要重定向到隔离目录的路径键。
#:
#: **新增任何带路径的配置项，都要加到这里** —— 漏一个就可能写进用户真实目录。
#: 顺序无关，正则按 `^key = "..."` 精确匹配行首，count=1 只改第一次出现。
PATH_KEYS = (
    "path",  # vault 根
    "data_dir",
    "db_path",
    "cache_dir",
    "model_dir",  # 注意：这个键出现两次（embedding / asr 各一次），用 sub_all
)


def rewrite_cfg(text: str, data_dir: str, vault_dir: str) -> str:
    """把真实 config.toml 文本里的**所有**路径重定向到给定目录。

    与 `make_isolated_home` 的区别：这个只处理文本，不建目录、不复制密钥，
    给"已经有 home 目录、只想改配置文本"的调用方用。

    **务必用这个而不是自己写 re.sub** —— 漏一个键就可能写进用户真实目录。
    `model_dir` 出现两次（embedding / asr），必须都改。
    """
    data_p = Path(data_dir)
    text = re.sub(r'(?m)^path\s*=\s*".*"', f'path = "{Path(vault_dir).as_posix()}"', text, count=1)
    text = re.sub(r'(?m)^data_dir\s*=\s*".*"', f'data_dir = "{data_p.as_posix()}"', text, count=1)
    text = re.sub(
        r'(?m)^db_path\s*=\s*".*"',
        f'db_path = "{(data_p / "secondbrain.db").as_posix()}"',
        text,
        count=1,
    )
    text = re.sub(
        r'(?m)^cache_dir\s*=\s*".*"',
        f'cache_dir = "{(data_p / "cache").as_posix()}"',
        text,
        count=1,
    )

    emb_dir = (data_p / "models" / "bge-small-zh").as_posix()
    asr_dir = (data_p / "models" / "faster-whisper-small").as_posix()
    seen = {"n": 0}

    def _repl(_m: re.Match[str]) -> str:
        seen["n"] += 1
        return f'model_dir = "{emb_dir if seen["n"] == 1 else asr_dir}"'

    return re.sub(r'(?m)^model_dir\s*=\s*".*"', _repl, text)


def make_isolated_home(prefix: str = "sb_test_") -> Path:
    """造一个完全隔离的运行目录，返回 home（内含 config.toml）。

    所有路径字段都指向 home 内部，**保证测试不碰真实 vault / data / models**。

    结构：
        <home>/config.toml
        <home>/secrets.json      （从真实目录复制，需要有 API key 才能测 AI 链）
        <home>/vault/            笔记库（A/B/C/D 四层都在这里）
        <home>/data/             数据库 / 缓存 / 模型
        <home>/data/models/      嵌入与转写模型
    """
    home = Path(tempfile.mkdtemp(prefix=prefix)).resolve()
    # 登记以便进程退出时清理（见文件顶部 `_TRACKED_HOMES` 的说明）。
    # 必须 mkdtemp 之后立刻登记：下面任何一步抛异常，atexit 都能兜住已建的目录。
    _TRACKED_HOMES.append(home)
    vault = home / "vault"
    data = home / "data"
    vault.mkdir(parents=True, exist_ok=True)
    (data / "models").mkdir(parents=True, exist_ok=True)
    (data / "cache").mkdir(parents=True, exist_ok=True)

    real_cfg = REAL_HOME / "config" / "config.toml"
    if real_cfg.exists():
        text = real_cfg.read_text(encoding="utf-8")
    elif EXAMPLE_CFG.is_file():
        # v58：读不到真实 config 时用仓库模板兜底，**不生成空配置** ——
        # 空 config 会让被测代码落到默认路径，正是隔离要防的事。
        text = EXAMPLE_CFG.read_text(encoding="utf-8")
    else:
        raise RuntimeError(
            f"既读不到真实配置 {real_cfg}，也没有仓库模板 {EXAMPLE_CFG}。\n"
            "隔离 home 不能用空配置 —— 那会让被测代码落到默认路径。"
        )

    # 全部路径重定向交给 rewrite_cfg —— 这里不再重复写 re.sub，
    # 否则又会出现"改了这份、忘了那份"的发散。
    text = rewrite_cfg(text, data.as_posix(), vault.as_posix())

    (home / "config.toml").write_text(text, encoding="utf-8")

    # v58：密钥默认**不拷**。原来无条件把真实 secrets.json（含 API Key）
    # 复制进 %TEMP%/sb_test_home_*/，而 conftest.py 的 `_rmtree_with_retry`
    # 在句柄未释放时会放弃删除 —— 凭据就留在磁盘上了。
    # 需要测 AI 链的用例显式设 SB_TEST_WITH_SECRETS=1。
    if os.environ.get("SB_TEST_WITH_SECRETS") == "1":
        sec = REAL_HOME / "config" / "secrets.json"
        if sec.exists():
            shutil.copy2(sec, home / "secrets.json")

    return home
