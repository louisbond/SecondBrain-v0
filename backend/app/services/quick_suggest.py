"""原创区「关键词秒出」建议：纯本地规则，不调任何模型。

v72d（用户 2026-12-03）：「生成建议」原来死等本机 ollama 45–160 秒，
用户要一个不用大模型、秒出的路径。这里用 jieba 分词 + 数据库里的
受控词表（tags / partitions）做共现打分：

  · 命中受控标签 → 直接给已有标签（用户点一下就采纳，不产生新词）
  · 命中分区名/路径各段 → 给分区候选（原关键词兜底完全没有分区）
  · 未命中词表的高频词 → 作为「新标签」候选，但要过滤停用词/纯数字

只算不写；毫秒级，无网络调用、无模型锁。
"""
from __future__ import annotations

import re
from typing import Any

# 常见无意义词：只做最小集合，避免把「这个」「我们」当成标签建议。
_STOP = {
    "这个", "那个", "我们", "你们", "他们", "自己", "什么", "怎么", "可以", "因为",
    "所以", "但是", "然后", "还有", "就是", "不是", "没有", "一个", "一些", "现在",
    "今天", "昨天", "明天", "时候", "问题", "东西", "事情", "这样", "那样", "非常",
    "已经", "可能", "觉得", "知道", "看到", "开始", "继续", "通过", "进行", "使用",
    # v74：实测补齐 —— 这些高频词曾被当成「新标签」候选，但做标签毫无意义
    "不得不", "值得", "应该", "需要", "一定", "很多", "更加", "比较", "其实",
    "只是", "还是", "并且", "以及", "对于", "关于", "其中", "之后", "之前", "一下",
    "这种", "那种", "有些", "所有", "整个", "首先", "最后", "总之", "比如", "例如",
    "如何", "为什么", "是否", "能够", "不会", "不要", "只能",
}

_WORD_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_\-]{1,19}$")

# 纯动词/副词不该当标签（标签应是名词性概念）。小词表即可，宁缺毋滥。
_NOT_TAG = {
    "值得", "不得不", "必须", "应该", "需要", "能够", "可以", "正在", "已经",
    "仍然", "突然", "终于", "慢慢", "快速", "轻轻", "直接", "只", "再", "又",
    # v58：用户实测建议全是"这边/加油/yeah/ha/花生/出来/有点/正面"这类
    # 口语碎片 —— 高频但毫无标签价值。标签应是能概括主题的概念，
    # 不是转写稿里反复出现的语气词。宁可少给，也别给一堆垃圾让人逐条删。
    "这边", "那边", "这里", "那里", "加油", "出来", "有点", "正面",
    "反面", "这样", "那样", "一下", "一点", "大家", "我们", "你们", "他们",
    "一个", "两个", "这个", "那个", "真的", "其实", "就是", "然后", "所以",
    "因为", "但是", "如果", "虽然", "而且", "还有", "不是", "没有", "觉得", "知道", "看到", "听到", "说到", "来看", "告诉", "花生", " yeah", "yeah", "hello", "okay", "well", "just", "like", "got",
    "嗯", "啊", "哦", "哈", "ha", "啊这", "好吧", "对吧", "是吧",
}


def _tokens(title: str, body: str) -> list[str]:
    """标题权重更高：在词序列里重复两次，打分时自然靠前。"""
    import jieba

    words: list[str] = []
    for text in (title or "", body or ""):
        words.extend(str(w).strip().lower() for w in jieba.cut(text))
    return [w for w in words if _WORD_RE.match(w) and w not in _STOP]


def _score_vocab(words: list[str], vocab: list[str]) -> list[tuple[str, int]]:
    """词表项按「作为词出现 / 被包含」计分，长词优先。"""
    joined = "|".join(words)
    out: list[tuple[str, int]] = []
    for item in vocab:
        name = str(item or "").strip()
        if not name:
            continue
        low = name.lower()
        score = words.count(low) * 3
        if low in joined:
            score += 1
        # 分区路径 "成长树/思维逻辑" 拆段也能命中
        if "/" in low:
            score += sum(words.count(seg) * 2 for seg in low.split("/") if seg)
        if score:
            out.append((name, score))
    return sorted(out, key=lambda x: (-x[1], -len(x[0]), x[0]))


