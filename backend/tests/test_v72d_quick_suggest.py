"""v72d：原创区关键词秒出建议（不调本地大模型）。"""
from __future__ import annotations

import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTES = ROOT / "app" / "api" / "routes" / "notes.py"
CLIENT = ROOT.parent / "frontend" / "src" / "api" / "client.js"


def test_quick_suggest_no_model_call(monkeypatch) -> None:
    """mode=keyword 必须完全绕过 analyze_quick（否则还是慢）。"""
    import asyncio

    from app.api.routes import notes

    def should_not_call(*_a, **_kw):
        raise AssertionError("keyword 模式绝不能调用本地模型")

    import app.providers.ai_service as ai_mod

    monkeypatch.setattr(ai_mod.AIService, "analyze_quick", should_not_call)

    req = notes.ArchiveSuggestRequest(
        title="外卖骑手", body="外卖骑手每天在城市里奔波，送餐路线和收入情况都值得记录。"
    )
    r = asyncio.run(notes.archive_suggest(req, mode="keyword"))
    assert r["engine"] == "keyword"
    assert isinstance(r["tags"], list)
    assert isinstance(r["partitions"], list)


def test_quick_suggest_is_fast() -> None:
    """真实调用必须毫秒级（含 jieba + 词表）。"""
    from app.services.quick_suggest import quick_suggest

    body = "成长树的思维逻辑需要整理。标签管理很重要，标签管理能帮我们找回笔记。"
    t0 = time.perf_counter()
    r = quick_suggest("思维逻辑", body)
    cost = time.perf_counter() - t0
    assert cost < 2.0, f"关键词建议不该超过 2 秒，实际 {cost:.2f}s"
    assert r["engine"] == "keyword"
    assert r["tags"] or r["new_tags"], "至少要给出标签候选"


def test_quick_suggest_filters_junk() -> None:
    from app.services.quick_suggest import quick_suggest

    r = quick_suggest("", "就是这样那个什么我们你们他们，因为这个所以然后还有。")
    assert r["tags"] == [], "停用词不能当标签"
    assert r["new_tags"] == [], "停用词不能当新标签"


def test_frontend_default_mode_is_keyword() -> None:
    src = CLIENT.read_text(encoding="utf-8")
    assert "mode = 'keyword'" in src, "主按钮默认必须秒出"
    assert "archive-suggest?mode=" in src
    # 契约测试仍要求 body 只有 title/body —— mode 必须走 query
    assert "archive-suggest', { title: t, body: b }" not in src


def test_backend_keeps_ai_mode() -> None:
    src = NOTES.read_text(encoding="utf-8")
    assert 'mode: str = "ai"' in src, "默认 ai 不能破坏其它调用方"
    assert 'if mode == "keyword"' in src
