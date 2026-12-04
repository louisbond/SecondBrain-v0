"""v58：yt-dlp 下载音频时必须带上界面配置的 Cookie。

用户刚配好 B站/抖音 Cookie 仍"采集失败"：适配器凭 Cookie 拿到了简介，
但 yt-dlp 下载时一个 Cookie 都没带 → Anonymous 请求被拒。
"""
from __future__ import annotations

from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(BACKEND))

from app.core import ytdlp  # noqa: E402


def test_cookie_injected_for_bilibili(monkeypatch):
    monkeypatch.setattr("app.core.config.read_secret", lambda k: "SESSDATA=abc; buvid3=xyz" if k == "bilibili_cookie" else "")
    args = ytdlp._cookie_args_for("https://www.bilibili.com/video/BV1xx")
    assert args == ["--add-headers", "Cookie: SESSDATA=abc; buvid3=xyz"]


def test_cookie_not_cross_sent_to_other_platform(monkeypatch):
    monkeypatch.setattr("app.core.config.read_secret", lambda k: "SESSDATA=abc" if k == "bilibili_cookie" else "")
    # 抖音链接不该拿到 B站的 Cookie
    assert ytdlp._cookie_args_for("https://www.douyin.com/video/123") == []
    # 没配 Cookie 的平台也不该有参数
    assert ytdlp._cookie_args_for("https://example.com/video") == []


def test_cookie_header_sanitized(monkeypatch):
    monkeypatch.setattr(
        "app.core.config.read_secret",
        lambda k: "a=1\nEvil: header\r\nb=2" if k == "douyin_cookie" else "",
    )
    args = ytdlp._cookie_args_for("https://v.douyin.com/abc")
    assert len(args) == 2
    assert "\n" not in args[1] and "\r" not in args[1]


def test_build_cmd_includes_cookie(monkeypatch):
    monkeypatch.setattr("app.core.config.read_secret", lambda k: "SESSDATA=abc" if k == "bilibili_cookie" else "")
    cmd = ytdlp._build_cmd("yt-dlp", ["-f", "bestaudio"], "https://www.bilibili.com/video/BV1", True)
    assert "--add-headers" in cmd
    assert "Cookie: SESSDATA=abc" in cmd
    assert cmd[0] == "yt-dlp"
