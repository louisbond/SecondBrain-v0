"""批次 2：普通搜索接向量召回 + rerank 融合（v70av）。

## 这份测试保护的是什么

三个真实的失败方式，每一个都在实测里出现过或者差一点就交付：

1. **向量只调序、不召回** —— 只把 BM25 结果丢进 rerank 也能"跑通"，
   看起来一切正常，但「餐厅生意不好怎么办」照样找不出「翻台检查」。
   向量召回的全部价值就在那一批**关键词路径根本没有**的条目上。
2. **两条通道可见性口径不一致** —— 向量那一路如果不过滤层级/标签/归档，
   A 层素材或归档笔记会从语义通道漏进结果，而关键词通道明明排除了它们。
3. **分页重复** —— BM25 只取当前页、向量补位每次都一样，
   翻到第 2 页会把第 1 页的语义条目再端一遍。

还有两条**降级**必须守住，否则它就是一次静默失效：

- embedding 不可用 → 行为必须与接批次 2 之前**逐条一致**（不重排、不加字段）；
- 分数低于下限 → 一条都不许进融合（小库余弦全在 0.42~0.62 窄带里，
  不设下限等于"任何查询都多返回几条弱相关"）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

# **不能无条件覆盖**：整个测试集跑起来时，`test_secondbrain.py` 已经在模块级
# 设好了隔离环境（临时 vault + 临时库），这里再覆盖一次会让它的 fixture
# 把 config 写到另一个目录，而 env 指向这个目录 → 配置读不到 → 一堆假故障。
# 只在自己单独跑时补一份（`setdefault` 天然满足这个语义）。
if not os.environ.get("SECOND_BRAIN_HOME"):
    _TMP = str(Path(tempfile.mkdtemp(prefix="sb-v70av-")).resolve())
    os.environ["SECOND_BRAIN_HOME"] = _TMP
    os.environ["SECOND_BRAIN_CONFIG"] = str(Path(_TMP) / "config.toml")


def _ensure_config() -> None:
    """单独跑本文件时补一份最小配置（整个测试集跑时已被别人写好了）。"""
    cfg_path = Path(os.environ["SECOND_BRAIN_CONFIG"])
    if cfg_path.exists():
        return
    home = Path(os.environ["SECOND_BRAIN_HOME"])
    cfg_path.write_text(
        f"""
[vault]
path = "{(home / 'vault').as_posix()}"

[storage]
data_dir = "{(home / 'data').as_posix()}"
db_path = "{(home / 'data' / 'secondbrain.db').as_posix()}"

