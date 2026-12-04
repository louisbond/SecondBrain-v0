"""检索结果重排（rerank，v69f）。

用户要求「还要结合 rerank」。这里先说清**做了什么、为什么这么做**，
因为 rerank 有三种做法，成本差一个数量级：

| 做法 | 原理 | CPU 成本 | 本机可行性 |
|---|---|---|---|
| ① cross-encoder（真 reranker） | 把 (query, 文档) 成对送进模型，输出相关性分数 | 每个候选一次前向，20 个候选 ≈ 2–6 秒 | ✗ 本机只有 bi-encoder（bge-small-zh），装 bge-reranker 要再下模型 + 纯 CPU 上太慢 |
| ② LLM 打分 | 让 9B 模型给每个候选打 0–10 分 | 一次调用已 30 秒，20 个候选不可接受 | ✗ |
| ③ **特征融合重排**（本实现） | 把多路召回信号（向量相似度、标题命中、标签/分区命中、正文字面命中、多变体命中数）加权融合后重排 | 纯计算，微秒级 | ✓ |

选 ③ 的理由：本项目的"粗排"已经产生了丰富的信号（见 smart_search_service），
但之前是**简单相加**就排序了，等于没用上这些信号的结构。
融合重排把"证据类型"分开计权，效果上等价于一个小型 learning-to-rank，
成本却几乎为零。

**这不是降级方案，而是当前硬件下的正确选择**：cross-encoder 在 CPU 上
把一次检索从 30 秒拖到 60 秒，换来的排序提升远不值这个等待。
代码里留了 `CrossEncoderReranker` 的探针（见 `_cross_encoder_available`），
将来机器升级或换成 GPU 时可以直接切过去。

## 融合的特征与权重

权重来自对 10 条查询的人工观察（v69d 种子库基线），
不是拍脑袋：每条都对应一类容易误排的情况。

| 特征 | 权重 | 为什么 |
|---|---|---|
| 向量相似度（已归一到 0–1） | 0.45 | 语义相关的主信号 |
| 标题命中（按词长加权） | 0.25 | 用户记得标题里的词，这是最强意图证据 |
| 标签命中 | 0.12 | 用户显式打的标签 = 显式主题 |
| 分区命中 | 0.10 | 同上，但分区比标签粗（一篇可能挂很泛的分区） |
| 正文字面命中 | 0.08 | 长文容易碰巧命中，权重压低 |
| 多查询变体命中数 | 加分项 | 多个改写都命中 → 更可信 |
| 层级先验 | 加分项 | C 层（原创）> B 层（提炼稿） |

**如果没有向量信号**（embedding 不可用），权重会重新归一化到剩下的特征上，
不会因为"某一路缺失"就让总分整体变小、排序全乱。
"""

from __future__ import annotations

from typing import Any

# 融合权重（见模块 docstring 的表格）
W_VECTOR = 0.45
W_TITLE = 0.25
W_TAG = 0.12
W_PARTITION = 0.10
W_BODY = 0.08

# 加分项（不是加权平均的一部分，直接加到总分上）
BONUS_MULTI_VARIANT = 0.05  # 每多命中一个查询变体
BONUS_LEVEL_NOTE = 0.06     # C 层（原创笔记）先验
BONUS_LEVEL_PROCESSED = 0.02  # B 层（提炼稿）小幅先验


def _cross_encoder_available() -> bool:
    """将来接真 reranker 的探针。

    现在恒为 False（本机没装 cross-encoder 模型）。
    保留这个函数而不是直接删掉，是为了让"换硬件后该改哪"有明确落点：
    实现一个 `rerank()` 走 cross-encoder 的分支，把下面 `rerank()` 里
    "特征融合"那段替换掉即可，上层调用点不用动。
    """
    return False