def quick_suggest(title: str, body: str, limit: int = 8) -> dict[str, Any]:
    """给标签/分区候选，全部来自词表或正文高频词。"""
    from app.core.db import get_db

    words = _tokens(title, body)
    if not words:
        return {"tags": [], "partitions": [], "new_tags": [], "engine": "keyword"}

    try:
        db = get_db()
        partitions = [
            str(r["path"] or r["name"])
            for r in db.query("SELECT name, path FROM partitions ORDER BY level, path")
        ]
        tags = [str(r["name"]) for r in db.query("SELECT name FROM tags ORDER BY name")]
    except Exception:  # noqa: BLE001 — 词表读不到就退回正文高频词
        partitions, tags = [], []

    hit_tags = [name for name, _ in _score_vocab(words, tags)][:limit]

    # 分区：先按完整路径匹配，再按路径各段匹配（父级名命中也算候选）
    hit_parts: list[str] = []
    for name, _ in _score_vocab(words, partitions)[:limit]:
        hit_parts.append(name)
    if not hit_parts:
        for seg in _score_vocab(words, [p.split("/")[-1] for p in partitions])[:limit]:
            for p in partitions:
                if p.split("/")[-1] == seg[0] and p not in hit_parts:
                    hit_parts.append(p)
                    break
    hit_parts = hit_parts[:3]

    # 正文高频词当「新标签」候选：至少出现 2 次，且不在已有标签里
    freq: dict[str, int] = {}
    for w in words:
        if len(w) >= 2 and not w.isdigit():
            freq[w] = freq.get(w, 0) + 1
    # v58：不能简单要求 3 字以上 —— jieba 会把"语音转写/知识管理"
    # 切成"语音/转写/知识/管理"，一刀切会让所有中文候选都消失。
    # 真正要防的是口语碎片（"这边/加油/出来"），靠上面扩充的 _NOT_TAG
    # 过滤；2 字词（"语音""转写"）作为标签候选是合理的。
    def _tag_worthy(w: str, n: int) -> bool:
        if n < 2 or w in hit_tags or w in _NOT_TAG:
            return False
        if re.match(r"^[A-Za-z][A-Za-z0-9_\-]{1,}$", w):  # 英文词 2+ 字母
            return True
        return len(w) >= 2  # 中文词 2+ 字

    new_tags = [
        w for w, n in sorted(freq.items(), key=lambda x: (-x[1], -len(x[0]), x[0]))
        if _tag_worthy(w, n)
    ][:limit]

    return {
        "tags": hit_tags,
        "partitions": hit_parts,
        "new_tags": new_tags,
        "engine": "keyword",
    }


def quick_suggest_result(title: str, body: str, max_chars: int = 3000):
    """同 AIResult 契约的归类建议，供主链路替换 analyze_quick/analyze。

    v74：只做归类（tags / new_tags / partitions / keywords），不写摘要。
    调用点无需改字段消费逻辑；`engine` 信息放在 raw 里，便于诊断。
    """
    from app.providers.ai_service import AIResult

    data = quick_suggest(title, body)
    # new_tags 在 AIResult 里是 [{"name":..., "reason":...}]，
    # 关键词路径给的是纯字符串，统一成同构字典。
    new_tags = [
        {"name": str(n), "reason": "正文高频词（未命中已有标签词表）"}
        for n in data.get("new_tags", [])
    ]
    new_parts = [
        {"name": str(n), "reason": "正文命中分区词表"}
        for n in data.get("partitions", [])
    ]
    return AIResult(
        ok=bool(data.get("tags") or new_tags or new_parts),
        tags=list(data.get("tags") or []),
        new_tags=new_tags,
        partitions=list(data.get("partitions") or []),
        new_partitions=new_parts,
        keywords=list(data.get("new_tags") or [])[:6],
        confidence=0.0,
        provider="keyword",
        raw="engine=keyword",
    )
