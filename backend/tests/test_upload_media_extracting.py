"""v71aq：补传视频转写期间必须停在 extracting，且状态机允许这些来源退回。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ITEMS = ROOT / "app" / "api" / "routes" / "items.py"
INGEST = ROOT / "app" / "services" / "ingest_service.py"


def test_upload_media_uses_extracting() -> None:
    src = ITEMS.read_text(encoding="utf-8")
    start = src.index("def upload_media")
    end = src.index('\n@router.post("/{item_id}/retry")', start)
    body = src[start:end]
    assert 'set_status="extracting"' in body, "补传视频不能再提前标成 extracted"
    assert 'set_status="extracted"' not in body, "旧状态会绕过 stageWatch，原文不会自动回显"


def test_extracting_reachable_from_retranscribe_sources() -> None:
    from app.services.ingest_service import VALID_TRANSITIONS

    for status in ("extracted", "extract_failed", "ai_failed", "pending_review"):
        assert "extracting" in VALID_TRANSITIONS[status], f"{status} 不能退回 extracting"
