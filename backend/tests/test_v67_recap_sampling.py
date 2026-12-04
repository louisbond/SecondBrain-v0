"""周报抽样（`recap_sampling`）的行为测试。

**用户原话**：「在 b/c 层分别随机抽 3 到 5 个文件显示（**非数学随机**）」。

这四个字的含义用测试钉住 —— 如果是 `random.sample()`，下面几条全都不成立：

1. 同周反复打开看到的是**同一批**（不然用户会觉得"这功能在乱跳"）；
2. 长文/新改的**更容易**被抽到（不是均匀分布）；
3. 上周抽过的**降权**（周报是给人回顾的，重复就是噪音）；
4. 篇数始终在 3–5 之间，且不超过实际总数。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.recap_sampling import (  # noqa: E402
    MAX_PICK,
    MIN_PICK,
    SEEN_PENALTY,
    Candidate,
    pick_weighted,
    split_by_level,
    weight_of,
)


def _cand(path: str, level: str = "processed", chars: int = 1000, age: float = 1.0,
          seen: bool = False) -> Candidate:
    return Candidate(
        note_path=path, title=path, level=level, chars=chars, age_days=age, seen_before=seen
    )


def test_same_week_same_result() -> None:
    """同一周同一层，反复调用必须抽出同一批（种子固定）。"""
    pool = [_cand(f"n{i}.md") for i in range(20)]
    a = [c.note_path for c in pick_weighted(pool, "2026-W46", "processed")]
    b = [c.note_path for c in pick_weighted(pool, "2026-W46", "processed")]
    assert a == b, f"同周两次结果不同：{a} vs {b}"


def test_different_week_different_result() -> None:
    """换周应该换人 —— 否则种子等于没用。"""
    pool = [_cand(f"n{i}.md") for i in range(20)]
    a = [c.note_path for c in pick_weighted(pool, "2026-W46", "processed")]
    b = [c.note_path for c in pick_weighted(pool, "2026-W47", "processed")]
    assert a != b, "换周结果完全相同，种子没起作用"


def test_two_levels_are_independent() -> None:
    """B 层与 C 层各自独立抽 —— 用不同种子，互不牵连。"""
    pool = [_cand(f"b{i}.md", "processed") for i in range(10)]
    pool += [_cand(f"c{i}.md", "note") for i in range(10)]
    b = [c.note_path for c in pick_weighted(pool, "2026-W46", "processed")]
    c = [c.note_path for c in pick_weighted(pool, "2026-W46", "note")]
    assert all(x.startswith("b") for x in b), f"B 层混进了 C 层：{b}"
    assert all(x.startswith("c") for x in c), f"C 层混进了 B 层：{c}"


def test_count_clamped_to_3_5() -> None:
    """篇数必须落在 3–5，且不超过候选总数。"""
    pool = [_cand(f"n{i}.md") for i in range(50)]
    assert len(pick_weighted(pool, "2026-W46", "processed", count=1)) == MIN_PICK
    assert len(pick_weighted(pool, "2026-W46", "processed", count=99)) == MAX_PICK
    # 候选不足时按实际数量走，不能凭空造
    small = [_cand("only.md")]
    assert len(pick_weighted(small, "2026-W46", "processed")) == 1


def test_empty_pool_returns_empty() -> None:
    """没有候选就返回空，不能抛异常（周报要能显示"这周还没入库"）。"""
    assert pick_weighted([], "2026-W46", "processed") == []


def test_long_content_weighs_more() -> None:
    """字数多的权重大（同等新鲜度下）。"""
    short = weight_of(_cand("s.md", chars=100))
    long = weight_of(_cand("l.md", chars=20000))
    assert long > short, f"长文权重没更高：{long} vs {short}"


def test_fresh_weighs_more() -> None:
    """新改过的权重大（同等字数下）。"""
    fresh = weight_of(_cand("f.md", age=0.0))
    old = weight_of(_cand("o.md", age=60.0))
    assert fresh > old, f"新鲜度没起作用：{fresh} vs {old}"


def test_seen_before_is_penalised() -> None:
    """抽过的降权 —— 但不是完全排除（库里篇数少时还得能凑够 3 篇）。"""
    a = weight_of(_cand("a.md", seen=False))
    b = weight_of(_cand("b.md", seen=True))
    assert b < a
    assert b / a == SEEN_PENALTY
    assert b > 0, "抽过的权重变成 0 了：库里只有三四篇时会凑不满"


def test_weights_never_zero() -> None:
    """极端输入（0 字 + 很久没动）权重也必须 > 0，否则会被永远抽不到。"""
    assert weight_of(_cand("x.md", chars=0, age=9999)) > 0


def test_no_duplicates_in_result() -> None:
    """不放回抽样：同一批里不能有两个同一篇。"""
    pool = [_cand(f"n{i}.md") for i in range(10)]
    picked = [c.note_path for c in pick_weighted(pool, "2026-W46", "processed")]
    assert len(picked) == len(set(picked)), f"出现重复：{picked}"


def test_split_by_level_maps_processed_and_note() -> None:
    """数据库行 → 候选：processed 进 B，note 进 C，其它层（A 层原素材）丢掉。"""
    rows = [
        {"note_path": "02_Processed/a.md", "title": "A", "level": "processed", "chars": 10},
        {"note_path": "03_Notes/b.md", "title": "B", "level": "note", "chars": 20},
        {"note_path": "01_Inbox/c.md", "title": "C", "level": "inbox", "chars": 30},
    ]
    b, c = split_by_level(rows)
    assert [x.note_path for x in b] == ["02_Processed/a.md"]
    assert [x.note_path for x in c] == ["03_Notes/b.md"]


def test_split_falls_back_to_path_as_title() -> None:
    """标题为空时用路径兜底，周报里不能出现空白卡片。"""
    b, _ = split_by_level(
        [{"note_path": "02_Processed/x.md", "title": "  ", "level": "processed"}]
    )
    assert b[0].title == "02_Processed/x.md"
