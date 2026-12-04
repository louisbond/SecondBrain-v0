"""配置/密钥的**查找路径**（v70az，2026-11-27）。

## 为什么单独一个文件

这条 bug 和同一天的 vault 事故同源，而且更隐蔽：

打包成 PyInstaller onedir 后 `PROJECT_ROOT` 指向 `_internal/`，
而用户的配置在 **exe 同级**的 `config/`。原来候选路径写的是
`PROJECT_ROOT / "config" / "config.toml"` → `_internal/config/...`（不存在）
→ 回退到 `~/.secondbrain/config.toml`（一个空的旧文件）。

后果：
- `vault path` 读不到 → 库是空的
- `bilibili_cookie` 读不到 → 字幕永远取不到，全是转写
- `ark_api_key` 读不到 → AI 用不了

**而且完全不报错**，只是行为不对。用户报的三条问题里两条是它引起的。

## 守什么

1. 打包态（`sys.frozen`）时，`_deploy_root()` 是 exe 所在目录
2. 配置与密钥用**同一套**优先级（否则"配置读了 A、密钥写了 B"）
3. 环境变量指定配置时，密钥跟随同目录
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def test_deploy_root_is_project_root_in_both_modes(monkeypatch) -> None:
    """`_deploy_root()` 必须是 `PROJECT_ROOT` —— 两种模式都一样。

    ## 这里我绕错了一圈，记下来

    我一开始以为打包后 `PROJECT_ROOT` 指向 `_internal/`，于是写
    `PROJECT_ROOT.parent`。**错了** —— `_detect_project_root()` 在 frozen
    时返回的本来就是 `Path(sys.executable).parent`（exe 同级），
    再 `.parent` 就指到了 `Systems666/`，配置更找不到。

    所以这条测试守的是"别再用 `.parent`"这个具体错误：
    源码态、打包态都必须等于 `PROJECT_ROOT`。
    """
    from app.core import config as cfg_mod

    assert cfg_mod._deploy_root() == cfg_mod.PROJECT_ROOT

    monkeypatch.setattr(cfg_mod.sys, "frozen", True, raising=False)
    assert cfg_mod._deploy_root() == cfg_mod.PROJECT_ROOT, (
        "打包态用了 PROJECT_ROOT.parent —— 那会指到部署目录的上一级"
    )


def test_project_root_is_exe_dir_when_frozen(monkeypatch, tmp_path) -> None:
    """打包态 `PROJECT_ROOT` 必须是 exe 所在目录（`_detect_project_root` 的约定）。

    这是上面那条成立的前提 —— 两个函数一起守，才不会互相打脸。
    """
    from app.core import config as cfg_mod

    fake_exe = tmp_path / "SecondBrain.exe"
    fake_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(cfg_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cfg_mod.sys, "executable", str(fake_exe), raising=False)
    got = cfg_mod._detect_project_root()
    assert got == tmp_path, f"frozen 时应是 exe 所在目录 {tmp_path}，实际 {got}"


def test_deploy_root_uses_project_root_in_source(monkeypatch) -> None:
    """源码态：部署根就是源码树（源码树的 config/ 只有 example，回退正常）。"""
    from app.core import config as cfg_mod

    monkeypatch.delattr(cfg_mod.sys, "frozen", raising=False)
    assert cfg_mod._deploy_root() == cfg_mod.PROJECT_ROOT


def test_toml_candidates_start_with_deploy_config(monkeypatch) -> None:
    """第一个候选必须是 `<部署根>/config/config.toml`。"""
    from app.core import config as cfg_mod

    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)
    monkeypatch.setattr(cfg_mod.sys, "frozen", True, raising=False)
    cands = cfg_mod._candidate_toml_paths()
    expect = cfg_mod._deploy_root() / "config" / "config.toml"
    assert cands[0] == expect, f"第一个候选是 {cands[0]}，应为 {expect}"


def test_secret_candidates_mirror_toml_candidates(monkeypatch) -> None:
    """密钥候选必须和配置候选**同构** —— 否则会出现"配置读 A、密钥读 B"。"""
    from app.core import config as cfg_mod

    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)
    t = cfg_mod._candidate_toml_paths()
    s = cfg_mod._candidate_secret_paths()
    assert len(t) == len(s), f"候选数量不一致：{len(t)} vs {len(s)}"
    for tc, sc in zip(t, s, strict=True):
        assert tc.parent == sc.parent, f"目录不一致：{tc.parent} vs {sc.parent}"


def test_env_config_makes_secret_follow(monkeypatch, tmp_path) -> None:
    """指定 `SECOND_BRAIN_CONFIG` 时，密钥必须跟着放在同一目录。"""
    from app.core import config as cfg_mod

    cfg = tmp_path / "config.toml"
    cfg.write_text("[vault]\npath = \"\"\n", encoding="utf-8")
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(cfg))
    assert cfg_mod.active_config_path() == cfg
    assert cfg_mod.active_secret_path() == tmp_path / "secrets.json", (
        "密钥没跟随配置目录 —— 保存了却读不到"
    )
