"""v70 新增能力的行为测试：登录态 Cookie / 扫码会话 / GPU 开关。

这三块都属于"看起来配好了、其实没生效"的高风险区，所以每条都验**真实行为**
而不是只看接口返回 200：

1. **Cookie 校验**：缺关键字段要给出可执行的提示（而不是静默存下一条没用的值）。
2. **扫码登录**：v70 第二版照 video-to-note 的做法 —— 起独立浏览器窗口，
   用户扫码后 CDP 取回 cookie（不再是"生成二维码 + 手机提交"）。
   所以这里**不起真浏览器**（无头环境起了也是假红），改为验证契约与降级：
   没有 Edge/Chrome 时必须给可执行提示，而不是 500。
3. **GPU 开关**：勾了不等于生效，`active` 必须如实反映真实设备。

这些测试**不写真实 secrets.json**：全部用隔离 home（见 test_isolation）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))


@pytest.fixture(scope="module")
def client():
    """带 token 的 TestClient（真实配置开了 LAN token，不带会全 401）。"""
    from fastapi.testclient import TestClient

    from app.core.config import get_config
    from app.main import app

    token = get_config().web.token or ""
    return TestClient(app, base_url="http://127.0.0.1", headers={"x-sb-token": token})


# ---------------------------------------------------------------- Cookie CRUD
def test_cookie_list_shape(client) -> None:
    d = client.get("/api/settings/cookies").json()
    assert d["ok"] is True
    platforms = {i["platform"] for i in d["items"]}
    # 这四个平台都要在（与 workers/pipeline._read_cookie 的分支对齐）
    assert {"bilibili", "douyin", "kuaishou", "xiaohongshu"} <= platforms
    for it in d["items"]:
        # 列表接口**绝不能**回原文
        assert "cookie" not in it or not it.get("cookie")
        assert "hint" in it and it["hint"]


def test_cookie_missing_key_field_warns(client) -> None:
    """缺 SESSDATA 要提示（这条 Cookie 对拿字幕毫无用处）。"""
    d = client.put(
        "/api/settings/cookies", json={"platform": "bilibili", "cookie": "foo=bar"}
    ).json()
    assert d["configured"] is True
    assert "SESSDATA" in d["warning"]
    # 但仍然是保存了的（用户的字段组合可能特殊，不能硬拦）
    client.delete("/api/settings/cookies/bilibili")


def test_cookie_with_key_field_no_warning(client) -> None:
    d = client.put(
        "/api/settings/cookies",
        json={"platform": "bilibili", "cookie": "SESSDATA=abcdefgh1234; bili_jct=x"},
    ).json()
    assert d["warning"] == ""
    # 预览必须脱敏：不能把完整值回显
    assert "abcdefgh1234" not in d["preview"]
    client.delete("/api/settings/cookies/bilibili")


def test_cookie_clear(client) -> None:
    client.put(
        "/api/settings/cookies",
        json={"platform": "bilibili", "cookie": "SESSDATA=zzzzzzzzzzzz"},
    )
    d = client.delete("/api/settings/cookies/bilibili").json()
    assert d["configured"] is False
    items = client.get("/api/settings/cookies").json()["items"]
    bili = next(i for i in items if i["platform"] == "bilibili")
    assert bili["configured"] is False


def test_cookie_rejects_unknown_platform(client) -> None:
    r = client.put("/api/settings/cookies", json={"platform": "myspace", "cookie": "a=b"})
    assert r.status_code == 400


# ---------------------------------------------------------------- 扫码登录
#
# v70 第二版（用户指定参考 video-to-note）：不再是"生成二维码 + 手机提交"，
# 而是"起独立浏览器窗口 + CDP 取 cookie"。所以这里**不能真起浏览器**
# （CI/无头环境没有 Edge/Chrome，起了也是假红），改为验证**契约与降级**：
#   · 没有浏览器时必须给出可执行提示，而不是 500
#   · 状态接口在无会话时必须是 idle（前端据此不显示浮层）


def test_scan_start_without_browser_gives_actionable_error(monkeypatch) -> None:
    """没有 Edge/Chrome 时要明确告诉用户"改用粘贴"，不能抛 500。"""
    import asyncio

    from app.services import login_service as ls

    monkeypatch.setattr(ls, "find_browser", lambda: None)
    mgr = ls.LoginManager(Path("."), lambda p, c: None)
    d = asyncio.run(mgr.start("bilibili"))
    assert d["ok"] is False
    # 必须给替代方案，否则用户卡死在这一步
    assert "粘贴" in d["error"] or "Edge" in d["error"] or "Chrome" in d["error"]


def test_scan_status_idle_without_session(monkeypatch) -> None:
    from app.services import login_service as ls

    mgr = ls.LoginManager(Path("."), lambda p, c: None)
    d = asyncio.run(mgr.status())
    assert d["state"] == "idle"
    assert d["ok"] is True


def test_scan_rejects_unknown_platform(monkeypatch) -> None:
    import asyncio

    from app.services import login_service as ls

    mgr = ls.LoginManager(Path("."), lambda p, c: None)
    d = asyncio.run(mgr.start("myspace"))
    assert d["ok"] is False


def test_scan_api_contract(client) -> None:
    """状态接口的字段前端要用，形状不能变。"""
    d = client.get("/api/settings/cookies/scan/status").json()
    for key in ("ok", "state", "message"):
        assert key in d, f"缺字段 {key}：{d}"


# ---------------------------------------------------------------- GPU
def test_gpu_switch_reports_real_device(client) -> None:
    """开关状态与**真实生效设备**必须分开报。

    用户勾了但 CUDA 起不来时，`enabled` 是 True 而 `active` 仍是 cpu ——
    界面据此显示"已勾选但降级"，不会让人以为在跑 GPU。
    """
    d = client.get("/api/settings/asr-gpu").json()
    assert d["ok"] is True
    for key in ("enabled", "available", "requested", "active"):
        assert key in d, f"缺字段 {key}：{d}"
    assert d["active"] in ("cpu", "cuda")
    # v70：本进程已撞过墙的标记（前端据此提示"已降级，别再期待加速"）
    assert "gpu_unusable" in d


def test_gpu_pick_device_switches_to_cuda(monkeypatch) -> None:
    """勾了 gpu 就要选 cuda，且精度从 int8 换成 float16。"""
    from app.services.asr_service import get_asr_service

    svc = get_asr_service()
    monkeypatch.setattr(svc.cfg.asr, "gpu", True, raising=False)
    monkeypatch.setattr(svc.cfg.asr, "gpu_compute", "int8", raising=False)
    device, compute = svc._pick_device()
    assert device == "cuda"
    # int8 在 CUDA 上支持不全，必须换成 float16
    assert compute == "float16"


def test_gpu_pick_device_defaults_to_cpu(monkeypatch) -> None:
    from app.services.asr_service import get_asr_service

    svc = get_asr_service()
    monkeypatch.setattr(svc.cfg.asr, "gpu", False, raising=False)
    device, _ = svc._pick_device()
    assert device == "cpu"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
