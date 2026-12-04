"""单实例探测（`_running_instance`）的行为测试。

**为什么要单独测**：这段逻辑只在"第二次双击"时才走到，
坏了的现象是"又起了一个实例 → 抢 7688 → 10048 → 弹崩溃窗"，
用户很难把它和"我多点了两下"联系起来。

测的是**判断本身**：端口上那个 /api/health 返回的是不是本程序。
用本地 HTTP 服务模拟，不碰任何系统 API、不启动真实窗口。
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import run  # noqa: E402


def _serve(payload: dict, status: int = 200) -> tuple[HTTPServer, int]:
    """起一个只回 /api/health 的一次性 HTTP 服务，返回 (server, port)。"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - 覆盖基类
            if self.path.startswith("/api/health"):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_args) -> None:
            pass  # 别污染测试输出

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def test_detects_running_instance() -> None:
    """health 里 app 是本程序名 → 认为是自己在跑。"""
    server, port = _serve({"app": "SecondBrain", "ok": True})
    try:
        assert run._running_instance(port) is True
    finally:
        server.shutdown()


def test_other_app_on_port_is_not_ours() -> None:
    """端口被别的程序占着（app 名不同）→ 不能说"已在运行"，该走后延端口。"""
    server, port = _serve({"app": "SomeOtherService", "ok": True})
    try:
        assert run._running_instance(port) is False
    finally:
        server.shutdown()


@pytest.mark.parametrize("status", [401, 403])
def test_auth_required_counts_as_ours(status: int) -> None:
    """LAN 模式回环可能免 token，但万一要鉴权：401/403 也说明是我们的服务。"""
    server, port = _serve({"detail": "unauthorized"}, status=status)
    try:
        assert run._running_instance(port) is True
    finally:
        server.shutdown()


def test_nothing_listening() -> None:
    """端口空着 → 不是"已在运行"。"""
    # 探测一个几乎不可能被占的端口；探测超时 0.8s
    assert run._running_instance(59999) is False
