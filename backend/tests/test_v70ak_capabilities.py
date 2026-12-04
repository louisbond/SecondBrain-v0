"""批次 8：能力探测（`/api/capabilities`）。

锁住三件事：
1. 结构完整（前端按 key 取值，少一个键就是 `undefined` 判断错）；
2. **"不可用"必须是可解释的** —— 每个 false 都带一句人话 reason，
   否则前端只能显示"不可用"，用户还是不知道该装什么；
3. 某一段探测炸了不能拖垮整份结果。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.capabilities import collect  # noqa: E402

# 每个用例都用 force=True：`collect()` 默认有 30 秒进程内缓存，
# 不绕过的话第二个用例会读到第一个的结果（monkeypatch 就白打了）。

KEYS = ("version", "frontend_built", "asr", "ocr", "embedding", "llm", "vault", "queue")


def test_shape_is_complete() -> None:
    d = collect(force=True)
    for key in KEYS:
        assert key in d, f"缺少 {key}"
    # 每一项都必须是"可用性 + 原因"的形状
    for key in ("asr", "ocr", "embedding"):
        assert "available" in d[key]
        assert "reason" in d[key]
    assert "configured" in d["llm"]
    assert "writable" in d["vault"]


def test_reason_empty_when_available() -> None:
    """可用时 reason 必须是空串 —— 界面靠它决定要不要显示红字。"""
    d = collect(force=True)
    for key, flag in (
        ("asr", "available"),
        ("ocr", "available"),
        ("embedding", "available"),
        ("llm", "configured"),
        ("vault", "writable"),
    ):
        if d[key][flag]:
            assert d[key]["reason"] == "", f"{key} 可用但带了原因：{d[key]['reason']}"


def test_frontend_built_false_when_dist_missing(monkeypatch) -> None:
    monkeypatch.setattr("app.core.frontend_path.find_frontend_dist", lambda: None)
    assert collect(force=True)["frontend_built"] is False


def test_ocr_missing_package(monkeypatch) -> None:
    class _Svc:
        _engine_error = ""

        def available(self) -> bool:
            return False

    monkeypatch.setattr("app.services.ocr_service.get_ocr_service", lambda: _Svc())
    d = collect(force=True)
    assert d["ocr"]["available"] is False
    assert "rapidocr" in d["ocr"]["reason"]


def test_ocr_engine_init_failed(monkeypatch) -> None:
    """包在但引擎初始化失败（打包漏 config.yaml 就是这么静默失效的）。

    这种情况**必须报不可用** —— 只看"包能不能 import"会漏掉它，
    表现为「界面说 OCR 可用，实际一条画面文字都识别不出来」。
    """

    class _Svc:
        _engine_error = "config.yaml not found"

        def available(self) -> bool:
            return True

    monkeypatch.setattr("app.services.ocr_service.get_ocr_service", lambda: _Svc())
    d = collect(force=True)
    assert d["ocr"]["available"] is False
    assert "config.yaml" in d["ocr"]["reason"]


def test_embedding_hash_is_not_available(monkeypatch) -> None:
    """hash 是没模型时的兜底：流程能跑，但语义检索不可用，必须如实说。"""

    class _Svc:
        backend = "hash"

    monkeypatch.setattr(
        "app.services.embedding_service.get_embedding_service", lambda: _Svc()
    )
    d = collect(force=True)
    assert d["embedding"]["available"] is False
    assert "语义检索不可用" in d["embedding"]["reason"]


def test_embedding_onnx_is_available(monkeypatch) -> None:
    class _Svc:
        backend = "onnx"

    monkeypatch.setattr(
        "app.services.embedding_service.get_embedding_service", lambda: _Svc()
    )
    d = collect(force=True)
    assert d["embedding"]["available"] is True
    assert d["embedding"]["reason"] == ""


def test_llm_unconfigured(monkeypatch) -> None:
    """没有档案、provider 也不是 ollama → 未配置。

    这里必须连 provider 一起钉住：全量跑时前面的测试可能把全局配置换成
    另一个隔离 home（provider 是 ollama），光 patch `list_profiles`
    会得到 `configured=True`，单跑能过、全量就红。
    """
    import copy as _copy

    from app.core.config import get_config

    fake = _copy.deepcopy(get_config())
    fake.ai.provider = "openai_compat"
    monkeypatch.setattr("app.services.capabilities.get_config", lambda: fake)
    monkeypatch.setattr("app.core.ai_profiles.list_profiles", lambda: [])
    d = collect(force=True)
    assert d["llm"]["configured"] is False
    assert "设置" in d["llm"]["reason"]


def test_llm_configured_with_profile(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.core.ai_profiles.list_profiles",
        lambda: [{"id": "p1", "name": "x", "base_url": "https://x", "models": ["m"]}],
    )
    d = collect(force=True)
    assert d["llm"]["configured"] is True
    assert d["llm"]["profiles"] == 1


def test_one_block_failure_does_not_break_others(monkeypatch) -> None:
    """OCR 探测抛异常时，其它段必须是真实结果而不是空。"""

    def _boom() -> None:
        raise RuntimeError("模拟探测崩溃")

    monkeypatch.setattr("app.services.ocr_service.get_ocr_service", _boom)
    d = collect(force=True)
    assert d["ocr"]["available"] is False
    assert "探测失败" in d["ocr"]["reason"]
    assert d["version"]
    assert "writable" in d["vault"]
    assert "configured" in d["llm"]


def test_queue_block_has_limit_and_depth() -> None:
    d = collect(force=True)
    q = d["queue"]
    assert isinstance(q["limit"], int)
    assert q["asr_workers"] >= 1
    assert q["pending_items"] >= 0
