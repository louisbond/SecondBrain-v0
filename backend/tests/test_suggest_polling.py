"""v71ar：建议轮询窗口、loading 与 40 字门槛的源码契约。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT.parent / "frontend" / "src"
USE_SUGGEST = FE / "composables" / "review" / "useSuggest.js"


def test_poll_window_covers_local_model() -> None:
    """v58：v74 起建议走关键词秒出路径，轮询 2 秒/次、30 次窗口。"""
    src = USE_SUGGEST.read_text(encoding="utf-8")
    assert "const POLL_MS = 2000" in src
    assert "const MAX_TRIES = 30" in src
    assert "tries >= MAX_TRIES" in src
    assert "}, POLL_MS)" in src


def test_loading_not_released_after_enqueue() -> None:
    src = USE_SUGGEST.read_text(encoding="utf-8")
    start = src.index("const r = await reviewApi.suggest(id)")
    catch_at = src.index("} catch (e) {", start)
    assert "suggestLoading.value = false" not in src[start:catch_at], (
        "POST 秒回就解锁会让用户以为任务结束"
    )
    end = src.index("let tries = 0", catch_at)
    assert "clearTimer()" in src[catch_at:end]


def test_all_three_entries_require_40_chars() -> None:
    assert "< 40" in USE_SUGGEST.read_text(encoding="utf-8")
    assert "< 40" in (FE / "components" / "original" / "ComposeTaxonomy.vue").read_text(
        encoding="utf-8"
    )
    assert "< 40" in (FE / "composables" / "originalAutoSuggest.js").read_text(
        encoding="utf-8"
    )


def test_eta_wording_is_unified() -> None:
    # v58：关键词秒出，旧"1-3分钟看任务条"文案已废弃
    expected = "正在生成建议，通常几秒内出现在下方标签/分区行"
    assert expected in USE_SUGGEST.read_text(encoding="utf-8")
    assert expected in (ROOT / "app" / "api" / "routes" / "review.py").read_text(
        encoding="utf-8"
    )
