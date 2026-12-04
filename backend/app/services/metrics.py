"""统一指标口径（工程评估 P0-②：同一概念只允许一处定义）。

背景：看板（stats_service）、回顾（recap_service）曾各自手写 COUNT SQL，
同一个「待补手稿」一个过滤 archived、一个不过滤，同屏数据自相矛盾
（「入库 4」配「已入库 0 条」那类问题）。此后所有跨页面的计数一律从
本模块取：函数只做「按口径查询」，不做任何加工与展示逻辑。

口径约定（改口径必须先改这里并同步前端文案）：
- 「采集量」   = items 表按 created_at 的日期计数；
- 「入库量(B层)」= notes 表 level='processed' 按 reviewed_at 的日期计数；
- 「创作量(C层)」= notes 表 level='note' 按 created_at 的日期计数；
- 「待补手稿」 = level='processed' 且 personal_summary_empty=1 且 **archived=0**
  （已归档的笔记不会再补，不计入）；
- 「AI 参与」  = items.ai_summary 非空；分母是**素材总数**（不是
  status='reviewed' 的条数——那与 B 层口径不同源，曾导致自相矛盾）；
- 「待核实」   = items.status='pending_review'。

调用方式：所有函数第一个参数都是 db（项目统一的 Database 或测试替身），
SQL 用 db.scalar / db.query 执行；服务层把自己的 self.db 传进来即可，
测试替身按 SQL 子串拦截的机制不受影响。
"""

from __future__ import annotations

from typing import Any


# ---------------------------------------------------------------- 素材（items）
def collected_in_range(db: Any, start: str, end: str) -> int:
    """采集量：[start, end] 闭区间（按 created_at 的日期）。

    v58 / T2.5：不用 `date(created_at)` —— 那会让 idx_items_created 失效。
    改成字符串范围比较：created_at 形如 `YYYY-MM-DD HH:MM:SS` 或
    `YYYY-MM-DDTHH:MM:SS`，两种格式对 `YYYY-MM-DD` 前缀的字符串比较
    结果一致（`'2026-11-21 ...' >= '2026-11-21'` 为真）。
    end 是闭区间日期，所以要加一天做开区间上界。
    """
    from datetime import datetime, timedelta

    next_day = (datetime.strptime(end, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    value = db.scalar(
        "SELECT COUNT(*) FROM items WHERE created_at >= ? AND created_at < ?",
        (start, next_day),
    )
    return int(value or 0)


def collected_on(db: Any, day: str) -> int:
    """采集量：单日。"""
    return collected_in_range(db, day, day)


def items_reviewed_in_range(db: Any, start: str, end: str) -> int:
    """items 完成核实数（status='reviewed'，按 processed_at 日期）。"""
    value = db.scalar(
        "SELECT COUNT(*) FROM items WHERE status = 'reviewed' "
        "AND date(processed_at) BETWEEN ? AND ?",
        (start, end),
    )
    return int(value or 0)


def pending_review_count(db: Any) -> int:
    """待核实素材数。"""
    value = db.scalar("SELECT COUNT(*) FROM items WHERE status = 'pending_review'")
    return int(value or 0)


def items_total(db: Any) -> int:
    """素材总数。"""
    value = db.scalar("SELECT COUNT(*) FROM items")
    return int(value or 0)


def ai_covered_count(db: Any) -> int:
    """带 AI 摘要的素材数（AI 参与率的分子）。"""
    value = db.scalar(
        "SELECT COUNT(*) FROM items WHERE COALESCE(ai_summary,'') <> ''"
    )
    return int(value or 0)


# ---------------------------------------------------------------- 笔记（notes）
def b_layer_reviewed_in_range(db: Any, start: str, end: str) -> int:
    """入库量（B 层手稿，按 reviewed_at 日期）。"""
    value = db.scalar(
        "SELECT COUNT(*) FROM notes "
        "WHERE level='processed' AND date(reviewed_at) BETWEEN ? AND ?",
        (start, end),
    )
    return int(value or 0)


def c_layer_created_in_range(db: Any, start: str, end: str) -> int:
    """创作量（C 层笔记，按 created_at 日期）。"""
    value = db.scalar(
        "SELECT COUNT(*) FROM notes "
        "WHERE level='note' AND date(created_at) BETWEEN ? AND ?",
        (start, end),
    )
    return int(value or 0)


def c_layer_created_since(db: Any, day: str) -> int:
    """创作量：[day, 今天]（回顾卡片用开放上界）。"""
    value = db.scalar(
        "SELECT COUNT(*) FROM notes WHERE level='note' AND date(created_at) >= ?",
        (day,),
    )
    return int(value or 0)


def manuscript_missing_count(db: Any) -> int:
    """待补手稿数（统一口径：排除已归档）。"""
    value = db.scalar(
        "SELECT COUNT(*) FROM notes "
        "WHERE level='processed' AND personal_summary_empty=1 AND archived=0"
    )
    return int(value or 0)


def manuscript_missing_list(db: Any, limit: int = 50) -> list[dict[str, Any]]:
    """待补手稿清单（周报正文用，统一口径：排除已归档）。"""
    rows = db.query(
        "SELECT note_path, title FROM notes "
        "WHERE level='processed' AND personal_summary_empty=1 AND archived=0 "
        "ORDER BY created_at DESC LIMIT ?",
        (int(limit),),
    )
    return [
        {"note_path": str(r["note_path"]), "title": str(r["title"] or "")} for r in rows
    ]


def notes_total(db: Any) -> int:
    value = db.scalar("SELECT COUNT(*) FROM notes")
    return int(value or 0)


# ---------------------------------------------------------------- 图谱辅助表
def links_total(db: Any) -> int:
    value = db.scalar("SELECT COUNT(*) FROM links")
    return int(value or 0)


def tags_total(db: Any) -> int:
    value = db.scalar("SELECT COUNT(*) FROM tags")
    return int(value or 0)


def partitions_total(db: Any) -> int:
    value = db.scalar("SELECT COUNT(*) FROM partitions")
    return int(value or 0)
