"""周报里「随机抽几篇给你看看」的抽样逻辑（v67）。

**用户原话**：「还会在 b/c 层分别随机抽 3 到 5 个文件显示（非数学随机）」。

"非数学随机"不能理解成 `random.sample()` —— 纯随机抽出来的常常是
三篇没用的边角料，看到的人只会觉得"为什么给我看这个"。这里的做法是
**加权随机**，权重由三件人在意的事决定：

1. **内容量**（字数）：长文通常比一句话的 stub 更值得回看。用 `sqrt` 压一下，
   否则一篇五万字的长文会独占全部权重。
2. **新鲜度**：最近改过的更可能和当下在想的事相关。用半衰期衰减，不是线性。
3. **没被抽过**：上一轮抽中过的降权 —— 周报是给人"回顾"的，
   连续两周抽到同一篇就是噪音。

另外两个工程约束：

- **同周内结果稳定**：用周标签（`2026-W46`）做种子。用户一周内反复打开
  周报看到的是同一批（不会觉得"这功能在乱跳"），换周才换人。
- **可测**：权重计算与种子抽取都是纯函数，不依赖时钟/随机源，
  测试里能精确断言"长文优先""抽过的降权""同种子同结果"。
"""

from __future__ import annotations

import hashlib
import math
import random
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

# 抽样篇数范围（用户要求 3–5）
MIN_PICK = 3
MAX_PICK = 5

# 半衰期（天）：7 天前改过的文件，新鲜度权重减半
FRESH_HALF_LIFE_DAYS = 7.0

# 抽过的惩罚系数：被抽中过一次，权重乘这个数（不是完全排除 ——
# 库里只有四五篇时还得能凑够 MIN_PICK）
SEEN_PENALTY = 0.15

# 新鲜度下限：再老的文件也不低于这个值。
#
# 为什么要下限：`0.5 ** (age/7)` 在 age 很大时会**下溢成 0**
# （age=9999 天 → 2^-1428 → 浮点 0.0）。权重一旦为 0，
# 这篇文件就**永远**抽不到了 —— 哪怕库里只有它一篇。
# 老文件只是"不那么新鲜"，不该被永久排除。
FRESH_FLOOR = 0.02


@dataclass
class Candidate:
    """一篇候选笔记（只放抽样需要的字段）。"""

    note_path: str
    title: str
    level: str
    chars: int = 0
    age_days: float = 999.0
    seen_before: bool = False


def weight_of(c: Candidate) -> float:
    """一篇笔记的抽样权重。纯函数，测试直接断言。

    三项相乘，任何一项为 0 都会让这篇永远抽不到 —— 所以每项都有下限：
    · 内容量：`sqrt(chars)+1`，0 字也得有 1 的基础权重
    · 新鲜度：`0.5 ** (age/半衰期)`，最老也趋近 0 但不为 0
    · 抽过惩罚：0.15，仍有机会（库里篇数不足时兜底）
    """
    volume = math.sqrt(max(0, c.chars)) + 1.0
    # max(FRESH_FLOOR, ...)：防止老到下溢成 0（见 FRESH_FLOOR 注释）
    fresh = max(FRESH_FLOOR, 0.5 ** (max(0.0, c.age_days) / FRESH_HALF_LIFE_DAYS))
    penalty = SEEN_PENALTY if c.seen_before else 1.0
    return volume * fresh * penalty


def _seed_for(week_label: str, level: str) -> int:
    """周标签 + 层级 → 稳定种子。同一周同一层永远同一个种子。"""
    digest = hashlib.sha256(f"{week_label}|{level}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def pick_weighted(
    candidates: Iterable[Candidate],
    week_label: str,
    level: str,
    count: int = 4,
) -> list[Candidate]:
    """按权重不放回地抽 `count` 篇。种子由 (周, 层) 决定 → 同周结果稳定。

    count 会被夹到 [MIN_PICK, MAX_PICK]，并且不超过候选总数。
    """
    pool = [c for c in candidates if c.level == level]
    if not pool:
        return []

    want = max(MIN_PICK, min(MAX_PICK, count))
    want = min(want, len(pool))

    rng = random.Random(_seed_for(week_label, level))
    chosen: list[Candidate] = []
    remaining = pool[:]

    for _ in range(want):
        weights = [weight_of(c) for c in remaining]
        total = sum(weights)
        if total <= 0:
            # 全零（理论上不会，因为每项都有下限）→ 退回按序取
            chosen.append(remaining.pop(0))
            continue
        target = rng.random() * total
        cursor = 0.0
        hit = len(remaining) - 1
        for idx, w in enumerate(weights):
            cursor += w
            if cursor >= target:
                hit = idx
                break
        chosen.append(remaining.pop(hit))

    return chosen


def split_by_level(rows: Iterable[dict[str, Any]]) -> tuple[list[Candidate], list[Candidate]]:
    """把数据库行拆成 (B 层, C 层) 两组候选。

    level 取值：`processed` = B 层（提炼稿），`note` = C 层（原创）。
    A 层的原始素材不进周报 —— 用户要的是"上周入库的 b/c 层"。
    """
    b: list[Candidate] = []
    c: list[Candidate] = []
    for r in rows:
        cand = Candidate(
            note_path=str(r.get("note_path") or ""),
            title=str(r.get("title") or "").strip() or str(r.get("note_path") or ""),
            level=str(r.get("level") or ""),
            chars=int(r.get("chars") or 0),
            age_days=float(r.get("age_days") or 999.0),
            seen_before=bool(r.get("seen_before")),
        )
        if cand.level == "processed":
            b.append(cand)
        elif cand.level == "note":
            c.append(cand)
    return b, c
