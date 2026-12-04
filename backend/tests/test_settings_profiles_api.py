"""配置面板 API 测试：模型档案 / 识别策略 / ASR 模型目录。"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.routes.settings import router as settings_router  # noqa: E402


def make_client() -> TestClient:
    app = FastAPI()
    app.include_router(settings_router)
    return TestClient(app, base_url="http://127.0.0.1")


def test_get_ai_profiles_returns_defaults():
    client = make_client()
    resp = client.get("/api/settings/ai-profiles")
    assert resp.status_code == 200
    data = resp.json()
    assert "profiles" in data
    assert "note_style" in data
    assert "reasoning_effort" in data
    assert data["reasoning_effort"] in {"auto", "off", "high", "max"}


def test_post_ai_profiles_validates_effort():
    client = make_client()
    # 无效推理强度 → 422（Pydantic 枚举校验）
    resp = client.post(
        "/api/settings/ai-profiles",
        json={"note_style": "concise", "reasoning_effort": "ultra", "profiles": []},
    )
    assert resp.status_code == 422


def test_post_ai_profiles_roundtrip():
    client = make_client()
    payload = {
        "note_style": "detailed",
        "reasoning_effort": "high",
        "recognition_policy": "subtitle_first",
        "profiles": [
            {
                "name": "智谱 GLM",
                "provider": "openai_compat",
                "base_url": "https://open.bigmodel.cn/api/paas/v4",
                "model": "glm-4.7",
            }
        ],
    }
    resp = client.post("/api/settings/ai-profiles", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["note_style"] == "detailed"
    assert data["reasoning_effort"] == "high"
    assert len(data["profiles"]) == 1
    assert data["profiles"][0]["name"] == "智谱 GLM"


def test_get_asr_models_returns_catalog():
    client = make_client()
    resp = client.get("/api/settings/asr-models")
    assert resp.status_code == 200
    data = resp.json()
    # v0.13：目录扩到 9 档（tiny/base 因 <200MB 被移出）
    assert len(data["models"]) == 9
    ids = [m["id"] for m in data["models"]]
    assert "paraformer-zh" in ids
    assert "belle-turbo-zh" in ids
    paraformer = next(m for m in data["models"] if m["id"] == "paraformer-zh")
    assert paraformer["recommended"] is True
    assert "cached" in paraformer


def test_save_asr_model_validates_id():
    client = make_client()
    # 无效模型 id → 422
    resp = client.post("/api/settings/asr-model", json={"model_size": "huge"})
    assert resp.status_code == 422


def test_save_asr_model_roundtrip():
    client = make_client()
    resp = client.post("/api/settings/asr-model", json={"model_size": "paraformer-zh"})
    assert resp.status_code == 200
    assert resp.json()["model_size"] == "paraformer-zh"
    assert client.get("/api/settings/asr-models").json()["current"] == "paraformer-zh"


def test_legacy_write_endpoints_return_410() -> None:
    """v58：旧的单接口写入端点保留壳返回 410，且带中文指引（不白屏）。"""
    client = make_client()
    cases = [
        ("/api/settings/ai-key", {"api_key": "x", "base_url": "https://x/v1", "model": "m"}),
        ("/api/settings/ai-key/test", {"base_url": "https://x/v1", "model": "m"}),
        ("/api/settings/provider", {"provider": "ollama"}),
        ("/api/settings/provider/reset", {}),
    ]
    for path, payload in cases:
        resp = client.post(path, json=payload)
        assert resp.status_code == 410, f"{path} 应返回 410，实际 {resp.status_code}"
        assert "接口设置" in resp.json()["detail"] or "提取模型" in resp.json()["detail"]


def test_get_ai_key_reads_active_profile(tmp_path, monkeypatch) -> None:
    """v58：GET ai-key 读档案，不再显示已废弃的老配置（避免'未配置'误导）。"""
    from app.core import ai_profiles
    from app.core.config import active_config_path, save_secret, set_toml_value, store

    # 本文件没有 autouse 隔离 fixture —— 必须自己设临时 HOME，
    # 否则测试进程会写真实用户配置（11-27 事故的护栏会拦）。
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(tmp_path))
    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)
    store.reload()
    path = active_config_path()
    set_toml_value(path, "ai.openai_compat", "base_url", "https://legacy.example/v1")
    set_toml_value(path, "ai.openai_compat", "model", "legacy-model")
    save_secret("ark_api_key", "legacy-key")
    store.reload()

    ai_profiles.ensure_legacy_migrated()
    client = make_client()
    data = client.get("/api/settings/ai-key").json()
    assert data["configured"] is True
    assert data["base_url"] == "https://legacy.example/v1"
    assert data["provider"] == "openai_compat"
    assert "legacy" in data["masked"] or "*" in data["masked"]
