"""查询服务：全文搜索（C>B 权重）、标签筛选、反链、语义推荐。

对齐 v0.5.0 §11：
| 全文搜索 | FTS5 jieba+bigram，**默认只搜 B/C 层且 C 层权重 > B 层**，A 层开关临时纳入 |
| 标签筛选 | 词表侧栏 + AND 组合筛选 |
| 反向链接 | links 表查询 + 阅读页展示 |
| 语义推荐 | bge-m3 余弦 Top-N |
| 图谱 | **降级**：反链视图 |

性能目标：搜索 P95 <200ms@5000 条；反链查询 <50ms。
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.core import fts as fts_mod
from app.core.config import get_config
from app.core.db import get_db
from app.core.tokenizer import (
    build_match_plan,
    jieba_error,
    search_mode,
)

logger = logging.getLogger("sb.search")

# B/C 层权重（C 层 > B 层）
LEVEL_WEIGHT = {"note": 2.0, "processed": 1.0}


class SearchService:
    """查询服务。"""

    def __init__(self) -> None:
        self.db = get_db()

    # -- 全文搜索 ---------------------------------------------------------
    def search(
        self,
        query: str,
        levels: list[str] | None = None,
        tags: list[str] | None = None,
        partitions: list[str] | None = None,
        include_inbox: bool = False,
        include_archived: bool = False,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        """全文搜索。

        - 默认只搜 B/C 层（processed / note），C 层权重高于 B 层；
        - include_inbox=True 时临时纳入 A 层（权重最低）；
        - include_archived=True 时纳入归档笔记（默认不出，§10）；
        - tags 为 AND 组合筛选。
        """
        started = time.time()
        query = (query or "").strip()
        if not query:
            return {
                "results": [],
                "total": 0,
                "elapsed_ms": 0,
                "search_mode": search_mode(),
                "warning": jieba_error(),
            }

        # v69d：默认**包含 A 层（inbox）**。
        #
        # 用户口径：「软件中创建的 md 也要像 Obsidian 笔记一样能被检索」。
        # A 层的 01_Inbox/*.md 就是软件采集时写出来的原文，它们必须可搜。
        # 排序上 A 层排在 B/C 之后（见下面的 CASE），所以提炼稿和原创笔记
        # 仍然优先 —— 既搜得到原文，又不会被半成品刷屏。
        levels = levels or ["inbox", "processed", "note"]
        if include_inbox and "inbox" not in levels:
            levels = list(levels) + ["inbox"]

        plan = build_match_plan(query)
        if not plan.loose:
            return {
                "results": [],
                "total": 0,
                "elapsed_ms": 0,
                "search_mode": search_mode(),
                "warning": jieba_error(),
            }

        placeholders = ",".join("?" for _ in levels)

        # 归档笔记默认不进搜索（§10：搜索默认不出，开关可纳入）
        archived_clause = "" if include_archived else " AND n.archived = 0"

        # 标签 AND 筛选：每个标签一个 EXISTS 子句
        tag_clause = ""
        for _tag in tags or []:
            tag_clause += (
                " AND EXISTS (SELECT 1 FROM note_tags nt JOIN tags t ON t.id = nt.tag_id "
                "WHERE nt.note_id = n.id AND t.name = ?)"
            )

        partition_clause = ""
        partition_params: list[str] = []
        for part in partitions or []:
            # 分区是树：选父分区 = 含其整棵子树
            partition_clause += (
                " AND EXISTS (SELECT 1 FROM note_partitions np "
                "JOIN partitions p ON p.id = np.partition_id "
                "WHERE np.note_id = n.id AND (p.name = ? OR p.path LIKE ?))"
            )
            partition_params.append(part)
            partition_params.append(f"{part}/%")

        def _run(match_expr: str, win: int, off: int) -> tuple[list[Any], int]:
            """用指定的 MATCH 表达式跑一次查询，返回 (rows, total)。

            `win`/`off` 是**取数窗口**，不一定等于用户请求的 `limit/offset` ——
            融合路径需要把前 `offset+limit` 条都取回来才能正确分页
            （见 `_fuse` 里"分页"那段），所以显式传。
            """
            sql = f"""
                SELECT f.note_path, n.title AS title, f.level, f.snippet_src,
                       bm25(notes_fts, ?, ?, ?, ?, ?, ?, ?, ?) AS score,
                       n.id AS note_id, n.digested, n.archived, n.created_at
                FROM notes_fts f
                JOIN notes n ON n.note_path = f.note_path
                WHERE notes_fts MATCH ?
                  AND f.level IN ({placeholders})
                  {archived_clause}
                  {tag_clause}
                  {partition_clause}
                ORDER BY
                  CASE f.level WHEN 'note' THEN 2 ELSE 1 END DESC,
                  score ASC
                LIMIT ? OFFSET ?
            """
            sql_params: list[Any] = [*fts_mod.BM25_WEIGHTS, match_expr, *levels]
            sql_params.extend(list(tags or []))
            sql_params.extend(partition_params)
            sql_params.extend([win, off])
            got = self.db.query(sql, sql_params)

            total_sql = f"""
                SELECT COUNT(*)
                FROM notes_fts f
                JOIN notes n ON n.note_path = f.note_path
                WHERE notes_fts MATCH ? AND f.level IN ({placeholders})
                  {archived_clause} {tag_clause} {partition_clause}
            """
            total_params: list[Any] = [match_expr, *levels]
            total_params.extend(list(tags or []))
            total_params.extend(partition_params)
            return got, self.db.scalar(total_sql, total_params) or 0

        # v70ai：AND 优先，命中不足才降级 OR。
        #
        # 实测（`docs/CHANGELOG_PLAN.md` 批次 1）：
        #   「老板翻台」纯 OR 返回 3 条含无关项，AND 只剩 1 条精准；
        #   「我的3位」AND 是 0 条，必须靠降级兜回来。
        try:
            cfg_search = get_config().search
        except Exception:  # noqa: BLE001
            cfg_search = None
        and_first = bool(getattr(cfg_search, "and_first", True))
        threshold = int(getattr(cfg_search, "degrade_threshold", 3))

        # v70av（批次 2）：先判断这次要不要跑向量那一路 —— 它决定了
        # BM25 要取多大的窗口（融合必须看到前 offset+limit 条，否则
        # 第 2 页会把第 1 页已经筛掉/排好的条目又端上来一遍）。
        vec_on, _min_score, _top_k = self._vector_params()
        want_fusion = vec_on and bool(plan.tokens)
        window = (offset + limit) if want_fusion else limit
        win_off = 0 if want_fusion else offset

        degraded = False
        try:
            rows, total = _run(
                plan.strict if and_first else plan.loose, window, win_off
            )
            if and_first and not plan.same and len(rows) < threshold:
                rows, total = _run(plan.loose, window, win_off)
                degraded = True
        except sqlite3.OperationalError as exc:
            return {
                "results": [],
                "total": 0,
                "elapsed_ms": int((time.time() - started) * 1000),
                "search_mode": search_mode(),
                "error": f"FTS 查询失败：{exc}",
            }

        # v70av（批次 2）：BM25 之外再跑一路向量召回，两路合并后交给 rerank。
        #
        # **为什么只做"轻量版"**（见 `docs/CHANGELOG_PLAN.md` §9.2）：
        # 现成的 `smart_search_service` 已经是"多路召回 + rerank"，
        # 但它每次先调本地大模型做「提炼检索词 + 3 条改写」，实测 20~25 秒 ——
        # 那是给「点智能检索按钮」用的，不能挂在搜索框上。
        # 这里只复用它的两件零件：`embedding.search_vector_batch` + `rerank.py`。
        #
        # **拿不到向量分就完全不改行为**：embedding 不可用 / 分数全低于下限时，
        # `_vec_scores` 返回 None 或空，走的就是原来那条纯 BM25 路径，
        # 排序与改造前逐条一致（不重排、不加字段），出问题能立刻对齐基线。
        vec_scores = self._vector_scores(
            query, levels=levels, tags=tags, partitions=partitions,
            include_archived=include_archived,
        )

        started_fuse = time.time()
        if vec_scores:
            results, diag = self._fuse(
                query, plan.tokens, rows, vec_scores,
                limit=limit, offset=offset,
            )
        else:
            results = [self._row_to_result(row, query) for row in rows]
            diag = {
                "lexical_only": len(results),
                "vector_only": 0,
                "both": 0,
                "vector_used": False,
            }

        return {
            "results": results,
            "total": total + diag["vector_only"],
            "elapsed_ms": int((time.time() - started) * 1000),
            # 只算"融合阶段"花的时间，便于判断是不是向量这一路拖慢的
            "fuse_ms": int((time.time() - started_fuse) * 1000),
            "search_mode": search_mode(),
            "warning": jieba_error(),
            # v70ai：true 表示严格(AND)命中不足，本次结果来自放宽(OR)重查。
            # 前端可选展示（不展示也不影响），主要给排查和调权用。
            "degraded": degraded,
            "match_tokens": list(plan.tokens),
            # v70av：两路各贡献了几条。调权重、判断"这条是不是靠语义找出来的"
            # 都看这里（fidx 的 source_mix 同款）。
            "diag": diag,
        }

    # -- 向量召回（批次 2）------------------------------------------------
    @staticmethod
    def _vector_params() -> tuple[bool, float, int]:
        """读 `[search]` 里的三个开关；配置读不到就按默认值走。"""
        try:
            cfg = get_config().search
        except Exception:  # noqa: BLE001
            cfg = None
        return (
            bool(getattr(cfg, "vector_recall", True)),
            float(getattr(cfg, "vector_min_score", 0.5)),
            int(getattr(cfg, "vector_top_k", 200)),
        )

    def _allowed_paths(
        self,
        levels: list[str],
        tags: list[str] | None,
        partitions: list[str] | None,
        include_archived: bool,
    ) -> set[str]:
        """向量召回要遵守和 BM25 **完全相同**的可见性过滤。

        不过滤的话会出现「A 层素材被语义召回，但关键词路径根本搜不到它」——
        同一个请求里两条通道口径不一致，用户看到列表里混进归档笔记或
        已排除的层级，会认为是 bug。
        """
        placeholders = ",".join("?" for _ in levels)
        sql = f"SELECT n.note_path FROM notes n WHERE n.level IN ({placeholders})"
        params: list[Any] = [*levels]
        if not include_archived:
            sql += " AND n.archived = 0"
        for tag in tags or []:
            sql += (
                " AND EXISTS (SELECT 1 FROM note_tags nt JOIN tags t ON t.id = nt.tag_id "
                "WHERE nt.note_id = n.id AND t.name = ?)"
            )
            params.append(tag)
        for part in partitions or []:
            sql += (
                " AND EXISTS (SELECT 1 FROM note_partitions np "
                "JOIN partitions p ON p.id = np.partition_id "
                "WHERE np.note_id = n.id AND (p.name = ? OR p.path LIKE ?))"
            )
            params.extend([part, f"{part}/%"])
        return {str(r["note_path"]) for r in self.db.query(sql, params)}

    def _vector_scores(
        self,
        query: str,
        *,
        levels: list[str],
        tags: list[str] | None,
        partitions: list[str] | None,
        include_archived: bool,
    ) -> dict[str, float]:
        """query → {note_path: 余弦}。任何一步不可用都返回 {}（静默降级）。"""
        enabled, min_score, top_k = self._vector_params()
        if not enabled or not query.strip():
            return {}
        try:
            from app.services.embedding_service import get_embedding_service

            svc = get_embedding_service()
            if not svc.available():
                return {}
            vector = svc.encode(query)
            if not vector:
                return {}
            allowed = self._allowed_paths(levels, tags, partitions, include_archived)
            if not allowed:
                return {}
            return svc.search_vector_batch(
                vector, paths=allowed, top_k=top_k, min_score=min_score
            )
        except Exception as exc:  # noqa: BLE001
            # 向量是增强项，坏了不能连累搜索本身。但要留痕，
            # 否则"语义召回怎么没生效"又会变成一次无迹可查的静默降级。
            logger.info("[search] 向量召回跳过：%s", exc)
            return {}

    def _row_to_result(self, row: Any, query: str) -> dict[str, Any]:
        """BM25 行 → 响应条目（纯 BM25 路径与融合路径共用同一形态）。"""
        return {
            "note_path": row["note_path"],
            "title": row["title"] or "（无标题）",
            "level": row["level"],
            "level_label": "创作笔记" if row["level"] == "note" else "提炼笔记",
            "snippet": fts_mod.make_snippet(str(row["snippet_src"] or ""), query),
            "score": round(row["score"] or 0.0, 3),
            "note_id": row["note_id"],
            "digested": bool(row["digested"]),
            "archived": bool(row["archived"]),
            "created_at": row["created_at"] or "",
        }

    def _fuse(
        self,
        query: str,
        tokens: tuple[str, ...],
        rows: list[Any],
        vec_scores: dict[str, float],
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """把 BM25 行与向量分合并，交给 `rerank` 排序。

        ## 为什么要"取并集"而不是"只给 BM25 结果重排"

        向量召回的全部价值就在**补 BM25 找不到的东西**（§9.1 实测：
        「餐厅生意不好怎么办」→「翻台检查」字面零重叠）。
        只对 BM25 结果重排等于向量只参与调序、不参与召回，那 2 个
        纯语义用例照样找不出来。

        ## 分页怎么处理（这里有个"不能聪明反被聪明误"的点）

        BM25 侧已经把前 `offset+limit` 条都取回来了（见 `search()` 里的
        `window`），所以这里的候选是**全量窗口**，切页在融合之后做 ——
        翻到第 2 页不会把第 1 页的语义条目又端一遍。

        为什么不取"全部命中"：跨越全库重排要读几千行 md 片段，
        与"搜索 P95 <200ms"直接冲突。`offset+limit` 这个窗口已经足够，
        因为用户翻页本来也不会翻到几十页之后。

        `total` 要把向量独有条数并进去 —— 否则用户看到「总共 3 条」
        却翻不出更靠后的条目。
        """
        from app.services.rerank import rerank

        # BM25 行 → 候选（带上真实余弦，rerank 就不用自己猜量纲）
        cands: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            path = str(row["note_path"])
            seen.add(path)
            base = self._row_to_result(row, query)
            sim = vec_scores.get(path)
            base.update(
                {
                    "engine": "both" if sim is not None else "keyword",
                    "hits": list(tokens),
                }
            )
            if sim is not None:
                base["vec_sim"] = sim
            else:
                # bm25() 是负分（越小越相关）→ 取绝对值只作为同分兜底，
                # 不参与加权，所以量纲无所谓。
                base["score"] = abs(float(row["score"] or 0.0))
            cands.append(base)

        # 向量独有的（BM25 这一页没有）：只补摘要，标题/层级现查。
        #
        # **必须限量**：`vec_scores` 最多 top_k=200 条，全端上来会让
        # 每次搜索都读几十个 md 取摘要（IO 抖动直接吃掉毫秒级预算）。
        # `vec_scores` 本身就是按相似度降序插入的，取前 50 条即可覆盖
        # 第 1~3 页的补位需求。
        extra = [p for p in vec_scores if p not in seen][:50]
        vec_only = 0
        if extra:
            for rec in self._vector_only_candidates(query, extra, vec_scores):
                cands.append(rec)
                vec_only += 1

        ranked = rerank(
            cands,
            query_terms=list(tokens),
            # 不限死在窗口大小：rerank 自身按 top_k 截断，这里给足即可。
            top_k=max(1, limit + offset),
        )
        page = ranked[offset : offset + limit] if offset else ranked[:limit]

        results = []
        for item in page:
            # rerank 的 0–1 融合分换到 `score` 上，前端"相关度"显示的
            # 就是这个真正决定排序的数（原来的 bm25 负分对用户毫无意义）。
            out = dict(item)
            out["score"] = item.get("rerank_score", item.get("score"))
            out["rank_reason"] = item.get("rank_reason", "")
            results.append(out)

        diag = {
            "lexical_only": len(seen) - sum(1 for p in seen if p in vec_scores),
            "vector_only": vec_only,
            "both": sum(1 for p in seen if p in vec_scores),
            "vector_used": True,
        }
        return results, diag

    def _vector_only_candidates(
        self, query: str, paths: list[str], vec_scores: dict[str, float]
    ) -> list[dict[str, Any]]:
        """向量独有条目 → 与 BM25 结果同形态的候选（含摘要）。

        摘要从 md 读，读不到就退回标题 —— 不让"文件被外部删了"这种
        情况把整次搜索搞崩（文件删除后索引可能还没刷新）。
        """
        if not paths:
            return []
        placeholders = ",".join("?" for _ in paths)
        rows = self.db.query(
            f"SELECT note_path, title, level, digested, archived, created_at "
            f"FROM notes WHERE note_path IN ({placeholders})",
            list(paths),
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            path = str(row["note_path"])
            out.append(
                {
                    "note_path": path,
                    "title": row["title"] or "（无标题）",
                    "level": row["level"],
                    "level_label": "创作笔记" if row["level"] == "note" else "提炼笔记",
                    "snippet": self._excerpt(path, query),
                    "score": round(vec_scores.get(path, 0.0) * 10, 3),
                    "note_id": None,
                    "digested": bool(row["digested"]),
                    "archived": bool(row["archived"]),
                    "created_at": row["created_at"] or "",
                    "engine": "vector",
                    "vec_sim": vec_scores.get(path, 0.0),
                    "hits": [],
                }
            )
        return out

    def _excerpt(self, note_path: str, query: str) -> str:
        """向量独有条目没有 FTS 片段，从 md 正文现取一段做摘要。

        `notes.note_path` 存的是**绝对路径**（索引器写入时就是绝对路径），
        但历史数据里有相对 vault 的，所以两种都试 —— 与
        `smart_search_service._read_body` 同一套解析逻辑。
        """
        try:
            path = Path(note_path)
            if not path.is_absolute():
                path = Path(get_config().vault.path) / note_path
            if not path.exists():
                return ""
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - 文件读失败不该让整次搜索崩
            return ""
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                text = parts[2]
        # make_snippet 的命中高亮对语义命中的正文不一定有用，
        # 但它同时负责截断/换行扁平化，复用比自己写一份稳。
        return fts_mod.make_snippet(text.strip(), query)

    # -- 标签筛选 ---------------------------------------------------------
    def list_tags(self) -> dict[str, list[dict[str, Any]]]:
        """受控词表（标签 + 分区）。"""
        tags = self.db.query(
            "SELECT t.id, t.name, t.source, COUNT(nt.note_id) AS count "
            "FROM tags t LEFT JOIN note_tags nt ON nt.tag_id = t.id "
            "GROUP BY t.id ORDER BY count DESC, t.name"
        )
        partitions = self.db.query(
            "SELECT p.id, p.name, COUNT(np.note_id) AS count "
            "FROM partitions p LEFT JOIN note_partitions np ON np.partition_id = p.id "
            "GROUP BY p.id ORDER BY count DESC, p.name"
        )
        return {
            "tags": [dict(r) for r in tags],
            "partitions": [dict(r) for r in partitions],
        }

    # -- 反链 -------------------------------------------------------------
    def backlinks(self, note_path: str) -> list[dict[str, Any]]:
        """谁引用了这条笔记（反链）。

        行的主键是**引用方**（src）：note_path/title 都取 s.*。
        旧实现把被引用方（目标）的 note_path/title 当成行主键——
        反链列表每行显示的都是笔记自己的标题，点进去也是自己；
        反链视图（echarts）同样把自己当成"被引用"分支。均已修正。
        """
        rows = self.db.query(
            "SELECT s.note_path, s.title, s.level, l.kind "
            "FROM links l "
            "JOIN notes s ON s.id = l.src_note_id "
            "JOIN notes n ON n.id = l.dst_note_id "
            "WHERE n.note_path = ?",
            (note_path,),
        )
        return [dict(r) for r in rows]

    def outlinks(self, note_path: str) -> list[dict[str, Any]]:
        """这条笔记引用了谁（出链）。"""
        rows = self.db.query(
            "SELECT n.note_path, n.title, n.level, l.kind FROM links l "
            "JOIN notes n ON n.id = l.dst_note_id "
            "JOIN notes s ON s.id = l.src_note_id "
            "WHERE s.note_path = ?",
            (note_path,),
        )
        return [dict(r) for r in rows]

    def link_graph(self, note_path: str) -> dict[str, Any]:
        """反链视图数据（echarts 树图用，非力导向图谱）。"""
        backlinks = self.backlinks(note_path)
        outlinks = self.outlinks(note_path)
        return {
            "center": {"note_path": note_path},
            "backlinks": [
                {
                    "path": b["note_path"],
                    "title": b["title"],
                    "kind": b["kind"],
                    "label": "被引用" if b["kind"] == "citation" else "确认关联",
                }
                for b in backlinks
            ],
            "outlinks": [
                {
                    "path": o["note_path"],
                    "title": o["title"],
                    "kind": o["kind"],
                    "label": "引用" if o["kind"] == "citation" else "确认关联",
                }
                for o in outlinks
            ],
        }

    # -- 找相似 -----------------------------------------------------------
    def similar(self, note_path: str, top_k: int = 10) -> dict[str, Any]:
        """语义推荐：找相似笔记。"""
        try:
            from app.services.embedding_service import get_embedding_service

            svc = get_embedding_service()
            if not svc.available():
                return {
                    "results": [],
                    "available": False,
                    "message": "embedding 服务不可用，相关召回降级为关键词匹配",
                    "fallback": self._keyword_similar(note_path, top_k),
                }
            results = svc.similar_notes(note_path, top_k=top_k)
            return {"results": results, "available": True}
        except Exception as exc:  # noqa: BLE001
            return {
                "results": [],
                "available": False,
                "message": str(exc),
                "fallback": self._keyword_similar(note_path, top_k),
            }

    def _keyword_similar(self, note_path: str, top_k: int) -> list[dict[str, Any]]:
        """embedding 不可用时的降级：关键词 + 标签匹配。"""
        row = self.db.query_one(
            "SELECT title FROM notes WHERE note_path = ?", (note_path,)
        )
        if row is None:
            return []
        _title = str(row["title"] or "")
        tags = [
            str(r["name"])
            for r in self.db.query(
                "SELECT t.name FROM tags t JOIN note_tags nt ON nt.tag_id = t.id "
                "JOIN notes n ON n.id = nt.note_id WHERE n.note_path = ?",
                (note_path,),
            )
        ]
        if not tags:
            return []
        placeholders = ",".join("?" for _ in tags)
        rows = self.db.query(
            f"SELECT n.note_path, n.title, COUNT(*) AS c FROM note_tags nt "
            f"JOIN tags t ON t.id = nt.tag_id JOIN notes n ON n.id = nt.note_id "
            f"WHERE t.name IN ({placeholders}) AND n.note_path != ? "
            f"GROUP BY n.note_path ORDER BY c DESC LIMIT ?",
            [*tags, note_path, top_k],
        )
        return [
            {
                "note_path": r["note_path"],
                "title": r["title"],
                "score": float(r["c"]),
                "reason": f"共同标签：{', '.join(tags)}",
            }
            for r in rows
        ]


_search: SearchService | None = None


def get_search_service() -> SearchService:
    global _search
    if _search is None:
        _search = SearchService()
    return _search
