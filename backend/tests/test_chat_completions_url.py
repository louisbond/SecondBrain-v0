"""chat/completions 地址归一（v71ai）。同一个 key 在别的软件能测通，
在我们这里 400，根因是把完整端点又拼了一次。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.providers.ai_providers import chat_completions_url  # noqa: E402


@pytest.mark.parametrize(
    ("base", "expect"),
    [
        (
            "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
            "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
        ),
        (
            "https://ark.cn-beijing.volces.com/api/v3/",
            "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
        ),
        (
            "https://maas.qianwenapi.com/compatible-mode/v1",
            "https://maas.qianwenapi.com/compatible-mode/v1/chat/completions",
        ),
    ],
)
def test_no_double_chat_completions(base: str, expect: str) -> None:
    got = chat_completions_url(base)
    assert got == expect
    assert not got.endswith("/chat/completions/chat/completions")


def test_probe_posts_to_full_endpoint_without_appending_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    # httpx 默认读系统代理；本机假端点必须绕过代理，否则测的是代理不是代码
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    """端到端：本地假端点记录请求路径，证明探活不再拼两次。"""
    import asyncio
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from app.api.routes.settings import _probe_chat

    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            seen.append(self.path)
            body = json.dumps({"choices": [{"message": {"content": "pong"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}/api/v3/chat/completions"
        result = asyncio.run(_probe_chat(base, "test-key", "test-model"))
        assert result.get("ok") is True, f"假端点应探活成功：{result}"
        assert seen == ["/api/v3/chat/completions"], f"请求路径拼错了：{seen}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_runtime_and_both_probes_share_one_normalizer() -> None:
    """v58：运行链 + 档案探活共用同一函数（旧单接口探活已废弃）。"""
    providers = (BACKEND_DIR / "app" / "providers" / "ai_providers.py").read_text(encoding="utf-8")
    settings = (BACKEND_DIR / "app" / "api" / "routes" / "settings.py").read_text(encoding="utf-8")
    assert "chat_completions_url(self.base_url)" in providers
    assert settings.count("chat_completions_url(base)") == 1
    assert 'f"{base}/chat/completions"' not in settings
    assert 'f"{self.base_url.rstrip(\'/\')}/chat/completions"' not in providers
