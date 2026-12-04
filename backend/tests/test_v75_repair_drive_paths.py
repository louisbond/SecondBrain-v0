"""v58：双系统盘符路径自动修正（vault / 嵌入模型 / 转写模型）。

用户是双系统：配置里存的是 D: 写法，当前机器在 E:。
模型目录没有像 vault 那样兜底 → 引擎报"未安装"（用户截图证实）。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(BACKEND))

_KEYS = ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB")


@pytest.fixture()
def env(monkeypatch):
    saved = {k: os.environ.get(k) for k in _KEYS}
    home = Path(tempfile.mkdtemp(prefix="sb-drive-")).resolve()
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    for k in _KEYS[1:]:
        monkeypatch.delenv(k, raising=False)
    from app.core import config as cfg

    cfg.store._config = None
    yield home
    cfg.store._config = None
    for k, v in saved.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


def test_repair_writes_back_when_probe_hits(env, monkeypatch):
    """repair 命中唯一候选后必须**写回配置**（界面显示才跟着变）。"""
    from app.core import config as cfgmod
    from app.core.config import active_config_path, get_config, repair_drive_paths

    root = Path(tempfile.mkdtemp(prefix="sb-drive-repair-")).resolve()
    missing = root / "D" / "Systems666" / "App" / "models" / "asr"
    found = root / "E" / "Systems666" / "App" / "models" / "asr"
    found.mkdir(parents=True)

    real_cfg = get_config()
    real_cfg.asr.model_dir = missing
    real_cfg.ai.embedding.model_dir = None
    monkeypatch.setattr(cfgmod, "get_config", lambda: real_cfg)
    monkeypatch.setattr(cfgmod, "_probe_same_path_other_drive", lambda p: found)

    written: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        cfgmod,
        "set_toml_value",
        lambda path, section, key, value: written.append((section, key, value)) or True,
    )
    monkeypatch.setattr(cfgmod, "store", type("S", (), {"reload": staticmethod(lambda: None)})())

    fixed = repair_drive_paths()
    assert "asr.model_dir" in fixed, fixed
    assert any(s == "asr" and k == "model_dir" and v == found.as_posix() for s, k, v in written)
