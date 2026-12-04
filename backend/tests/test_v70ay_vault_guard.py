"""v70ay 事故回归：vault 配置为空时必须回退，不能把安装目录当库。

## 事故回顾（2026-11-27）

用户截图：任务栏「1 待审阅 / 3 未归类」，审阅区写「还没有待审阅的素材」，
但下方原文框有 1436 字。三者逻辑互斥（`current` 来自 `files[0]`，
`files` 即 `items`，items 空则 current 必空）。

查库发现：条目 id=3..6 都在、都有 `inbox_path`、文件也都存在，
接口 `review-queue` 返回 4 条、界面在隔离库里也显示 4 个胶囊 ——
**唯独用户现场是空的**。

继续查日志发现 vault 路径变化：

    11:20:07  vault=D:\\...\\ChaoNaoKu          ← 正常
    11:22:24  vault=D:\\...\\SecondBrain\vault  ← 空了

再查 `config.toml`：`[vault] path = ""`。

## 根因链

1. `path = ""` 时 `_get(toml_data, "vault.path", default)` **返回空串**
   （键存在就不给默认值 —— 这是 `_get` 的正常语义，但这里被误用了）
2. `Path("")` → `.`（当前目录）
3. `.is_absolute()` 为 False → 拼成 `PROJECT_ROOT`（安装目录）
4. 安装目录被当 vault → 库是空的

**用户的 6 篇笔记一直在 `ChaoNaoKu` 里，一篇没丢。**

## 本脚本守的事

① 配置为空 → 回退到"上次有效 vault"，**绝不用安装目录**
② `set_runtime(vault_path=...)` 拒绝空值/相对路径/不存在的目录
③ 真实 vault 里的笔记能被索引到
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def _fresh_config(tmp: Path, body: str) -> Path:
    p = tmp / "config.toml"
    p.write_text(body, encoding="utf-8")
    return p


def _build_cfg(cfg_path: Path):
    """用独立的 ConfigStore 构建配置（不污染全局单例）。

    这里不能用 `get_config()` —— 那是全局单例，已经按真实 home 建好了，
    再改文件也不会重建。必须新开一个 store 走完整 `_build()` 路径，
    才能验"读到空 vault 时会怎么办"。
    """
    import os

    from app.core.config import ConfigStore

    old = os.environ.get("SECOND_BRAIN_CONFIG")
    os.environ["SECOND_BRAIN_CONFIG"] = str(cfg_path)
    try:
        return ConfigStore()._build()
    finally:
        if old is None:
            os.environ.pop("SECOND_BRAIN_CONFIG", None)
        else:
            os.environ["SECOND_BRAIN_CONFIG"] = old


def test_empty_vault_path_never_lands_in_code_tree() -> None:
    """`path = ""` 时 vault **不能落在任何代码目录里**。

    事故成因：`Path("")` → `.` → `PROJECT_ROOT`，
    即"程序把自己的安装目录当成用户的库"，用户看到空库。

    判据用"vault 不能是代码树的子路径"而不是"不等于某个具体目录"——
    后者会随目录布局变化而漏判（我第一版就这么写，回滚验证时它没红，
    说明它其实是恒真的）。
    """
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cfg_path = _fresh_config(tmp, '[vault]\npath = ""\n')
        cfg = _build_cfg(cfg_path)
        vault = Path(cfg.vault.path).resolve()

        # 代码树 = backend 的父级（源码树根）与安装目录
        for code_root in (BACKEND_DIR.resolve(), BACKEND_DIR.parent.resolve()):
            assert not vault.is_relative_to(code_root), (
                f"vault {vault} 落在代码目录 {code_root} 下 —— 这正是事故现象"
            )


def test_last_known_rejects_polluted_paths() -> None:
    """`last-vault.txt` 里的**污染值**必须被拒绝（v70ay）。

    我调试时一度把源码树路径写进去过，于是后续所有"配置为空"的回退
    都落到了代码目录 —— 用户看到的就是空库。

    现在这两类必须被挡：临时目录、源码树。
    """
    import tempfile

    from app.core import config as cfg_mod

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        orig_user_dir = cfg_mod._default_user_dir
        user_dir = tmp / "userdir"
        user_dir.mkdir()
        cfg_mod._default_user_dir = lambda: user_dir  # type: ignore[assignment]
        try:
            marker = user_dir / "last-vault.txt"

            # ① 临时目录 → 拒绝
            tmp_vault = tmp / "TempVault"
            tmp_vault.mkdir()
            marker.write_text(str(tmp_vault), encoding="utf-8")
            got = cfg_mod._last_known_vault_or_default()
            assert got.resolve() != tmp_vault.resolve(), (
                f"临时目录竟然被当成回退目标：{got}"
            )

            # ② 源码树 → 拒绝
            marker.write_text(str(cfg_mod.PROJECT_ROOT), encoding="utf-8")
            got = cfg_mod._last_known_vault_or_default()
            assert got.resolve() != cfg_mod.PROJECT_ROOT.resolve(), (
                f"源码树竟然被当成回退目标：{got} —— 这正是事故现象"
            )
        finally:
            cfg_mod._default_user_dir = orig_user_dir  # type: ignore[assignment]


def test_remember_vault_refuses_code_and_temp() -> None:
    """`_remember_vault_path` 不该把源码树/临时目录记下来。"""
    import tempfile

    from app.core import config as cfg_mod

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        orig_user_dir = cfg_mod._default_user_dir
        user_dir = tmp / "userdir"
        user_dir.mkdir()
        cfg_mod._default_user_dir = lambda: user_dir  # type: ignore[assignment]
        try:
            marker = user_dir / "last-vault.txt"
            # 临时目录
            tv = tmp / "T"
            tv.mkdir()
            cfg_mod._remember_vault_path(tv)
            assert not marker.exists(), "临时目录被记下来了"
            # 源码树
            cfg_mod._remember_vault_path(cfg_mod.PROJECT_ROOT)
            assert not marker.exists(), "源码树被记下来了"
        finally:
            cfg_mod._default_user_dir = orig_user_dir  # type: ignore[assignment]


def test_missing_last_vault_falls_back_to_default() -> None:
    """没有 last-vault.txt 时，回退到默认 vault（不是安装目录）。"""
    from app.core import config as cfg_mod

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        orig_user_dir = cfg_mod._default_user_dir
        cfg_mod._default_user_dir = lambda: tmp / "fresh-user"  # type: ignore[assignment]
        try:
            got = cfg_mod._last_known_vault_or_default()
            assert "fresh-user" in str(got), f"没落到用户目录：{got}"
        finally:
            cfg_mod._default_user_dir = orig_user_dir  # type: ignore[assignment]


def test_set_runtime_rejects_empty_vault() -> None:
    """`set_runtime(vault_path="")` 必须被拒绝，保持原值。"""
    from app.core.config import get_config, store

    before = Path(get_config().vault.path)
    store.set_runtime(vault_path="")
    after = Path(get_config().vault.path)
    assert after == before, f"空值竟然改掉了 vault：{before} → {after}"


def test_set_runtime_rejects_relative_vault() -> None:
    """相对路径必须被拒绝（vault 是数据根，相对路径含义不确定）。"""
    from app.core.config import get_config, store

    before = Path(get_config().vault.path)
    store.set_runtime(vault_path="some/relative/dir")
    assert Path(get_config().vault.path) == before


def test_set_runtime_rejects_nonexistent_vault() -> None:
    """不存在的目录必须被拒绝 —— 否则 `ensure()` 会创建个空库骗人。"""
    from app.core.config import get_config, store

    before = Path(get_config().vault.path)
    store.set_runtime(vault_path="Z:/definitely/not/exists/vault-xyz")
    assert Path(get_config().vault.path) == before


def test_set_runtime_accepts_valid_vault() -> None:
    """合法路径要能设进去（别把功能一起禁掉了）。

    v73：原来用全局 store 改完再改回，恢复时会写盘到真实用户配置 ——
    set_runtime 现在会写 vault.path，正好撞上 11-27 事故护栏。改用独立
    store + tmp 配置，既验证功能也更安全。
    """
    import os
    import tempfile

    from app.core.config import ConfigStore

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        target = root / "GoodVault"
        target.mkdir()
        cfg_path = _fresh_config(root, '[vault]\npath = ""\n')
        old_env = os.environ.get("SECOND_BRAIN_CONFIG")
        os.environ["SECOND_BRAIN_CONFIG"] = str(cfg_path)
        try:
            local = ConfigStore()
            local._config = local._build()
            local.set_runtime(vault_path=str(target))
            assert Path(local._config.vault.path).resolve() == target.resolve()
        finally:
            if old_env is None:
                os.environ.pop("SECOND_BRAIN_CONFIG", None)
            else:
                os.environ["SECOND_BRAIN_CONFIG"] = old_env


def test_set_runtime_writes_vault_to_toml(tmp_path: Path) -> None:
    """v73：切 vault 必须写盘，否则重启后又回旧库（用户以为数据丢了）。"""
    import os
    import tomllib

    from app.core.config import ConfigStore, get_config

    cfg_path = _fresh_config(
        tmp_path,
        '[vault]\npath = ""\n\n[ai]\nprovider = "openai_compat"\n',
    )
    old_env = os.environ.get("SECOND_BRAIN_CONFIG")
    old_cfg = get_config()
    os.environ["SECOND_BRAIN_CONFIG"] = str(cfg_path)
    target = tmp_path / "NewVault"
    target.mkdir()
    try:
        store = ConfigStore()
        store._config = store._build()
        store.set_runtime(vault_path=str(target))
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        assert data["vault"]["path"] == str(target), "切库没写进 config.toml"
        # 重建配置后仍是新库（=重启后行为）
        replay = ConfigStore()._build()
        assert Path(replay.vault.path).resolve() == target.resolve()
    finally:
        if old_env is None:
            os.environ.pop("SECOND_BRAIN_CONFIG", None)
        else:
            os.environ["SECOND_BRAIN_CONFIG"] = old_env
        # 恢复全局单例到测试前状态
        try:
            get_config().vault.path = old_cfg.vault.path
        except Exception:  # noqa: BLE001
            pass


def test_real_vault_has_notes() -> None:
    """用户的真实 vault 里必须有笔记（确认数据没丢）。

    这条用真实路径，因为事故的核心伤害就是"用户以为数据没了"。
    路径写死是有意的：如果用户的库换了位置，这条会红，提醒我们更新。
    """
    real = Path("D:/AllDocument666/Systems666/ChaoNaoKu")
    if not real.is_dir():
        import pytest

        pytest.skip(f"真实 vault 不存在：{real}（可能是别的机器）")
    md = list(real.rglob("*.md"))
    assert len(md) >= 1, f"真实 vault 里一篇 md 都没有：{real}"


def test_vault_never_resolves_to_current_dir() -> None:
    """`Path("")` 会变 `.` —— 这个陷阱必须被挡住。"""
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cfg_path = _fresh_config(tmp, '[vault]\npath = ""\n')
        cfg = _build_cfg(cfg_path)
        vault = Path(cfg.vault.path)
        assert vault.is_absolute(), f"vault 不是绝对路径：{vault}"
        assert str(vault).strip() not in ("", "."), f"vault 是空/当前目录：{vault!r}"


# --------------------------------------------------------------------------
# 护栏：测试进程不许写真实配置（11-27 事故的根治）
# --------------------------------------------------------------------------


def test_is_deployed_config_detects_real_paths() -> None:
    """`_is_deployed_config` 必须把部署目录/用户目录判为"真实"。"""
    from app.core.config import _is_deployed_config

    assert _is_deployed_config(Path("D:/AllDocument666/Systems666/SecondBrain/config.toml")) is True
    assert _is_deployed_config(Path("C:/Users/msxh2/.secondbrain/config.toml")) is True


def test_is_deployed_config_excludes_temp_and_source() -> None:
    """临时目录与源码树里的配置不算"真实"。"""
    import tempfile

    from app.core.config import PROJECT_ROOT, _is_deployed_config

    tmp_cfg = Path(tempfile.gettempdir()) / "sb-test" / "config.toml"
    assert _is_deployed_config(tmp_cfg) is False, "临时目录不该被判为真实配置"
    src_cfg = PROJECT_ROOT / "config" / "config.example.toml"
    assert _is_deployed_config(src_cfg) is False, "源码树里的文件不该被判为真实配置"


def test_set_toml_value_refuses_real_config_in_pytest(monkeypatch, tmp_path) -> None:
    """pytest 进程里写**真实部署配置**必须抛错（事故的直接防线）。

    用 monkeypatch 伪造 PYTEST_CURRENT_TEST 与 `_is_deployed_config`，
    不动真实文件 —— 测的是"护栏逻辑"，不是"真的去写用户配置"。
    """
    from app.core import config as cfg_mod

    real = Path("D:/AllDocument666/Systems666/SecondBrain/config.toml")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "fake::test")
    monkeypatch.setattr(cfg_mod, "_is_deployed_config", lambda _p: True)
    try:
        cfg_mod.set_toml_value(real, "vault", "path", "")
    except RuntimeError as exc:
        assert "真实用户配置" in str(exc) or "事故" in str(exc), str(exc)
    else:
        raise AssertionError("写真实配置竟然被放行了 —— 护栏失效")


def test_set_toml_value_allows_tmp_config_in_pytest(monkeypatch, tmp_path) -> None:
    """临时配置要能正常写（别把功能一起禁了）。"""
    from app.core.config import set_toml_value

    monkeypatch.setenv("PYTEST_CURRENT_TEST", "fake::test")
    cfg = tmp_path / "config.toml"
    cfg.write_text("[vault]\npath = \"x\"\n", encoding="utf-8")
    assert set_toml_value(cfg, "vault", "path", "y") is True
    assert 'path = "y"' in cfg.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 原子写不许换成 copy2（快 400 倍但会写坏 md）
# ---------------------------------------------------------------------------


def test_write_note_atomic_must_use_os_replace_not_copy() -> None:
    """`write_note_atomic` 必须用 `os.replace`，**不许**改成 `shutil.copy2`。

    ## 为什么要有这条护栏（2026-11-27 实测）

    > **先更正一个早先写错的归因**：这里原来说"rename 固定耗时 2 秒、
    > 杀软挂钩了 rename"。**那是错的** —— 补测 TEMP vs D 盘后发现，
    > 慢的是沙箱里这一侧的 IO 路径整体（连**读**在 D 盘都要 2 秒），
    > 与 rename 这个调用无关。详见 `vault.write_note_atomic` 的注释。
    > 而且它是**间歇性**的：同一操作实测出现过 1.3ms / 2005ms / 4026ms。

    在"慢档"时刻测到的对比（**快照，非常态**）：

    | 写法 | 耗时 |
    |---|---|
    | `写 tmp` + `os.replace` | 2013 ms |
    | `写 tmp` + `shutil.copy2` | **4.8 ms** |

    copy2 快是因为**少一次文件系统调用**（在按次拦截的环境里占便宜）。
    轻松就能快几百倍，所以很容易有人去换。

    **但副本的代价是原子性** —— 实测写 3MB 的同时起读线程，
    能在目标文件上读到中间态 **38 次**。

    而 `write_note_atomic` 存在的唯一理由就是原子性：A 层 md 是"唯一真相源"，
    非原子写遇到断电/锁文件会留下空文件或半截文件，**且没有任何报错**
    （症状是"库里有 raw_text、打开原文却是空的"）。

    **关键：这条用例成立不依赖任何耗时数字。** 就算哪天环境变快、
    `os.replace` 只要 1 毫秒、`copy2` 也 1 毫秒，也**照样不许换** ——
    因为理由是非原子会写坏数据，不是"慢"。
    这也正是这个护栏在性能数字全部被推翻之后依然有效的原因。
    """
    import inspect

    from app.core import vault

    src = inspect.getsource(vault.write_note_atomic)

    # **只扫代码，跳过 docstring 与注释**：那个函数的注释里正好在讲
    # "不要用 copy2"，直接整段 grep 会被自己的说明命中（本用例第一版
    # 就是这么假红的）。
    code_lines: list[str] = []
    in_doc = False
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.count('"""') == 1:
            in_doc = not in_doc
            continue
        if in_doc or stripped.startswith("#"):
            continue
        code_lines.append(line)
    code = "\n".join(code_lines)

    assert "os.replace" in code, (
        "`write_note_atomic` 的代码里找不到 os.replace —— 原子性没了。"
        "不要为了快一点换成 copy2，那会写坏 md（非原子，能读到半截文件）。"
    )
    assert "copy2" not in code, (
        "`write_note_atomic` 的代码里用了 copy2 —— 它不是原子操作，"
        "读者能读到半截文件（实测 38 次）。详见该函数的注释。"
    )
    # import 语句会被上面过滤掉，这里补一道：确保没把 shutil 引进来用
    assert "shutil" not in code, (
        "`write_note_atomic` 引入了 shutil —— 原子写不需要它，"
        "出现它通常意味着有人想换成 copy/copy2"
    )
