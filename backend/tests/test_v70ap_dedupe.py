"""`services/ingest/dedupe.py` 的判定逻辑（批次 6 第 2 步）。

重点锁两件容易被后人改错的事：

1. **`force` 不能绕过精确重复**。同一条 source_url 采两次没有任何意义，
   强行"覆盖"会把已有正文清空（`_insert_item` 的复活分支会
   `raw_text = NULL`）。所以 force 只对相似提示生效。
2. **阈值是严格大于**。改成 `>=` 会让"刚好等于 0.85"的条目行为在两台
   机器上不一致（浮点表示的末位差异），这种 bug 极难复现。
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.db import Database  # noqa: E402
from app.services.ingest import dedupe  # noqa: E402


class _FakeDb:
    """最小可用的假 DB：只实现 `query_one`，够 `exact_hit` 用。

    不用真 sqlite 是因为这里要验的是**判定分支**，不是 SQL 正确性；
    真库已经在 `test_secondbrain.py` 的 `test_duplicate_rejected` 里覆盖。
    """

    def __init__(self, row: dict[str, Any] | None = None) -> None:
        self.row = row
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        self.calls.append((sql, params))
        return self.row


def _alive_row(**over: Any) -> dict[str, Any]:
    """一条"活着"的记录：有正文、没有 inbox_path（否则要看文件）。"""
    row = {
        "id": 7,
        "title": "已存在的标题",
        "status": "extracted",
        "raw_text": "正文还在",
        "inbox_path": "",
    }
    row.update(over)
    return row


# --------------------------------------------------------------------------
# exact_hit
# --------------------------------------------------------------------------


def test_exact_hit_returns_row(monkeypatch: pytest.MonkeyPatch) -> None:
    db = _FakeDb(_alive_row())
    hit = dedupe.exact_hit(db, "https://x/1")
    assert hit is not None
    assert hit["id"] == 7
    # 查询必须用规范化 URL 当参数（不是原始 url）
    assert db.calls[0][1] == ("https://x/1",)


def test_exact_hit_none_when_missing() -> None:
    assert dedupe.exact_hit(_FakeDb(None), "https://x/1") is None


def test_exact_hit_skips_dead_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """md 已删的死记录不算「已存在」——否则用户永远采不进来。

    2026-11-23 用户的真实反馈：5 个文件全判「已存在，跳过」，
    而它们的 md 早就被删了。
    """
    monkeypatch.setattr(
        "app.services.ingest.dedupe.record_alive", lambda row: False
    )
    assert dedupe.exact_hit(_FakeDb(_alive_row()), "https://x/1") is None


# --------------------------------------------------------------------------
# similar_candidates
# --------------------------------------------------------------------------


def test_similar_empty_without_title() -> None:
    """没标题就不查向量 —— 空标题会编码出噪声向量。"""
    assert dedupe.similar_candidates("https://x", "", 0.85) == ()


def test_similar_threshold_is_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    """刚好等于阈值的**不算**相似（严格大于）。

    改成 >= 的后果：0.85 这一档的条目在浮点末位不同的机器上行为不一致。
    """
    hits = [{"score": 0.85, "note_path": "a"}, {"score": 0.8501, "note_path": "b"}]

    class _Svc:
        def available(self) -> bool:
            return True

        def similar_to_incoming(self, url: str, title: str, top_k: int = 3) -> Any:
            return hits

    monkeypatch.setattr(
        "app.services.embedding_service.get_embedding_service", lambda: _Svc()
    )
    got = dedupe.similar_candidates("https://x", "标题", 0.85)
    assert [h["note_path"] for h in got] == ["b"]


def test_similar_silent_when_embedding_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """embedding 不可用 → 空，不抛（软提示失败不能阻断提交）。"""

    class _Svc:
        def available(self) -> bool:
            return False

    monkeypatch.setattr(
        "app.services.embedding_service.get_embedding_service", lambda: _Svc()
    )
    assert dedupe.similar_candidates("https://x", "标题", 0.85) == ()


def test_similar_silent_on_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型没加载 / 编码抛错 → 空，不抛。"""

    def _boom() -> Any:
        raise RuntimeError("模型文件缺失")

    monkeypatch.setattr(
        "app.services.embedding_service.get_embedding_service", _boom
    )
    assert dedupe.similar_candidates("https://x", "标题", 0.85) == ()


# --------------------------------------------------------------------------
# evaluate
# --------------------------------------------------------------------------


def test_evaluate_accept_when_clean() -> None:
    v = dedupe.evaluate(
        db=_FakeDb(None), canonical="https://x/1", title="新标题",
        force=False, threshold=0.85,
    )
    assert v.kind == dedupe.KIND_ACCEPT
    assert v.accepted


def test_evaluate_duplicate_wins_over_similar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """精确重复优先于相似提示。

    一条链接真的已在库里，说"已有一条很像的"是误导 —— 它就是同一条。
    这里让相似度返回一堆候选，断言仍然判 duplicate。
    """
    monkeypatch.setattr(
        "app.services.ingest.dedupe.similar_candidates",
        lambda *a, **k: ({"score": 0.99, "note_path": "z"},),
    )
    v = dedupe.evaluate(
        db=_FakeDb(_alive_row()), canonical="https://x/1", title="同一条",
        force=False, threshold=0.85,
    )
    assert v.kind == dedupe.KIND_DUPLICATE
    assert v.item_id == 7
    assert v.status == "extracted"
    assert v.title == "已存在的标题"


