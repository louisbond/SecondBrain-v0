"""v71ap：自动建议开启后，已有 ai_summary 的条目也要能重算建议。"""
from __future__ import annotations

from pathlib import Path

PIPELINE = Path(__file__).resolve().parent.parent / "app" / "workers" / "pipeline.py"


def test_handle_suggest_allows_recompute() -> None:
    src = PIPELINE.read_text(encoding="utf-8")
    start = src.index("def handle_suggest(")
    end = src.index("\ndef ", start + 10)
    body = src[start:end]
    assert "len(raw) < 40" in body, "空正文拦截必须保留"
    assert "ai_summary" not in body, "已有摘要不能再拦截重算（改回旧判定这条要红）"


def test_persist_suggestions_overwrites_old_rows() -> None:
    src = PIPELINE.read_text(encoding="utf-8")
    start = src.index("def _persist_suggestions(")
    end = src.index("\ndef ", start + 10)
    body = src[start:end]
    assert "DELETE FROM ai_suggestions" in body, "重算必须覆盖旧建议而不是追加"
