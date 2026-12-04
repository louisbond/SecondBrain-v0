"""断点续传下载测试（移植自 VideoToNo download.py）。

场景：模型文件动辄几百 MB，国内网络断流是常态。
- 中断后从 .part 续传，不重头下
- 服务端返回 200（忽略 Range）时丢弃 .part 从头下
- 校验 Content-Length，防止"截断文件被当成完整文件"
- 取消事件能在下载中响应

用标准库 http.server 起本地服务，不新增测试依赖（离线约束）。
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.download import download_to_file  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    # 用 dict 容器存注入的 responder —— 直接放类属性会被 Python 当绑定方法，
    # 自动塞 self 导致 lambda 参数错位。
    state: dict[str, Any] = {"responder": lambda path, rng: (b"", 200, {}), "ranges": []}

    def do_GET(self) -> None:  # noqa: N802
        responder = self.state["responder"]
        body, status, extra = responder(self.path, self.headers.get("Range", ""))
        self.send_response(status)
        for key, value in extra.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def server():  # type: ignore[no-untyped-def]
    _Handler.state["ranges"] = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/model.bin"
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=2)


def test_download_fresh_file(tmp_path: Path, server: str):  # type: ignore[no-untyped-def]
    _Handler.state["responder"] = lambda path, rng: (b"hello world", 200, {})
    target = tmp_path / "model.bin"
    ok, err = download_to_file(server, target, headers={})
    assert ok is True
    assert err is None
    assert target.read_bytes() == b"hello world"
    assert not target.with_suffix(".bin.part").exists()


def test_download_uses_range_on_resume(tmp_path: Path, server: str):  # type: ignore[no-untyped-def]
    target = tmp_path / "model.bin"
    target.with_suffix(".bin.part").write_bytes(b"hello ")

    def responder(path: str, rng: str):  # type: ignore[no-untyped-def]
        _Handler.state["ranges"].append(rng)
        if rng == "bytes=6-":
            return b"world", 206, {}
        return b"WRONG", 200, {}

    _Handler.state["responder"] = responder
    ok, err = download_to_file(server, target, headers={}, attempts=1)
    assert ok is True, err
    assert target.read_bytes() == b"hello world"
    assert _Handler.state["ranges"][0] == "bytes=6-"


def test_download_restarts_when_server_ignores_range(tmp_path: Path, server: str):  # type: ignore[no-untyped-def]
    target = tmp_path / "model.bin"
    target.with_suffix(".bin.part").write_bytes(b"stale")
    _Handler.state["responder"] = lambda path, rng: (b"fresh", 200, {})  # 忽略 Range
    ok, err = download_to_file(server, target, headers={}, attempts=1)
    assert ok is True, err
    assert target.read_bytes() == b"fresh"


def test_download_detects_truncated_file(tmp_path: Path, server: str):  # type: ignore[no-untyped-def]
    """Content-Length 声明 10 字节，实际只给 3 字节 → 必须失败，不能落地。"""
    # 标准库会自动用真实 body 长度覆盖 Content-Length，这里直接注入错误长度
    def responder(path: str, rng: str):  # type: ignore[no-untyped-def]
        return b"abc", 200, {"X-Fake-Length": "10"}

    _Handler.state["responder"] = responder
    target = tmp_path / "model.bin"
    # 用一个自定义 handler 覆盖 Content-Length
    orig_do_get = _Handler.do_GET

    def hacked(self):  # type: ignore[no-untyped-def]
        body, status, extra = self.state["responder"](self.path, self.headers.get("Range", ""))
        self.send_response(status)
        self.send_header("Content-Length", "10")  # 谎报长度
        self.end_headers()
        self.wfile.write(body)

    _Handler.do_GET = hacked  # type: ignore[method-assign]
    try:
        ok, err = download_to_file(server, target, headers={}, attempts=1)
        assert ok is False
        assert err is not None
        assert not target.exists()
    finally:
        _Handler.do_GET = orig_do_get  # type: ignore[method-assign]


def test_download_respects_cancel_event(tmp_path: Path):  # type: ignore[no-untyped-def]
    cancel = threading.Event()
    cancel.set()
    target = tmp_path / "model.bin"
    with pytest.raises(asyncio.CancelledError):
        download_to_file("http://127.0.0.1:1/x", target, headers={}, cancel_event=cancel)


def test_download_retries_on_failure(tmp_path: Path, server: str):  # type: ignore[no-untyped-def]
    calls = {"n": 0}

    def responder(path: str, rng: str):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] < 2:
            return b"", 500, {}
        return b"ok", 200, {}

    _Handler.state["responder"] = responder
    target = tmp_path / "model.bin"
    ok, err = download_to_file(server, target, headers={}, attempts=3)
    assert ok is True, err
    assert calls["n"] == 2
    assert target.read_text() == "ok"
