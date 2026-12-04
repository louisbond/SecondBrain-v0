"""v58：生成建议秒出后，提示文案与轮询要跟上（用户"没作用、没进度条"）。"""
from __future__ import annotations

from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(BACKEND))


def test_suggest_message_matches_keyword_engine():
    """后端不该再说"本地模型1-3分钟"——v74 起是关键词秒出。"""
    src = (BACKEND / "app" / "api" / "routes" / "review.py").read_text(encoding="utf-8")
    assert "预计 1–3 分钟" not in src
    assert "几秒内出现" in src


def test_frontend_poll_is_fast():
    """10 秒轮询对秒出建议太钝 —— 必须 <=3 秒。"""
    p = BACKEND.parent / "frontend" / "src" / "composables" / "review" / "useSuggest.js"
    src = p.read_text(encoding="utf-8")
    assert "const POLL_MS = 2000" in src
    assert "1–3 分钟" not in src


def test_enqueue_failure_not_silently_swallowed():
    """入队失败必须抛给端点，不能 pass 后还返回 200"已排队"。"""
    src = (BACKEND / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    start = src.index("def _enqueue_suggest")
    chunk = src[start:start + 600]
    assert "except Exception:  # noqa: BLE001 - 建议只是锦上添花" not in chunk
    assert "get_queue().enqueue" in chunk
