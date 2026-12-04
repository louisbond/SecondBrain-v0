"""v74：归类建议走关键词路径，不烧 API 额度；其它 AI 能力不受影响。"""
from __future__ import annotations

from pathlib import Path

BE = Path(__file__).resolve().parent.parent


def _src(rel: str) -> str:
    return (BE / rel).read_text(encoding="utf-8")


def test_pipeline_suggest_uses_keyword_result() -> None:
    """采集后自动建议必须走关键词，不能再调 analyze_quick。"""
    src = _src("app/workers/pipeline.py")
    start = src.index("def handle_suggest(")
    body = src[start : src.index("def _enqueue_suggest(", start)]
    assert "quick_suggest_result(" in body, "自动建议仍在调模型"
    assert "analyze_quick(" not in body, "analyze_quick 调用没去掉"


def test_review_suggest_uses_keyword_result() -> None:
    """加工区生成标签只做归类，不能调含摘要的 analyze。"""
    src = _src("app/api/routes/review.py")
    i = src.index("tags: list[str] = []")
    body = src[i : src.index("@router.post", i)]
    assert "quick_suggest_result(" in body, "生成标签仍在调模型"
    assert "get_ai_service().analyze" not in body, "仍在调完整 analyze（含摘要）"
    assert 'engine = "keyword"' in body, "返回的引擎标记不对"


def test_keyword_result_matches_ai_contract() -> None:
    """关键词适配结果必须是 AIResult 同构，下游 _persist 不用改。"""
    import os
    import tempfile

    os.environ["SECOND_BRAIN_HOME"] = tempfile.mkdtemp(prefix="sb_v74_")
    from app.services.quick_suggest import quick_suggest_result

    r = quick_suggest_result(
        "外卖骑手与算法调度",
        "外卖骑手每天在城市里穿梭。平台算法调度决定了接单节奏。骑手、算法、调度都值得关注。" * 3,
    )
    assert r.ok, "有高频词时应该给出建议"
    assert r.provider == "keyword"
    assert all(isinstance(n, dict) and "name" in n for n in r.new_tags), (
        "new_tags 必须是 [{'name','reason'}]，与 AIResult 同构"
    )
    assert all(isinstance(n, dict) and "name" in n for n in r.new_partitions)
    assert isinstance(r.keywords, list)


def test_noise_words_are_filtered() -> None:
    """实测踩过的噪声词不能再混进新标签。"""
    import os
    import tempfile

    os.environ["SECOND_BRAIN_HOME"] = tempfile.mkdtemp(prefix="sb_v74_noise_")
    from app.services.quick_suggest import quick_suggest

    r = quick_suggest(
        "测试", "不得不说这件事值得关注，值得深入思考。不得不承认值得记录。" * 3
    )
    bad = {"不得不", "值得", "应该", "需要"}
    assert not (set(r["new_tags"]) & bad), f"仍有噪声词：{r['new_tags']}"


def test_other_ai_paths_untouched() -> None:
    """智能检索与周报仍走 AI，不能被这次分流误伤。"""
    search = _src("app/services/smart_search_service.py")
    assert "_with_activity(" in search, "智能检索的进度登记被误删"
    router = _src("app/api/routes/workbench.py")
    assert "get_ai_service()" in router, "AI 总结链路被误删"
