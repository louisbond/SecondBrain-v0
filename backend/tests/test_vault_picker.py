"""设置页选库列表测试（v71ac）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from test_isolation import make_isolated_home  # noqa: E402


@pytest.fixture()
def env(monkeypatch):
    import app.core.db as db_mod
    from app.core import config as cfg_mod
    db_mod.reset_db()
    home = make_isolated_home("sb_vaults_test_")
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config.toml"))
    cfg_mod.store._config = None
    from app.core.config import get_config
    get_config().vault.ensure()
    return home

def test_recent_vaults_accumulates(env):
    import asyncio

    from app.api.routes.settings import VaultRequest, recent_vaults, set_vault
    a = env / "vaultA"
    b = env / "vaultB"
    a.mkdir(exist_ok=True)
    b.mkdir(exist_ok=True)
    asyncio.run(set_vault(VaultRequest(path=str(a))))
    asyncio.run(set_vault(VaultRequest(path=str(b))))
    data = asyncio.run(recent_vaults())
    assert data["current"] == str(b)
    assert str(a) in data["paths"] and str(b) in data["paths"], "历史库没累积"
    assert data["paths"][0] == str(b), "当前库应排第一"

def test_switch_keeps_previous_vault_in_history(env):
    """第一次从默认库切走时，旧库也必须留在切换列表里。"""
    import asyncio

    from app.api.routes.settings import VaultRequest, recent_vaults, set_vault

    before = asyncio.run(recent_vaults())["current"]
    target = env / "新库"
    target.mkdir(exist_ok=True)
    asyncio.run(set_vault(VaultRequest(path=str(target))))
    paths = asyncio.run(recent_vaults())["paths"]
    assert before in paths, f"切换后旧库丢了：{before} not in {paths}"
    assert paths[0] == str(target), "新库应排在最前"


def test_pick_folder_hides_console_but_keeps_native_dialog():
    """v71ae：选库不能带黑色 PowerShell 控制台；原生目录对话框必须还在。"""
    src = (BACKEND_DIR / "app" / "api" / "routes" / "settings.py").read_text(encoding="utf-8")
    code = "\n".join(line for line in src.splitlines() if not line.strip().startswith("#"))
    assert "FolderBrowserDialog" in src, "不能把原生目录选择器一起去掉"
    assert "creationflags=0" not in code, "零标志写法会把 PowerShell 黑窗放出来"
    assert "creationflags=subprocess.CREATE_NO_WINDOW" in code, "必须显式隐藏控制台"
    assert '"-WindowStyle", "Hidden"' in code, "双保险：PowerShell 自己也隐藏窗口"


def test_vaults_excludes_missing_dirs(env):
    from app.api.routes.settings import _remember_vault, recent_vaults
    missing = env / "已删除的库"
    _remember_vault(str(missing))
    data = __import__("asyncio").run(recent_vaults())
    assert str(missing) not in data["paths"], "不存在的目录不该出现在下拉里"
