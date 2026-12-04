"""AI 接口档案（v57）测试：用户自建接口 + 两条链的硬约束。

用户需求（2026-11-19 原话）：
「把创作模型的内置模型 api 都去掉，让用户自己添加配置」
「采集区不涉及外接的 api 大模型，外接的 api 大模型只在 ai 总结起作用，
  ai 总结不用本地大模型，因为太笨了，影响输出质量」

所以这里锁住四件事：
  1. 档案能存能读，**密钥只进 secrets.json**（不能进 config.toml）；
  2. 老的「单接口 + ark_api_key」配置能自动迁成一条档案（升级不丢配置）；
  3. create 链只能接外接 API、extract 链只能用本地 ollama（传错 400）；
  4. 没配档案时，AI 总结直接给中文提示，**不发任何网络请求**。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core import ai_profiles  # noqa: E402
from app.core.config import (  # noqa: E402
    active_config_path,
    get_config,
    save_secret,
    set_toml_value,
    store,
)
from app.main import app  # noqa: E402
from app.providers import ai_errors  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch):
    """每个用例一个全新的用户目录，且用例结束后把环境变量还原。

    必须用 monkeypatch.setenv（自动复原）：直接 os.environ[...] = 会把临时目录
    泄漏给同进程后续测试文件，导致它们读到空配置（曾造成 9 个用例连带失败）。
    """
    monkeypatch.setenv("SECOND_BRAIN_HOME", tempfile.mkdtemp())
    # 其它测试文件可能把 SECOND_BRAIN_CONFIG 指到共享文件却没还原，
    # 那会让 active_config_path() 绕过临时 home（读到他测试写入的档案）。
    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)
    store.reload()
    yield
    store.reload()


def fresh_client() -> TestClient:
    """基于当前临时用户目录建一个 TestClient。"""
    store.reload()
    return TestClient(app, base_url="http://127.0.0.1")


# ---------------------------------------------------------------- 存储层


def test_save_and_list_roundtrip():
    fresh_client()
    saved = ai_profiles.save_profiles(
        [
            {
                "name": "我的通义",
                "base_url": "https://maas.example.com/compatible-mode/v1",
                "models": ["qwen3.8-flash", "qwen3-coder-flash"],
                "default_model": "qwen3.8-flash",
            }
        ]
    )
    assert len(saved) == 1
    listed = ai_profiles.list_profiles()
    assert [p["name"] for p in listed] == ["我的通义"]
    assert listed[0]["default_model"] == "qwen3.8-flash"
    # 再读一次配置（模拟重启）仍然在
    store.reload()
    assert len(ai_profiles.list_profiles()) == 1


def test_key_goes_to_secrets_not_config():
    fresh_client()
    saved = ai_profiles.save_profiles(
        [{"base_url": "https://api.example.com/v1", "models": ["m"]}]
    )
    pid = saved[0]["id"]
    ai_profiles.set_profile_key(pid, "sk-test-123456")

    raw = active_config_path().read_text(encoding="utf-8")
    assert "sk-test-123456" not in raw, "密钥不许写进 config.toml"
    assert ai_profiles.profile_key(pid) == "sk-test-123456"

    public = ai_profiles.profile_public(ai_profiles.list_profiles()[0])
    assert public["has_key"] is True
    assert public["masked_key"] and "sk-test-123456" not in public["masked_key"]


def test_normalize_accepts_legacy_single_model_field():
    """老前端/老配置只有一个 model 字符串，也要能变成 models 列表。"""
    prof = ai_profiles.normalize_profile(
        {"base_url": "https://api.example.com/v1/", "model": "glm-4.7"}
    )
    assert prof is not None
    assert prof["base_url"] == "https://api.example.com/v1", "base_url 尾斜杠要去掉"
    assert prof["models"] == ["glm-4.7"]
    assert prof["default_model"] == "glm-4.7"


def test_normalize_drops_profile_without_base_url():
    assert ai_profiles.normalize_profile({"models": ["m"]}) is None


def test_models_are_deduped_and_capped():
    raw = [f"m{i}" for i in range(80)] + ["m0", " m1 "]
    prof = ai_profiles.normalize_profile(
        {"base_url": "https://api.example.com/v1", "models": raw}
    )
    assert prof is not None
    assert len(prof["models"]) == ai_profiles.MAX_MODELS
    assert len(set(prof["models"])) == len(prof["models"])


def test_migrate_legacy_creates_default_profile():
    """升级路径：老的单接口配置自动变成一条档案，密钥一起迁移。"""
    fresh_client()
    path = active_config_path()
    set_toml_value(path, "ai.openai_compat", "base_url", "https://ark.example.com/api/v3")
    set_toml_value(path, "ai.openai_compat", "model", "doubao-old")
    save_secret("ark_api_key", "old-key")
    store.reload()

    assert ai_profiles.migrate_legacy() is True
    profs = ai_profiles.list_profiles()
    assert len(profs) == 1
    assert profs[0]["id"] == "default"
    assert profs[0]["base_url"] == "https://ark.example.com/api/v3"
    assert "doubao-old" in profs[0]["models"]
    # 密钥也搬到了档案自己的键上
    assert ai_profiles.profile_key("default") == "old-key"
    # 再跑一次不重复建
    assert ai_profiles.migrate_legacy() is False
    assert len(ai_profiles.list_profiles()) == 1


def test_ensure_legacy_migrated_is_idempotent():
    """v58：启动/读接口的兜底迁移必须幂等，且不覆盖已有档案。"""
    fresh_client()
    path = active_config_path()
    set_toml_value(path, "ai.openai_compat", "base_url", "https://old.example/v1")
    set_toml_value(path, "ai.openai_compat", "model", "old-model")
    save_secret("ark_api_key", "old-key")
    store.reload()

    assert ai_profiles.ensure_legacy_migrated() is True
    assert ai_profiles.ensure_legacy_migrated() is False
    assert len(ai_profiles.list_profiles()) == 1
    assert ai_profiles.profile_key("default") == "old-key"

    # 已有其它档案时：老配置再怎么变都不许覆盖
    ai_profiles.save_profiles([
        {"id": "custom", "name": "自定义", "base_url": "https://custom/v1",
         "models": ["m1"], "default_model": "m1"}
    ])
    set_toml_value(path, "ai.openai_compat", "base_url", "https://another.example/v1")
    store.reload()
    assert ai_profiles.ensure_legacy_migrated() is False
    profs = ai_profiles.list_profiles()
    assert [p["id"] for p in profs] == ["custom"]


def test_provider_settings_no_longer_falls_back_to_legacy():
    """v58：没有档案时不再回退老端点 —— 双真相源已消除。"""
    from app.core.ai_profiles import provider_settings

    fresh_client()
    path = active_config_path()
    set_toml_value(path, "ai.openai_compat", "base_url", "https://legacy.example/v1")
    set_toml_value(path, "ai.openai_compat", "model", "legacy-model")
    save_secret("ark_api_key", "legacy-key")
    store.reload()

    s = provider_settings()
    assert s["base_url"] == ""
    assert s["api_key"] == ""
    assert s["model"] == ""
    assert s["configured"] is False
    assert s["timeout"] > 0  # timeout 是参数，不是端点身份，仍应有值


# ---------------------------------------------------------------- 两条链的硬约束


def test_create_chain_rejects_local_model():
    client = fresh_client()
    resp = client.post(
        "/api/settings/ai-model",
        json={"kind": "create", "provider": "ollama", "model": "qwen3.5-9b"},
    )
    assert resp.status_code == 400
    assert "外接" in resp.json()["detail"]


def test_create_chain_without_profile_is_rejected():
    client = fresh_client()
    resp = client.post(
        "/api/settings/ai-model",
        json={"kind": "create", "provider": "openai_compat", "model": "m"},
    )
    assert resp.status_code == 400
    assert "接口" in resp.json()["detail"]


def test_extract_chain_accepts_external_api():
    """提取链**也允许**切到 API（v71x）。

    ## 历史：这条断言反复了两次，都是跟着产品定义走

    · 原本：提取链**只许**本地 ollama → 断言拒绝 API
    · v71v：本地"用不了"，改成两条链都走 API → 断言接受 API
    · v71x：查清"用不了"的真因是**前端 30 秒超时 + 没进度**，
      ollama 本身是好的，于是恢复「创作走 API、其余走本地」，
      但**仍允许**用户手动切到 API（灵活度保留）

    所以现在断言的是"两种 provider 都接受"，并且默认落到本地。
    """
    client = fresh_client()
    resp = client.post(
        "/api/settings/ai-model",
        json={"kind": "extract", "provider": "openai_compat", "model": "m"},
    )
    assert resp.status_code == 200, resp.text


def test_chain_providers_follow_user_split():
    """链路分工（用户 2026-11-30 明确）：创作走 API、其余走本地 ollama。

    用户原话：「只有创作走 API，其余走本地 ollama，时间长点没关系
    （但得让人看到进度），但用不了就禁用吧」。

    实测确认 ollama 可用（qwen3.5-9b，35 token / 19.5 秒），
    "用不了"的真因是前端 30 秒超时 + 无进度，两处都已修。
    """
    from app.providers.ai_service import get_ai_service

    svc = get_ai_service()
    # v73：默认两条链都走 API（用户 2026-12-03 确认豆包档案可用）。
    # 显式写 provider_extract = "ollama" 仍可切回本地（向后兼容）。
    assert svc._provider("create") == "openai_compat", "创作链默认走 API"
    assert svc._provider("extract") == "openai_compat", "提取链默认也走 API"
    assert svc._provider("") == "openai_compat"

    cfg = svc.cfg
    old = cfg.ai.provider_extract
    try:
        cfg.ai.provider_extract = "ollama"
        assert svc._provider("extract") == "ollama", "显式覆盖必须生效"
    finally:
        cfg.ai.provider_extract = old


def test_provider_extract_switch_is_real() -> None:
    """v73：设置页切「提取链→本地」必须真的生效（以前是假开关）。"""
    client = fresh_client()
    from app.providers.ai_service import get_ai_service

    svc = get_ai_service()
    # 显式切本地
    r = client.post(
        "/api/settings/ai-model",
        json={"kind": "extract", "provider": "ollama"},
    )
    assert r.status_code == 200, r.text
    assert svc._provider("extract") == "ollama", "切本地必须真生效"
    # 显式切回 API
    r = client.post(
        "/api/settings/ai-model",
        json={"kind": "extract", "provider": "openai_compat"},
    )
    assert r.status_code == 200, r.text
    assert svc._provider("extract") == "openai_compat", "切回 API 必须真生效"
    # 恢复默认，别污染后续用例（内存 + 磁盘都要清，否则 test_secondbrain
    # 那些依赖 ai.provider_extract 的用例会读到残留的 ollama）
    svc.cfg.ai.provider_extract = ""


def test_ai_model_view_reports_no_profile():
    client = fresh_client()
    data = client.get("/api/settings/ai-model").json()
    assert data["profile"] is None
    assert data["chains"]["create"]["provider"] == "openai_compat"
    # v73：提取链默认也走 API（显式切本地后才会变 ollama）
    assert data["chains"]["extract"]["provider"] == "openai_compat"
    assert data["chains"]["create"]["models"] == []


# ---------------------------------------------------------------- 未配置时不发请求


def test_parse_text_without_profile_does_not_call_provider(monkeypatch):
    fresh_client()
    from app.providers import ai_service as svc
    from app.providers.ai_providers import get_router

    calls = {"n": 0}

    def _boom(*args, **kwargs):  # pragma: no cover - 只要被调用就说明漏了
        calls["n"] += 1
        raise AssertionError("没配档案却发起了模型调用")

    monkeypatch.setattr(get_router(), "complete", _boom)
    result = svc.get_ai_service().analyze_with_template("正文" * 400, min_chars=100)
    assert result["ok"] is False
    assert result.get("error_code") == "not_configured"
    assert "接口" in result["error"]
    assert calls["n"] == 0


# ---------------------------------------------------------------- 错误分类


def test_classify_not_found_model():
    info = ai_errors.classify(
        'HTTP 404: {"error":{"code":"InvalidEndpointOrModel.NotFound",'
        '"message":"The model or endpoint doubao-x does not exist"}}'
    )
    assert info["code"] == "not_found"
    assert info["message"] and "模型" in info["message"] or "接口" in info["message"]


def test_classify_auth_rate_limit_and_timeout():
    assert ai_errors.classify("HTTP 401 Unauthorized")["code"] == "auth"
    assert ai_errors.classify("HTTP 429 Too Many Requests")["code"] == "rate_limit"
    assert ai_errors.classify("Request timed out")["code"] == "timeout"
    assert ai_errors.classify("getaddrinfo failed")["code"] == "network"


def test_classify_provider_error_flags():
    from app.providers.ai_providers import ProviderError

    assert ai_errors.classify(ProviderError("boom", auth_required=True))["code"] == "auth"
    assert ai_errors.classify(ProviderError("boom", quota=True))["code"] == "quota"
    assert ai_errors.classify(ProviderError("boom", rate_limited=True))["code"] == "rate_limit"


def test_not_configured_message_points_at_settings():
    info = ai_errors.not_configured()
    assert info["code"] == "not_configured"
    assert "接口" in info["message"]
