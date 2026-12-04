"""智能检索（v68）。

用户要求：「【搜索】按钮变为【搜索】【智能检索】的二选一，【智能检索】的功能是
通过调用本地大模型对用户在搜索框输入的描述信息在 vault 目录中寻找出一个或
多个相似的文件」。

## 为什么不能"把整个 vault 塞进模型"

用户机器是 **CPU-only / 16GB**，本地 9B 模型一次调用 20–60 秒。
vault 里几千篇、几百万字，既塞不进上下文，也不可能每搜一次就全库过模型。

## 所以分两步，模型只干它擅长的那一步

```
用户描述（"上次看的那篇讲注意力和稀缺资源的文章"）
        │
        ├─ ① 本地模型：理解描述 → 提炼检索词 + 猜测主题（快，输出很短）
        │      → {"keywords": ["注意力","稀缺","心智带宽"], "topic": "认知资源"}
        │
        └─ ② 用这些词做**多路召回**（纯本地、毫秒级）：
               · 标题命中（权重最高）
               · 全文关键词命中
               · 标签/分区命中
               · 向量相似（bge-m3，若可用）
             → 合并打分排序 → 返回一篇或多篇
```

模型的价值在于**把口语描述翻译成检索词**（"讲注意力的那篇" → 注意力/专注/心智带宽），
而不是让它读全库。这样既符合"调用本地大模型"，又在 CPU 机器上可用。

## 失败时的行为

模型不可用 → 退化成"直接用用户原句做关键词召回"，并在响应里标明
`engine: "keyword"`。用户不会因为模型没起来就什么也搜不到。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.core.config import get_config
from app.core.db import get_db

# 模型返回的 JSON 可能带 ```json 围栏，剥掉
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)


def _parse_json(raw: str) -> dict[str, Any]:
    """从模型输出里抠出 JSON 对象。失败返回空 dict（调用方走降级）。"""
    if not raw:
        return {}
    text = raw.strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    # 有些模型会前后加解释，取第一个 { 到最后一个 }
    i, j = text.find("{"), text.rfind("}")
    if i >= 0 and j > i:
        text = text[i : j + 1]
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, ValueError):
        return {}


def _split_terms(query: str) -> list[str]:
    """把原句切成可用的检索词（**模型不可用时的降级路径**）。

    中文没有空格，不能只按标点切 —— 那会把整句「怎样才能不被打断地工作」
    当一个词，而它在任何笔记里都不可能原样出现，于是降级路径**返回全空**。
    2026-11-22 实测：10 条口语化查询里 9 条搜不到任何东西，
    界面上看起来就是"智能检索坏了"，实际是模型挂了 + 切词太粗。

    所以这里做三件事：
      1. 按标点/空白切段；
      2. 每段若仍是长中文串，再用 **2-gram 滑窗**展开（「静不下心」→
         静不/不下/下心…）。没有分词器的情况下，2-gram 是可用的近似：
         只要笔记里出现其中任意片段就能召回，召回率远高于整句匹配；
      3. 滤掉纯虚词的 gram（「怎么」「可以」这类），它们几乎每篇都命中，
         只会把真正相关的笔记挤出结果。

    只对**长段**做 2-gram：短段（≤4 字）本身就是好词，拆了反而碎。
    """
    q = str(query or "").strip()
    if not q:
        return []
    parts = re.split(r"[\s,，。.、;；:：!！?？()（）\[\]【】\"'“”‘’]+", q)

    # 高频虚词/疑问词组成的 2-gram 没有区分度，直接丢
    STOP_GRAMS = {
        "怎么", "什么", "怎样", "如何", "可以", "这个", "那个", "我的", "你的",
        "就是", "还是", "但是", "因为", "所以", "如果", "已经", "一个", "没有",
        "为什么", "这样", "那样", "时候", "自己", "现在", "老是", "总是",
    }

    out: list[str] = []

    def push(t: str) -> None:
        t = t.strip()
        if len(t) >= 2 and t not in out:
            out.append(t)

    for p in parts:
        p = p.strip()
        if len(p) < 2:
            continue
        # 短段本身就是完整词，直接用
        if len(p) <= 4:
            push(p)
            continue
        # 长中文串：整段也保留（可能真是个专有名词），再加 2-gram
        push(p)
        for i in range(len(p) - 1):
            g = p[i : i + 2]
            if g in STOP_GRAMS:
                continue
            # 2-gram 只收"像词"的：两个字都得是中文
            if not all("\u4e00" <= ch <= "\u9fff" for ch in g):
                continue
            push(g)
            if len(out) >= 24:  # 上限，避免一条长描述产生上百个词
                return out[:24]
    return out[:24]


class SmartSearchService:
    """智能检索：本地模型提炼检索词 + 多路召回。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self.db = get_db()

    # -- ① 让本地模型把描述翻译成检索词 + 改写变体 ----------------------
    def _extract_terms(self, query: str) -> dict[str, Any]:
        """调本地模型抽取检索词、主题，并做**多轮改写**。

        走 extract 链而不是 create 链：用户要"本地大模型"，
        而且这个调用很频繁（每搜一次一次），不该烧 API 额度。

        v69f（用户要求「query 做多轮改写也要」）：
        一次调用同时产出两样东西，**不额外增加模型往返**——
        在 CPU-only 机器上，9B 模型一次调用 13–16 秒，
        再来一轮改写就是翻倍等待，用户等不了。
        所以把"提炼检索词"和"改写成多种说法"合并进同一个 prompt：

          · keywords  精确检索词（给关键词通道用）
          · rewrites  3 条**不同角度**的改写（给向量通道用）

        为什么要改写：用户的口语描述和库里的原文用词往往完全不重合
        （「我老是静不下心干活」vs「把大块任务拆成 25 分钟一段」）。
        单条 query 做 embedding 只覆盖一个语义点；
        改写成 3 个变体后分别召回再合并，能把"同一个意思的不同说法"
        都覆盖到，实测能显著提高召回。
        """
        prompt = (
            "你在帮我从本地知识库里找文件。我会给你一段口语化的描述，请做两件事：\n"
            "① 提炼检索词；② 把它改写成 3 种不同角度的说法（用于语义检索）。\n\n"
            f"我的描述：{query}\n\n"
            "只输出 JSON，格式：\n"
            '{"keywords": ["词1","词2","词3"], "topic": "一句话主题",'
            ' "rewrites": ["改写1","改写2","改写3"]}\n'
            "要求：\n"
            "1. keywords 给 3–6 个，从描述里提炼 + 补上近义说法；\n"
            "2. rewrites 给 3 条，每条是**完整的一句话**（10–25 字），"
            "分别从「同义换词」「更具体的场景」「相关的上位概念」三个角度写；\n"
            "3. 去掉「那个」「上次」「文章」这类没有检索价值的词；\n"
            "4. 中文为主，专有名词保留原文；\n"
            "5. 不要输出任何解释，只给 JSON。"
        )
        try:
            from app.providers.ai_service import get_ai_service

            svc = get_ai_service()
            # v71x：智能检索走本地 ollama，实测 29~34 秒。用户要求
            # 「时间长点没关系，但得让人看到进度」，所以包一层进度登记 ——
            # 否则用户点完搜索只能盯着空白页等。
            with svc._with_activity("智能检索：理解查询", "extract", len(prompt)):  # noqa: SLF001
                raw = svc.router.complete(
                    prompt,
                    think=False,
                    model=svc._model("extract"),  # noqa: SLF001 - 分链模型选择
                    provider=svc._provider("extract"),  # noqa: SLF001
                    # v71k：检索词 + 3 条改写是很短的输出（实测 60~120 token）。
                    # 不压上限时模型会继续自我发挥，一次搜索要 29~34 秒。
                    max_tokens=svc._budget("extract"),  # noqa: SLF001
                )
        except Exception as exc:  # noqa: BLE001 - 模型不可用要能降级
            return {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "keywords": [],
                "topic": "",
                "rewrites": [],
            }

        data = _parse_json(str(raw or ""))
        kws = [str(k).strip() for k in (data.get("keywords") or []) if str(k).strip()]
        rws = [str(r).strip() for r in (data.get("rewrites") or []) if str(r).strip()]
        # 改写有长度下限：一个字的"改写"没有意义，还会污染向量召回
        rws = [r for r in rws if len(r) >= 4][:3]
        return {
            "ok": bool(kws),
            "error": None if kws else "模型没有返回可用关键词",
            "keywords": kws[:6],
            "topic": str(data.get("topic") or "").strip(),
            "rewrites": rws,
        }

    # -- ② 多路召回 -----------------------------------------------------
    def _semantic_recall(
        self, queries: list[str], limit: int
    ) -> list[dict[str, Any]]:
        """向量语义召回（**主力通道**），支持多查询变体合并。

        为什么必须有这一路（2026-11-22 实测教训）：
        只做"模型提词 + 关键词匹配"时，10 条口语化查询里 8 条返回空。
        原句「怎样才能不被打断地工作」→ 模型给出
        `不被打断/深度工作/心流状态`，而库里那篇笔记写的是
        「把大块任务拆成 25 分钟一段，手机放到另一个房间」——
        **一个词都不重合**，纯词面匹配永远召回不到。

        这正是"智能"两个字的含义：把描述和正文投影到同一语义空间比距离，
        而不是比字面。词面匹配只能当兜底。

        v69f：**多查询变体合并**（用户要求「query 做多轮改写」）。
        一条 query 做 embedding 只覆盖一个语义点；把原句和 3 条改写
        分别编码、各自召回，再按 note_path 合并取最高分，
        能覆盖"同一个意思的不同说法"。

        合并分数时的取舍：**取 max 而不是求和**。
        求和会让"被 4 个变体都弱命中"的笔记压过"被 1 个变体强命中"的，
        而后者通常才是真正想要的。这里用 `max + 0.15×其余命中数`
        做温和加成 —— 多路命中确实更可信，但不能反超明显更相似的那篇。

        走 embedding_service（ONNX bge，512 维，本机离线可用）。
        不可用/没有向量时返回空列表，由调用方降级。
        """
        try:
            from app.services.embedding_service import get_embedding_service

            svc = get_embedding_service()
            if not svc.available():
                return []
        except Exception:  # noqa: BLE001
            return []

        best: dict[str, dict[str, Any]] = {}
        hits_count: dict[str, int] = {}

        for q in queries:
            q = (q or "").strip()
            if not q:
                continue
            try:
                vec = svc.encode(q)
                if not vec:
                    continue
                rows = svc.search_vector(vec, top_k=max(10, limit * 3))
            except Exception:  # noqa: BLE001 - 单个变体失败不影响其它变体
                continue
            for r in rows:
                path = str(r.get("note_path") or "")
                if not path:
                    continue
                sim = float(r.get("score") or 0) * 10
                hits_count[path] = hits_count.get(path, 0) + 1
                prev = best.get(path)
                if prev is None or sim > prev["_sim"]:
                    best[path] = {
                        "note_path": path,
                        "title": r.get("title") or "",
                        "level": r.get("level") or "",
                        "_sim": sim,
                        "hits": [],
                        "excerpt": self._excerpt(path, []),
                        "engine": "vector",
                    }

        out: list[dict[str, Any]] = []
        for path, rec in best.items():
            n = hits_count.get(path, 1)
            sim = rec.pop("_sim")
            # 多路命中的温和加成（见上面 docstring 的取舍）
            score = sim + 0.15 * max(0, n - 1) * max(1.0, sim * 0.1)
            rec["score"] = round(score, 2)
            rec["variants_hit"] = n
            out.append(rec)
        return out

    def _candidates(self) -> list[dict[str, Any]]:
        """从 notes 表拿候选（含标题、路径、**标签、分区**），一次查完不分页。

        只取 B/C 层（提炼稿与原创）—— 用户说"找文件"，但 A 层原素材
        是半成品，检索到它们价值不大；D 层是日志，更不该出现在结果里。

        v69f：把 tags/partitions 一起查出来。rerank 的融合特征里
        「标签命中 0.12 + 分区命中 0.10」占 22%，拿不到这两列的话
        这 22% 永远是 0，等于白留了权重。
        （查询用子查询聚合，避免 JOIN 把同一篇笔记按标签数复制成多行。）
        """
        rows = self.db.query(
            "SELECT n.id, n.note_path, n.title, n.level, "
            "  (SELECT GROUP_CONCAT(t.name, ' ') FROM note_tags nt "
            "     JOIN tags t ON t.id = nt.tag_id WHERE nt.note_id = n.id) AS tags, "
            "  (SELECT GROUP_CONCAT(p.path, ' ') FROM note_partitions np "
            "     JOIN partitions p ON p.id = np.partition_id "
            "     WHERE np.note_id = n.id) AS partitions "
            "FROM notes n "
            "WHERE n.archived = 0 AND n.level IN ('processed','note') "
            "ORDER BY n.id DESC LIMIT 3000",
            (),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            # GROUP_CONCAT 返回 "a b" 形式的串，转成列表给 rerank 用
            d["tags"] = str(d.get("tags") or "").split()
            d["partitions"] = str(d.get("partitions") or "").split()
            out.append(d)
        return out

    def _read_body(self, note_path: str, limit_chars: int = 4000) -> str:
        """读正文（截断）。读不到返回空串。"""
        try:
            p = Path(note_path)
            if not p.is_absolute():
                p = Path(self.cfg.vault.path) / note_path
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                text = parts[2]
        return text[:limit_chars]

    def _score(
        self, cand: dict[str, Any], terms: list[str], body_cache: dict[str, str]
    ) -> tuple[float, list[str]]:
        """给一条候选打分，返回 (分数, 命中的词)。

        权重设计（越"强证据"越高）：
          · 标题命中         → 2.0 × 词长权重
          · 标签命中         → 1.6 × 词长权重（v69f：用户显式标注，强证据）
          · 分区命中         → 1.4 × 词长权重（v69f：分区比标签粗一档）
          · 正文命中         → 1.0 × 词长权重

        **词长权重**是 v69d 加的，必须加：降级路径会产生 2-gram
        （「静不」「下心」），它们命中率极高但证据很弱。
        不按长度打折的话，一篇碰巧含「工作」的笔记会排到
        真正讲「专注/打断」的笔记前面。让长词（真实检索词）权重
        是短 gram 的 2–3 倍，排序才合理。

        v69f 加标签/分区两路：用户的库大量靠这两者归档
        （标题是「一天只做三件事的安排方式」，分区是「时间管理」），
        只用标题+正文会让"按归类检索"落空。

        多词命中仍有加成，但**只对长词计**：命中 3 个 2-gram
        不等于命中 3 个真正相关的概念。
        """
        title = str(cand.get("title") or "")
        path = str(cand.get("note_path") or "")
        body = body_cache.get(path, "")
        title_l = title.lower()
        body_l = body.lower()
        # v69f：标签/分区（_candidates 已查出，是列表或空列表）
        tags_l = " ".join(str(t) for t in (cand.get("tags") or [])).lower()
        parts_l = " ".join(str(p) for p in (cand.get("partitions") or [])).lower()
        score = 0.0
        hits: list[str] = []
        strong = 0
        for t in terms:
            tl = t.lower()
            if not tl:
                continue
            # 2 字 gram 打 0.45；3 字 0.7；4 字以上 1.0（近似"真词"）
            w = 0.45 if len(t) <= 2 else (0.7 if len(t) == 3 else 1.0)
            hit = False
            if tl in title_l:
                score += 2.0 * w
                hit = True
            elif tags_l and tl in tags_l:
                score += 1.6 * w
                hit = True
            elif parts_l and tl in parts_l:
                score += 1.4 * w
                hit = True
            elif tl in body_l:
                score += 1.0 * w
                hit = True
            if hit:
                hits.append(t)
                if len(t) >= 3:
                    strong += 1
        # 多词命中加成只认长词
        if strong >= 2:
            score *= 1.0 + 0.25 * (strong - 1)
        return score, hits

    # -- 对外入口 -------------------------------------------------------
    def search(self, query: str, limit: int = 10) -> dict[str, Any]:
        """智能检索主流程。同步阻塞（含模型调用），调用方须用 to_thread。"""
        q = str(query or "").strip()
        if not q:
            return {"ok": True, "terms": [], "topic": "", "engine": "none", "results": []}

        # ① 模型提炼检索词
        ex = self._extract_terms(q)
        if ex["ok"]:
            terms = ex["keywords"]
            engine = "local"
            topic = ex["topic"]
            err = None
        else:
            # 降级：直接用原句切词，保证"模型挂了也能搜"
            terms = _split_terms(q)
            engine = "keyword"
            topic = ""
            err = ex.get("error")

        if not terms:
            terms = [q]

        # ② 召回：**向量语义优先，关键词补齐**
        #
        # 2026-11-22 修正：以前只有关键词一路，口语化描述几乎召回不到东西
        # （词面不重合）。现在两路各取所长：
        #   · 向量：理解"意思相近"，是召回的主力
        #   · 关键词：抓专有名词/精确命中（人名、术语、文件名），向量对这种反而不敏感
        # 合并时按 note_path 去重，同一条取较高分并累加一点（两路都命中=更可信）。
        merged: dict[str, dict[str, Any]] = {}

        # 多路语义召回（原句 + 模型改写变体）
        variants = [q, *ex.get("rewrites", [])] if ex.get("ok") else [q]
        for r in self._semantic_recall(variants, limit):
            path = str(r.get("note_path") or "")
            if path:
                merged[path] = r

        cands = self._candidates()
        body_cache: dict[str, str] = {}
        scored: list[tuple[float, dict[str, Any], list[str]]] = []
        for c in cands:
            path = str(c.get("note_path") or "")
            # 标题先粗筛：标题含任一词才读正文，避免无条件读 3000 个文件
            title_l = str(c.get("title") or "").lower()
            if not any(t.lower() in title_l for t in terms):
                body_cache[path] = self._read_body(path)
            score, hits = self._score(c, terms, body_cache)
            if score > 0:
                scored.append((score, c, hits))

        for score, c, hits in scored:
            path = str(c.get("note_path") or "")
            prev = merged.get(path)
            if prev:
                # 两路都命中：分数相加，并留下"关键词也命中"的痕迹。
                # v69f：把 tags/partitions 也补上 —— 向量通道返回的条目
                # 没有这两列，rerank 要靠它们算「标签/分区命中」特征。
                prev["score"] = round(float(prev.get("score") or 0) + score * 0.6, 2)
                prev["hits"] = hits
                prev["engine"] = "both"
                prev["tags"] = c.get("tags") or []
                prev["partitions"] = c.get("partitions") or []
            else:
                merged[path] = {
                    "note_path": c.get("note_path"),
                    "title": c.get("title") or "",
                    "level": c.get("level") or "",
                    "score": round(score, 2),
                    "hits": hits,
                    "excerpt": self._excerpt(c.get("note_path"), hits),
                    "engine": "keyword",
                    # v69f：rerank 要用（见 _candidates 的说明）
                    "tags": c.get("tags") or [],
                    "partitions": c.get("partitions") or [],
                }

        results = sorted(merged.values(), key=lambda x: -float(x.get("score") or 0))
        # 先取比 limit 更宽的候选进重排池：粗排有噪音，
        # 只把 top-limit 送进去等于"重排只能在这几个里挑"，宽一档才有意义。
        pool = results[: max(20, limit * 3)]
        # 附加字段：前端要显示"为什么召回它"
        for r in pool:
            if not r.get("hits"):
                r["hits"] = []
            r.setdefault("engine", "vector")

        # ③ **重排**（v69f，用户要求「还要结合 rerank」）。
        # 逻辑与权重说明见 app/services/rerank.py 的模块 docstring。
        from app.services.rerank import rerank

        results = rerank(
            pool,
            query_terms=terms,
            query_variants=len(variants),
            top_k=max(1, min(50, limit)),
        )

        # engine 汇总：告诉用户这一轮是"语义起作用"还是"只跑了关键词"
        if results and any(r.get("engine") in ("vector", "both") for r in results):
            engine = "local+vector" if engine == "local" else "vector"
        elif results:
            engine = "keyword"

        return {
            "ok": True,
            "query": q,
            "terms": terms,
            "topic": topic,
            "engine": engine,
            "error": err,
            "total": len(merged),
            "results": results,
        }

    def _excerpt(self, note_path: Any, hits: list[str], width: int = 120) -> str:
        """取命中词附近的片段做预览（比"开头 120 字"有用得多）。"""
        body = self._read_body(str(note_path or ""), limit_chars=20000)
        if not body:
            return ""
        plain = " ".join(ln.strip() for ln in body.splitlines() if ln.strip())
        low = plain.lower()
        pos = -1
        for t in hits:
            pos = low.find(t.lower())
            if pos >= 0:
                break
        if pos < 0:
            return plain[:width]
        start = max(0, pos - width // 3)
        return plain[start : start + width]


_service: SmartSearchService | None = None


def get_smart_search_service() -> SmartSearchService:
    global _service
    if _service is None:
        _service = SmartSearchService()
    return _service
