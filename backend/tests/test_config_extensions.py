"""配置扩展测试：模型档案 / 笔记风格 / 推理强度 / 识别策略。

场景：移植 VideoToNo 的三块配置面板后，配置结构要能容纳这些字段，
且旧 config.toml（没有新字段）必须照常加载，不报错、给合理默认值。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import AIConfig, ASRConfig, ConfigStore  # noqa: E402


def test_defaults_for_new_fields():
    ai = AIConfig()
    assert ai.note_style == "detailed"
    assert ai.reasoning_effort == "auto"
    assert ai.model_profiles == []

    asr = ASRConfig()
    assert asr.recognition_policy == "subtitle_first"


def test_old_config_without_new_fields_still_loads(tmp_path: Path, monkeypatch):
    """旧配置没有新字段 → 用默认值，不崩溃。"""
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(tmp_path))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(tmp_path / "config" / "config.toml"))
    home = tmp_path
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "vault").mkdir(exist_ok=True)
    (home / "data").mkdir(exist_ok=True)
    (home / "config" / "config.toml").write_text(
        '[ai]\nprovider = "openai_compat"\n\n[ai.openai_compat]\nbase_url = "https://x"\nmodel = "m"\n',
        encoding="utf-8",
    )
    cfg = ConfigStore().get()
    assert cfg.ai.provider == "openai_compat"
    assert cfg.ai.note_style == "detailed"
    assert cfg.ai.reasoning_effort == "auto"
    assert cfg.asr.recognition_policy == "subtitle_first"


def test_new_fields_load_from_toml(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(tmp_path))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(tmp_path / "config" / "config.toml"))
    home = tmp_path
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "vault").mkdir(exist_ok=True)
    (home / "data").mkdir(exist_ok=True)
    (home / "config" / "config.toml").write_text(
        """[ai]
provider = "openai_compat"
note_style = "concise"
reasoning_effort = "high"

[asr]
recognition_policy = "asr_only"
""",
        encoding="utf-8",
    )
    cfg = ConfigStore().get()
    assert cfg.ai.note_style == "concise"
    assert cfg.ai.reasoning_effort == "high"
    assert cfg.asr.recognition_policy == "asr_only"


def test_invalid_reasoning_effort_falls_back(tmp_path: Path, monkeypatch):
    """无效值不崩溃，回退默认 auto。"""
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(tmp_path))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(tmp_path / "config" / "config.toml"))
    home = tmp_path
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "vault").mkdir(exist_ok=True)
    (home / "data").mkdir(exist_ok=True)
    (home / "config" / "config.toml").write_text(
        '[ai]\nreasoning_effort = "ultra"\n', encoding="utf-8"
    )
    cfg = ConfigStore().get()
    assert cfg.ai.reasoning_effort == "auto"
