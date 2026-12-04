"""v58：短 ASR 正文（<200 字）不该被误判为采集失败。

用户截图：原文区 77 字（ASR 转写成功），只因没装可选的 OCR，
整条被标成「采集失败 / 画面文字识别失败」。真相是 ASR 明明成功了，
只是没到 200 字的人为门槛。
"""
from __future__ import annotations

from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(BACKEND))

from app.workers.pipeline import _has_usable_text  # noqa: E402


def test_short_asr_text_is_usable():
    """ASR 转写的 77 字正文 → 有效，不该退回失败。"""
    assert _has_usable_text({"raw_text": "口播只有七十七个字" * 8, "asr": 1}) is True


def test_short_platform_desc_is_not_usable():
    """平台 SSR 的一句简介（非 ASR）→ 仍按 200 字门槛判无效。"""
    assert _has_usable_text({"raw_text": "分享文案，打开APP查看", "asr": 0}) is False


def test_long_text_usable_regardless_of_asr():
    assert _has_usable_text({"raw_text": "完整正文" * 60, "asr": 0}) is True


def test_empty_text_never_usable():
    assert _has_usable_text({"raw_text": "", "asr": 1}) is False
    assert _has_usable_text({}) is False


def test_ocr_skipped_branch_keeps_item_when_asr_text_exists(monkeypatch):
    """无视频源 + ASR 有短正文 → 走 ready，不退回 extract_failed。"""
    import app.workers.pipeline as pl

    calls: list[str] = []
    monkeypatch.setattr(pl, "_mark_raw_ready", lambda iid: calls.append("ready"))
    monkeypatch.setattr(pl, "_back_to_pending", lambda iid, detail: calls.append("failed"))
    monkeypatch.setattr(pl, "_stage", lambda *a, **k: None)
    item = {"id": 1, "raw_text": "短口播正文", "asr": 1, "platform": "web", "media_url": ""}
    monkeypatch.setattr(pl, "get_ingest_service", lambda: _FakeIngest(item))
    pl.handle_ocr(1)
    assert calls == ["ready"], calls


class _FakeIngest:
    def __init__(self, item=None):
        self.item = item

    def update_item(self, *a, **k):
        pass

    def get_item(self, iid):
        return self.item


def test_ytdlp_failure_is_download_not_no_voice():
    """yt-dlp 下载失败不该翻译成「没读到人声」——那是网络/源站问题。"""
    from app.core.failure_reason import explain

    r = explain("asr_failed", "yt-dlp 执行失败", status="extract_failed")
    assert r["title"] == "视频下载失败", r
    assert "代理" in r["advice"] or "链接失效" in r["advice"]
    assert "upload_media" in r["actions"]