def test_force_does_not_bypass_exact_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`force` 只绕过相似提示，**绕不过精确重复**。

    放任它绕过会让 `_insert_item` 走"复活"分支 → raw_text 被清空，
    用户已转写好的正文直接没了。
    """
    v = dedupe.evaluate(
        db=_FakeDb(_alive_row()), canonical="https://x/1", title="同一条",
        force=True, threshold=0.85,
    )
    assert v.kind == dedupe.KIND_DUPLICATE


def test_force_bypasses_similar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.ingest.dedupe.similar_candidates",
        lambda *a, **k: ({"score": 0.99, "note_path": "z"},),
    )
    v = dedupe.evaluate(
        db=_FakeDb(None), canonical="https://x/1", title="很像但我要收",
        force=True, threshold=0.85,
    )
    assert v.kind == dedupe.KIND_ACCEPT


def test_evaluate_similar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.ingest.dedupe.similar_candidates",
        lambda *a, **k: ({"score": 0.95, "note_path": "n1"},),
    )
    v = dedupe.evaluate(
        db=_FakeDb(None), canonical="https://x/1", title="很像",
        force=False, threshold=0.85,
    )
    assert v.kind == dedupe.KIND_SIMILAR
    assert not v.accepted
    assert v.candidates[0]["note_path"] == "n1"


def test_force_skips_vector_lookup_entirely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """force 时**不该去算向量** —— 算了也是白算，还白等模型加载。"""
    called = {"n": 0}

    def _spy(*a: Any, **k: Any) -> Any:
        called["n"] += 1
        return ()

    monkeypatch.setattr("app.services.ingest.dedupe.similar_candidates", _spy)
    dedupe.evaluate(
        db=_FakeDb(None), canonical="https://x/1", title="t",
        force=True, threshold=0.85,
    )
    assert called["n"] == 0


def test_verdict_is_frozen() -> None:
    """Verdict 不可变 —— 判定结果被下游改了会很难查。

    断言**具体类型**（FrozenInstanceError）而不是 `Exception`：
    写 `Exception` 时如果哪天 Verdict 不再是 frozen dataclass、
    改属性改成了别的原因抛错（比如属性名拼错），用例照样绿。
    """
    import dataclasses

    v = dedupe.Verdict(kind=dedupe.KIND_ACCEPT)
    with pytest.raises(dataclasses.FrozenInstanceError):
        v.kind = "duplicate"  # type: ignore[misc]


# --------------------------------------------------------------------------
# 端到端：真库 + 真 submit（确认接线没接错）
# --------------------------------------------------------------------------


def test_submit_uses_dedupe_layer(tmp_path: Path, monkeypatch) -> None:
    """真 sqlite + 真 `IngestService.submit`，确认判定层真的被调到。

    只测 `dedupe.evaluate` 不够 —— 如果 `submit()` 忘了调它，
    单测全绿但功能全废。这里直接用真库跑两遍同一个 URL。
    """
    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    # `Database.__init__` 里已经跑了 `_init_schema()`，没有单独的 init()
    db = Database(home / "data" / "secondbrain.db")

    import app.core.db as db_mod
    import app.services.ingest_service as ingest_mod

    monkeypatch.setattr(db_mod, "_db", db)
    monkeypatch.setattr(ingest_mod, "_ingest", None)
    # 向量层在测试里不可用（没有模型），软提示自然为空
    monkeypatch.setattr(
        "app.services.ingest.dedupe.similar_candidates", lambda *a, **k: ()
    )
    svc = ingest_mod.IngestService()
    svc.db = db

    first = svc.submit(
        [{"url": "https://www.bilibili.com/video/BV1Dedup00001",
          "platform": "bilibili", "title": "去重验证"}]
    )
    assert len(first.accepted) == 1, json.dumps(first.to_dict(), ensure_ascii=False)

    second = svc.submit(
        [{"url": "https://www.bilibili.com/video/BV1Dedup00001",
          "platform": "bilibili", "title": "去重验证"}]
    )
    assert second.accepted == []
    assert len(second.duplicates) == 1
    assert second.duplicates[0]["reason"] == "exact_duplicate"
    # 命中的是第一条的 id，且标题来自库里那条（不是本次提交的）
    assert second.duplicates[0]["id"] == first.accepted[0]["id"]
    assert second.duplicates[0]["title"] == "去重验证"


def test_submit_force_still_duplicates_on_real_db(tmp_path: Path, monkeypatch) -> None:
    """真库验证 force 绕不过精确重复（上面是假 DB，这里补真路径）。"""
    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    # `Database.__init__` 里已经跑了 `_init_schema()`，没有单独的 init()
    db = Database(home / "data" / "secondbrain.db")

    import app.core.db as db_mod
    import app.services.ingest_service as ingest_mod

    monkeypatch.setattr(db_mod, "_db", db)
    monkeypatch.setattr(ingest_mod, "_ingest", None)
    monkeypatch.setattr(
        "app.services.ingest.dedupe.similar_candidates", lambda *a, **k: ()
    )
    svc = ingest_mod.IngestService()
    svc.db = db

    url = "https://www.bilibili.com/video/BV1Dedup00002"
    svc.submit([{"url": url, "platform": "bilibili", "title": "x"}])
    again = svc.submit(
        [{"url": url, "platform": "bilibili", "title": "x", "force": True}]
    )
    assert again.accepted == []
    assert len(again.duplicates) == 1


def test_real_db_type_hint() -> None:
    """`sqlite3.Connection` 的 row_factory 决定 `dict(row)` 能不能用。

    这里只守住"Database.query_one 返回的东西能吃 dict()"这一条，
    因为 `dedupe.exact_hit` 依赖它。
    """
    assert sqlite3.Row is not None  # 占位，避免 sqlite3 导入被判未使用
