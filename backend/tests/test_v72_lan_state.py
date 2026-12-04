"""v72：局域网运行时真值、重启与门禁契约。"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "app" / "main.py"
RUN = ROOT / "run.py"
SETTINGS = ROOT / "app" / "api" / "routes" / "settings.py"
AUTOSTART = ROOT / "app" / "services" / "autostart_service.py"
CLIENT = ROOT.parent / "frontend" / "src" / "api" / "client.js"


def test_runtime_state_effective_port() -> None:
    from app.core import runtime_state as rs

    rs.set_runtime(port=7689, config_port=7688, host="0.0.0.0")
    assert rs.effective_port() == 7689
    assert rs.get_runtime()["host"] == "0.0.0.0"
    assert rs.restart_required() is False  # 配置默认 allow_lan=false
    rs._STATE.clear()


def test_lan_ips_marks_vpn(monkeypatch) -> None:
    from app.core import network

    class R:
        stdout = (
            "以太网适配器 以太网:\n\n"
            "   IPv4 地址 . . . . . . . . . . . . : 192.168.1.23\n\n"
            "以太网适配器 VMware Network Adapter:\n\n"
            "   IPv4 地址 . . . . . . . . . . . . : 10.10.10.5\n"
        )

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: R())
    monkeypatch.setattr(network, "lan_ip", lambda: "192.168.1.23")
    items = network.lan_ips()
    assert any(i["ip"] == "192.168.1.23" and i["is_default"] for i in items)
    assert any(i["ip"] == "10.10.10.5" and i["is_vpn"] for i in items)


def test_health_uses_effective_port() -> None:
    src = MAIN.read_text(encoding="utf-8")
    assert '"port": effective_port()' in src
    assert '"restart_required": restart_required()' in src
    assert '"lan_ips": lan_ips()' in src


def test_non_loopback_without_token_is_denied() -> None:
    """源码契约：非回环必须过守卫，回环豁免。v72b 起原因码拆三态。"""
    src = MAIN.read_text(encoding="utf-8")
    start = src.index("def _lan_auth_reason(")
    body = src[start : start + 1800]
    assert "not hmac.compare_digest" in body, "口令不匹配必须拒绝"
    assert '"lan_disabled"' in body and '"token_missing"' in body
    guard = src[src.index("async def lan_token_guard(") :]
    assert "_is_loopback" in guard[:400], "回环必须豁免"


def test_token_error_tells_truth() -> None:
    """v72b 回归：三种原因不能都写成「LAN 模式已开启」。"""
    src = MAIN.read_text(encoding="utf-8")
    body = src[src.index("def _lan_auth_reason(") : src.index("async def lan_token_guard(")]
    assert "局域网访问未开启" in body, "LAN 关着要说 LAN 关着"
    assert "口令还没有生成" in body
    assert "口令不正确" in body
    assert "LAN 模式已开启" not in body, "旧谎话必须删掉"


def test_non_loopback_http_guard_three_states(monkeypatch) -> None:
    """真实 HTTP 用例：手机请求必须按原因码拿到 403/401，带对口令拿到 200。

    旧版这里只有源码断言，所以「LAN 关着却提示 LAN 已开」「信封 dict 永远
    对不上」两个 bug 全绿漏过。本用例改回可证伪。
    """
    from fastapi.testclient import TestClient

    import app.core.network as network
    import app.core.runtime_state as rs
    from app.core.config import get_config

    monkeypatch.setattr(
        network, "lan_ips", lambda: [{"ip": "192.168.1.23", "is_default": True}]
    )
    # 复现用户实机：配置说 LAN 关着，但运行时残留仍绑 0.0.0.0
    rs.set_runtime(host="0.0.0.0", port=7688)
    from app.main import app

    cfg = get_config()
    old_lan, old_token = cfg.web.allow_lan, cfg.web.token
    try:
        # 手机请求：base_url 决定 request.client.host，testclient 非回环
        client = TestClient(
            app, base_url="http://192.168.1.23", client=("192.168.1.23", 52000)
        )
        cfg.web.allow_lan = False
        cfg.web.token = None
        r = client.get("/api/health", headers={"Host": "192.168.1.23"})
        assert r.status_code == 403, r.text
        assert r.json()["code"] == "lan_disabled"
        assert "未开启" in r.json()["detail"]

        cfg.web.allow_lan = True
        cfg.web.token = None
        r = client.get("/api/health", headers={"Host": "192.168.1.23"})
        assert r.status_code == 403, r.text
        assert r.json()["code"] == "token_missing"

        cfg.web.token = "abc-token"
        r = client.get(
            "/api/health",
            headers={"Host": "192.168.1.23", "x-sb-token": "wrong"},
        )
        assert r.status_code == 401, r.text
        assert r.json()["code"] == "token_invalid"

        r = client.get(
            "/api/health",
            headers={"Host": "192.168.1.23", "x-sb-token": "abc-token"},
        )
        assert r.status_code == 200, r.text

        # 回环豁免：本机桌面窗口不带 token 也能用
        local = TestClient(app, base_url="http://127.0.0.1")
        cfg.web.allow_lan = True
        assert local.get("/api/health").status_code == 200
    finally:
        cfg.web.allow_lan, cfg.web.token = old_lan, old_token
        rs._STATE.clear()


def test_web_token_reads_secret_envelope(monkeypatch) -> None:
    """save_secret 写的是 DPAPI 信封，配置构建必须解密成明文。"""
    import app.core.config as cfgmod

    monkeypatch.setattr(cfgmod, "read_secret", lambda name: "plain-token" if name == "web_token" else "")
    cfg = cfgmod.ConfigStore()
    built = cfg._build()
    assert built.web.token == "plain-token", "str(dict) 会拼坏分享链接且永远比对失败"


def test_frontend_auth_detail_passthrough() -> None:
    cli = CLIENT.read_text(encoding="utf-8")
    assert "LAN 模式已开启" not in cli, "硬编码的谎话必须删掉"
    assert "detail: { code, message }" in cli, "必须把后端原因码透传给弹窗"


def test_token_gate_accepts_foreign_host_link() -> None:
    gate = ROOT.parent / "frontend" / "src" / "components" / "TokenGate.vue"
    src = gate.read_text(encoding="utf-8")
    assert "u.host !== window.location.host" not in src, "粘贴链接不能按 host 拒绝"
    assert "d.message" in src, "弹窗必须显示后端真实原因"


def test_restart_endpoint_and_relauncher() -> None:
    assert '@router.post("/restart")' in SETTINGS.read_text(encoding="utf-8")
    src = RUN.read_text(encoding="utf-8")
    assert "SB_RELAUNCH_AFTER" in src
    assert "os.execv" in src


def test_autostart_honors_allow_lan() -> None:
    src = AUTOSTART.read_text(encoding="utf-8")
    assert '"0.0.0.0" if cfg.web.allow_lan' in src


def test_restart_api_exposed_to_frontend() -> None:
    src = CLIENT.read_text(encoding="utf-8")
    assert "api.post('/api/settings/restart'" in src