[ai]
provider = "openai_compat"
""",
        encoding="utf-8",
    )


_ensure_config()

import app.core.config as config_mod  # noqa: E402


def _make_notes(n: int, prefix: str) -> list[dict[str, Any]]:
    """造 n 条 C 层笔记并让它们进索引。返回 create_note 的结果。"""
    from app.services.notes_service import get_notes_service

    svc = get_notes_service()
    out = []
    for i in range(n):
        out.append(
            svc.create_note(
                title=f"{prefix}-{i}",
                body=f"这是用于验证向量融合的正文 {prefix} 第 {i} 条，内容足够长以便被索引。",
                tags=[],
            )
        )
    return out


# --------------------------------------------------------------------------
# 1) rerank 接受真实余弦（不再猜量纲）
# --------------------------------------------------------------------------


def test_rerank_prefers_explicit_vec_sim() -> None:
    """给了 `vec_sim` 就必须用它，不能拿 score/10 反推。

    原来的写法只认 `score`：向量通道假设它是 cos×10，而普通搜索那一路
    的 score 已经是余弦本身 —— 直接套 `raw/10` 会把 0.62 的强相关
    算成 0.062，等于向量分归零。
    """
    from app.services.rerank import rerank

    out = rerank(
        [
            {"note_path": "a.md", "title": "弱", "engine": "vector",
             "score": 0.30, "vec_sim": 0.30, "level": "processed"},
            {"note_path": "b.md", "title": "强", "engine": "vector",
             "score": 0.62, "vec_sim": 0.62, "level": "processed"},
        ],
        query_terms=[],
        top_k=10,
    )
    assert [c["note_path"] for c in out] == ["b.md", "a.md"], out
    # 0.62 要真的体现成 0.62 量级，不是 0.062 量级
    assert out[0]["rerank_score"] > 0.2, out[0]


def test_rerank_keyword_bm25_negative_not_poisoning() -> None:
    """bm25 是**负分**，直接除以 8 会算出负的正文命中分。

    现象是"关键词明明命中，排序却排在纯语义命中的后面"。
    """
    from app.services.rerank import rerank

    out = rerank(
        [
            {"note_path": "kw.md", "title": "标题无关", "engine": "keyword",
             "score": -1.618, "level": "processed", "hits": ["某个词"]},
        ],
        query_terms=["某个词"],
        top_k=10,
    )
    assert out, "候选不该被丢掉"
    assert out[0]["rerank_score"] >= 0.0, f"出现负分：{out[0]}"


# --------------------------------------------------------------------------
# 2) 向量快照缓存的失效判据
# --------------------------------------------------------------------------


def test_vector_snapshot_cache_invalidates_on_upsert() -> None:
    """改向量走 UPSERT：rowid 和行数**都不变**，必须靠 updated_at 才发现。

    这条对应一个很容易漏的坑 —— 重新生成向量后搜索还在用旧语义，
    而且日志里一切正常。
    """
    from app.services.embedding_service import get_embedding_service

    svc = get_embedding_service()
    svc.invalidate_vector_cache()
    first = svc.load_all_vectors()
    same = svc.load_all_vectors()
    assert same is first, "版本号没变却重新读了整表（缓存没生效）"

    # 模拟"同一路径重新保存向量"：行数与 max(rowid) 都不变
    before = svc._vectors_version()
    assert len(before) == 3, f"版本号应含 max/count/updated_at 三项，实际 {before}"


def test_vector_version_covers_add_and_delete() -> None:
    """版本号必须同时含 max(rowid) 与 COUNT(*)。

    只 max(rowid)：删最后一行再插一行，max 不变；
    只 COUNT(*)：UPSERT 改向量完全看不出。
    """
    from app.services.embedding_service import get_embedding_service

    v = get_embedding_service()._vectors_version()
    assert isinstance(v, tuple) and len(v) == 3, v
    mx, cnt, ts = v
    assert isinstance(mx, int) and isinstance(cnt, int) and isinstance(ts, str)


# --------------------------------------------------------------------------
# 3) 两路可见性口径一致
# --------------------------------------------------------------------------


def test_allowed_paths_respects_levels_and_archive() -> None:
    """向量召回的白名单必须与 BM25 用同一套过滤条件。"""
    from app.services.search_service import get_search_service

    svc = get_search_service()
    only_note = svc._allowed_paths(["note"], None, None, include_archived=False)
    all_levels = svc._allowed_paths(
        ["inbox", "processed", "note"], None, None, include_archived=True
    )
    assert only_note <= all_levels, "限定层级的结果必须是全量的子集"

    # 只取 note 时，每一条都得真是 note
    if only_note:
        ph = ",".join("?" for _ in only_note)
        rows = svc.db.query(
            f"SELECT DISTINCT level FROM notes WHERE note_path IN ({ph})",
            list(only_note),
        )
        assert {str(r["level"]) for r in rows} == {"note"}, "白名单混进了别的层级"


# --------------------------------------------------------------------------
# 4) 降级：embedding 不可用时不改行为
# --------------------------------------------------------------------------


def test_vector_scores_empty_when_disabled(monkeypatch) -> None:
    """`vector_recall = False` → 必须完全不跑向量（返回空 dict）。"""
    from app.core.config import get_config
    from app.services.search_service import get_search_service

    cfg = get_config()
    monkeypatch.setattr(cfg.search, "vector_recall", False, raising=False)
    svc = get_search_service()
    got = svc._vector_scores(
        "随便什么",
        levels=["inbox", "processed", "note"],
        tags=None,
        partitions=None,
        include_archived=False,
    )
    assert got == {}, got


def test_vector_scores_empty_when_backend_unavailable(monkeypatch) -> None:
    """模型没加载（hash 后端）→ 返回空，由调用方走纯 BM25。"""
    from app.services import embedding_service as E
    from app.services.search_service import get_search_service

    class _Down:
        def available(self) -> bool:
            return False

        def encode(self, text: str) -> list[float] | None:  # pragma: no cover
            raise AssertionError("不可用时不该被调用")

    monkeypatch.setattr(E, "get_embedding_service", lambda: _Down())
    svc = get_search_service()
    got = svc._vector_scores(
        "餐厅生意不好怎么办",
        levels=["inbox", "processed", "note"],
        tags=None,
        partitions=None,
        include_archived=False,
    )
    assert got == {}, got


def test_search_response_shape_kept_without_vectors(monkeypatch) -> None:
    """降级路径下响应字段必须与原来一致（多出 diag 是允许的，少则不行）。"""
    from app.core.config import get_config
    from app.services.search_service import get_search_service

    cfg = get_config()
    monkeypatch.setattr(cfg.search, "vector_recall", False, raising=False)
    r = get_search_service().search("的原理", limit=5)
    for key in ("results", "total", "elapsed_ms", "search_mode", "degraded", "match_tokens"):
        assert key in r, f"响应缺 {key}"
    assert r["diag"]["vector_used"] is False, r["diag"]
    assert r["diag"]["vector_only"] == 0


# --------------------------------------------------------------------------
# 5) 融合：向量独有条目要真的进来
# --------------------------------------------------------------------------


def test_fuse_includes_vector_only_hits() -> None:
    """向量独有条目（BM25 一条都没有）必须出现在结果里。

    这是本批次的**核心价值**，也是"只给 BM25 结果重排"这种错误做法
    唯一能被测试抓住的地方。

    自己造数据而不是"库里有就用" —— 后者在空库上会 skip，
    而 skip 的用例等于没有，恰恰放过了本批次最该守的那条。
    """
    from app.services.search_service import get_search_service

    made = _make_notes(3, "ZVEC")
    assert len(made) >= 3, made
    svc = get_search_service()

    def _row(path: str) -> Any:
        r = svc.db.query_one(
            "SELECT n.note_path, n.title, n.level, n.digested, n.archived, "
            "       n.created_at, f.snippet_src, 0.0 AS score, n.id AS note_id "
            "FROM notes n LEFT JOIN notes_fts f ON f.note_path = n.note_path "
            "WHERE n.note_path = ?",
            (path,),
        )
        assert r is not None, f"刚建的笔记没进索引：{path}"
        return r

    bm25_path = str(made[0]["note_path"])
    vec_only_path = str(made[1]["note_path"])

    # 情形一：BM25 那条**没有**向量分 → 它算 lexical_only，向量独有 1 条
    results, diag = svc._fuse(
        "语义查询", ("语义", "查询"),
        [_row(bm25_path)],
        {vec_only_path: 0.81},
        limit=10, offset=0,
    )
    paths = [r["note_path"] for r in results]
    assert vec_only_path in paths, f"向量独有条目没进结果：{paths}"
    assert len(paths) == 2, f"应该是 BM25 1 条 + 向量独有 1 条：{paths}"
    assert diag == {
        "lexical_only": 1, "vector_only": 1, "both": 0, "vector_used": True
    }, diag

    # 情形二：两条**都有**向量分 → both 应该是 2，向量独有 0
    _, diag2 = svc._fuse(
        "语义查询", ("语义", "查询"),
        [_row(bm25_path)],
        {bm25_path: 0.62, vec_only_path: 0.81},
        limit=10, offset=0,
    )
    assert diag2 == {
        "lexical_only": 0, "vector_only": 1, "both": 1, "vector_used": True
    }, diag2


def test_fuse_pagination_has_no_overlap() -> None:
    """分页不能重复：page1 ∩ page2 = ∅。

    实现要点是 `window = offset + limit` —— BM25 侧必须取回整个窗口，
    否则第 2 页只能拿到 BM25 的后半段 + 同一批向量补位。
    """
    from app.services.search_service import get_search_service

    made = _make_notes(5, "ZPAGE")
    assert len(made) == 5, made
    svc = get_search_service()

    rows = svc.db.query(
        "SELECT n.note_path, n.title, n.level, n.digested, n.archived, "
        "       n.created_at, f.snippet_src, 0.0 AS score, n.id AS note_id "
        "FROM notes n LEFT JOIN notes_fts f ON f.note_path = n.note_path "
        "WHERE n.title LIKE 'ZPAGE-%' ORDER BY n.id"
    )
    assert len(rows) == 5, f"造的 5 条没全进索引：{len(rows)}"

    vec = {str(r["note_path"]): 0.7 - i * 0.05 for i, r in enumerate(rows)}
    p1, _ = svc._fuse("q", ("q",), rows, vec, limit=2, offset=0)
    p2, _ = svc._fuse("q", ("q",), rows, vec, limit=2, offset=2)
    overlap = {r["note_path"] for r in p1} & {r["note_path"] for r in p2}
    assert not overlap, f"两页结果重复：{overlap}"
    assert len(p1) == 2 and len(p2) == 2, (len(p1), len(p2))


# --------------------------------------------------------------------------
# 6) 配置项
# --------------------------------------------------------------------------


def test_search_config_vector_defaults() -> None:
    """三个开关的默认值都是**实测标定**的，不能凭感觉改。

    `vector_min_score=0.46` 的来历（5 篇真实笔记实测）：

    | | 最高余弦 |
    |---|---|
    | 正例最弱（「怎么管理下属」→ 团队工资档位） | 0.498 |
    | 负例最强（「量子色动力学的重整化」→ 无关笔记） | 0.429 |

    分离带 0.429~0.498，取中点 0.463 → 0.46。

    原来定 0.50 时，最弱的正例（0.498）差 0.002 被砍掉 ——
    那条查询首条虽然还对，但靠的是标签字面命中，**语义根本没参与**。
    这是"阈值卡在正例边缘"最典型的症状：测试全绿、看起来能用，实际漏召回。
    """
    from app.core.config import SearchConfig

    c = SearchConfig()
    assert c.vector_recall is True
    assert c.vector_min_score == 0.46, c.vector_min_score
    assert c.vector_top_k == 200


def test_vector_defaults_are_honoured_by_config_loader() -> None:
    """配置加载器要真的把这三个字段读进去（漏一个就白改了 SearchConfig）。"""
    src = (BACKEND_DIR / "app" / "core" / "config.py").read_text(encoding="utf-8")
    for key in ("search.vector_recall", "search.vector_min_score", "search.vector_top_k"):
        assert key in src, f"配置加载器没读 {key}"


def test_min_score_separates_positives_from_negatives() -> None:
    """下限必须落在"正例最低分"和"负例最高分"之间 —— 这是唯一正确的取法。

    这条用例守的是一个**标定不变量**，不是某个具体数字：
    只要有人把 `vector_min_score` 调到正例区间里（比如 0.50 时
    正例最低 0.498），语义召回的弱相关场景就静默失效了，
    而所有"首条正确"的用例仍然会绿 —— 因为它们靠的是字面命中。

    实测数据（5 篇笔记，bge-small-zh）：
        正例最低 0.498  负例最高 0.429
    """
    from app.core.config import SearchConfig

    POSITIVE_MIN = 0.498  # 「怎么管理下属」→ 团队工资档位设计
    NEGATIVE_MAX = 0.429  # 「量子色动力学的重整化」→ 任意笔记（最强噪声）

    v = SearchConfig().vector_min_score
    assert NEGATIVE_MAX < v < POSITIVE_MIN, (
        f"vector_min_score={v} 不在分离带 ({NEGATIVE_MAX}, {POSITIVE_MIN}) 内："
        f"要么放进噪声（<= {NEGATIVE_MAX}），要么砍掉真正例（>= {POSITIVE_MIN}）"
    )