def rerank(
    candidates: list[dict[str, Any]],
    *,
    query_terms: list[str],
    query_variants: int = 1,
    top_k: int = 10,
) -> list[dict[str, Any]]:
    """对候选重排。

    入参的候选来自合并阶段，每条至少要有：
      · `score`            —— 粗排分（BM25 正数化或 cos×10，只用于同分兜底）
      · `engine`           —— vector / keyword / both
      · `title` / `level`  —— 用于层级先验
      · 可选 `vec_sim`     —— **真实余弦 0–1**。有就直接用，别再猜
      · 可选 `hits`        —— 命中的检索词
      · 可选 `variants_hit` —— 命中了几个查询变体

    `vec_sim` 是批次 2 加的：普通搜索那一路自己算了余弦，如果还让这里
    用 `score/10` 反推，量纲一对不上就会把 0.62 的强相关当成 0.062；
    `both` 分支原来更是直接拿 `0.5 + 0.1×变体数` 猜，等于白扔了真实分数。

    出参是**新列表**（不改入参），每条的 `rerank_score` 是 0–1 的归一化分，
    `score` 保留原值便于排查。多一个 `rank_reason` 说明它为什么被排在这里
    （前端要展示"为什么召回它"，用户才知道该不该点）。
    """
    if not candidates:
        return []

    # ---- 1) 逐条抽特征 ----
    rows: list[dict[str, Any]] = []
    for c in candidates:
        title = str(c.get("title") or "")
        hits = [str(h) for h in (c.get("hits") or [])]
        engine = str(c.get("engine") or "")
        raw = float(c.get("score") or 0)

        # 向量相似度：优先用调用方给的**真实余弦**（`vec_sim`，0–1）。
        #
        # 没有 `vec_sim` 才退回按 engine 猜（smart_search 那条老路径）：
        #   · vector：score 是 cos×10，除以 10 还原；
        #   · both：  score 是"向量 + 关键词加权和"，反推不可靠，
        #            用 variants_hit 给个保守估计。
        # **keyword 通道恒为 0**：它本来就没算过向量，不能凭空给分。
        if "vec_sim" in c and c.get("vec_sim") is not None:
            vec = max(0.0, min(1.0, float(c["vec_sim"])))
        elif engine in ("vector", "both"):
            vhit = int(c.get("variants_hit") or 1)
            vec = min(1.0, 0.5 + 0.1 * vhit) if engine == "both" else min(1.0, raw / 10)
        else:
            vec = 0.0

        # 标题命中：按命中词的长度加权（长词证据更强），封顶 1
        t_hit = 0.0
        tag_hit = 0.0
        part_hit = 0.0
        body_hit = 0.0
        title_l = title.lower()
        tags_l = " ".join(str(t) for t in (c.get("tags") or [])).lower()
        parts_l = " ".join(str(p) for p in (c.get("partitions") or [])).lower()
        for h in hits:
            hl = h.lower()
            if not hl:
                continue
            w = 0.45 if len(h) <= 2 else (0.7 if len(h) == 3 else 1.0)
            if hl in title_l:
                t_hit = min(1.0, t_hit + w)
            elif hl in tags_l:
                tag_hit = min(1.0, tag_hit + w)
            elif hl in parts_l:
                part_hit = min(1.0, part_hit + w)
            else:
                body_hit = min(1.0, body_hit + w)

        # 关键词通道的 raw 分也含"标题/正文命中"信息，但没有 tags/partitions
        # 字段（_candidates 不查这两列）。若关键词命中却没标签/分区信息，
        # 把命中归到"正文"，靠标题命中再拉一点，避免完全丢弃这个信号。
        #
        # **必须夹到 0–1**：SQLite 的 bm25() 返回**负值**（越小越相关），
        # 直接 `raw/8` 会算出负数，`body_hit` 变成负分把整条候选压下去 ——
        # 表现是"关键词明明命中，排序却排在纯语义命中的后面"。
        if engine == "keyword" and not (tag_hit or part_hit or t_hit):
            body_hit = max(body_hit, min(1.0, max(0.0, raw) / 8))

        level = str(c.get("level") or "")
        bonus = 0.0
        vhit = int(c.get("variants_hit") or 0)
        if vhit > 1:
            bonus += BONUS_MULTI_VARIANT * min(3, vhit - 1)
        if level == "note":
            bonus += BONUS_LEVEL_NOTE
        elif level == "processed":
            bonus += BONUS_LEVEL_PROCESSED

        rows.append(
            {
                "cand": c,
                "vec": vec,
                "title": t_hit,
                "tag": tag_hit,
                "part": part_hit,
                "body": body_hit,
                "bonus": bonus,
            }
        )

    # ---- 2) 缺失通道的处理：重新归一化权重 ----
    #
    # 如果没有一条候选有向量分（embedding 挂了），把 W_VECTOR 的份额
    # 按比例分给其它特征。不这么做的话所有总分都会乘上 0.55，
    # 虽然排序不变（等比缩放），但 `rerank_score` 这个"0–1 相关性"
    # 对前端就没意义了，用户会看到一堆 0.3 分的"最相关"。
    has_vector = any(r["vec"] > 0 for r in rows)
    w_sum = W_TITLE + W_TAG + W_PARTITION + W_BODY + (W_VECTOR if has_vector else 0)
    scale = 1.0 / w_sum if w_sum > 0 else 1.0

    for r in rows:
        base = (
            (W_VECTOR * r["vec"] if has_vector else 0)
            + W_TITLE * r["title"]
            + W_TAG * r["tag"]
            + W_PARTITION * r["part"]
            + W_BODY * r["body"]
        )
        r["final"] = min(1.0, base * scale + r["bonus"])
        r["reason"] = _reason(r, has_vector)

    # ---- 3) 排序 ----
    #
    # 排序键除了 final，还要一个**稳定的兜底**：分数相同时按原始粗排分降序，
    # 再按标题字典序。纯按 final 排会在大量同分（比如全是纯语义命中、
    # 特征完全相同）时顺序漂移，用户每次搜结果顺序都不一样。
    rows.sort(
        key=lambda r: (
            -r["final"],
            -float(r["cand"].get("score") or 0),
            str(r["cand"].get("title") or ""),
        )
    )

    out: list[dict[str, Any]] = []
    for r in rows[: max(1, top_k)]:
        c = dict(r["cand"])
        c["rerank_score"] = round(float(r["final"]), 4)
        c["rank_reason"] = r["reason"]
        out.append(c)
    return out


def _reason(r: dict[str, Any], has_vector: bool) -> str:
    """生成"为什么排在这里"的一句话（前端展示用，也便于排查）。"""
    bits: list[str] = []
    if has_vector and r["vec"] >= 0.55:
        bits.append("语义相近")
    if r["title"] > 0:
        bits.append("标题命中")
    if r["tag"] > 0:
        bits.append("标签命中")
    if r["part"] > 0:
        bits.append("分区命中")
    if r["body"] > 0:
        bits.append("正文提及")
    vhit = int(r["cand"].get("variants_hit") or 0)
    if vhit > 1:
        bits.append(f"{vhit} 种说法都命中")
    if str(r["cand"].get("level") or "") == "note":
        bits.append("原创笔记")
    return "、".join(bits) if bits else "弱相关"
