"""统计看板的数据口径（只读）。

为什么单独成层：
- 看板问的是「一段时间里发生了什么」，不是某一页的列表；SQL 塞进路由会让
  路由变成第二个 service。
- 每个数字对应一条固定 SQL，**没有动态表名/列名拼接**，也不接受前端传入的
  排序字段（参考项目正是在这里用黑名单兜底）。
- 空库、缺列、图谱构建异常都不能让看板 500：降级成 0 并如实标注 degrade。

窗口语义：`days=7` 表示「含今天在内的 7 个自然日」，
环比对照的是紧邻的前 7 天，两段不重叠。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from app.services import metrics

MIN_WINDOW_DAYS = 1
MAX_WINDOW_DAYS = 90
DEFAULT_WINDOW_DAYS = 7

# 内部状态收敛成四档：用户关心的是「要不要处理」，不是状态名。
# 未收录的新状态一律进 other，避免加状态时看板静默丢数。
#
# 2026-11-16 补：`raw_ready`（原文就绪，等用户去加工）与
# `ready_to_parse`（已加入加工队列）此前没登记，被归进 other ——
# 界面上显示成「其它 / 未登记状态」，而这两类恰恰是**最需要处理**的素材。
# 实测：2 条 raw_ready 落在 other，「待处理」只显示 1 条。
STATUS_GROUPS: dict[str, tuple[str, ...]] = {
    "in_flight": ("queued", "extracting", "ai_processing"),
    "waiting": ("extracted", "raw_ready", "ready_to_parse", "pending_review"),
    "done": ("reviewed",),
    "failed": ("extract_failed", "ai_failed"),
}


def clamp_window(days: Any) -> int:
    """把窗口夹到 [1, 90]；非数字输入归一到默认值。

    前端滑块可能传出 "0"、null、""，这些都不该变成 500，
    也不该被静默当成 0 天（那会让所有卡片显示 0）。
    """
    try:
        value = int(days)
    except (TypeError, ValueError):
        return DEFAULT_WINDOW_DAYS
    if value < MIN_WINDOW_DAYS:
        return MIN_WINDOW_DAYS
    if value > MAX_WINDOW_DAYS:
        return MAX_WINDOW_DAYS
    return value


def ratio(part: int, whole: int) -> float:
    """占比，保留 4 位小数；分母 <= 0 时返回 0.0（空库不做除零）。"""
    if whole <= 0:
        return 0.0
    return round(part / whole, 4)


def delta(current: int, previous: int) -> float | None:
    """环比。上期为 0 且本期有值 → None（这是「新增」，算不出百分比）。"""
    if previous > 0:
        return round((current - previous) / previous, 4)
    if current > 0:
        return None
    return 0.0


def series(start: date, end: date, buckets: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    """按天补齐序列：没有数据的那天补 0，而不是缺一行（图表才连续）。"""
    out: list[dict[str, Any]] = []
    day = start
    while day <= end:
        key = day.isoformat()
        hit = buckets.get(key)
        if hit is None:
            out.append({"date": key, "collected": 0, "reviewed": 0})
        else:
            out.append(
                {
                    "date": key,
                    "collected": int(hit.get("collected", 0)),
                    "reviewed": int(hit.get("reviewed", 0)),
                }
            )
        day += timedelta(days=1)
    return out


def group_status(rows: list[tuple[str, int]]) -> dict[str, dict[str, int]]:
    """把 (status, count) 行收敛成四档 + other。

    未登记的状态不会被丢掉，进 other —— 加新状态时看板总量仍然对得上。
    """
    groups: dict[str, dict[str, int]] = {key: {} for key in STATUS_GROUPS}
    groups["other"] = {}
    known = {status: key for key, statuses in STATUS_GROUPS.items() for status in statuses}
    for status, count in rows:
        name = str(status or "").strip() or "unknown"
        bucket = known.get(name, "other")
        groups[bucket][name] = groups[bucket].get(name, 0) + int(count or 0)
    return groups


class StatsService:
    """看板数据。db / graph_builder 可注入，便于单测覆盖降级路径。"""

    def __init__(
        self,
        db: Any | None = None,
        graph_builder: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        if db is None:
            from app.core.db import get_db

            db = get_db()
        self.db = db
        self._graph_builder = graph_builder

    # -- 对外 -----------------------------------------------------------
    def overview(self, days: Any = DEFAULT_WINDOW_DAYS) -> dict[str, Any]:
        window = clamp_window(days)
        end = date.today()
        start = end - timedelta(days=window - 1)
        prev_end = start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=window - 1)

        current = self._window_counts(start, end)
        previous = self._window_counts(prev_start, prev_end)
        totals = self._totals()
        graph, degraded = self._graph_stats()

        cards = {
            "collected": {
                "value": current["collected"],
                "previous": previous["collected"],
                "delta": delta(current["collected"], previous["collected"]),
            },
            "reviewed": {
                "value": current["reviewed"],
                "previous": previous["reviewed"],
                "delta": delta(current["reviewed"], previous["reviewed"]),
            },
            "created": {
                "value": current["created"],
                "previous": previous["created"],
                "delta": delta(current["created"], previous["created"]),
            },
            "manuscript_missing": {"value": totals["manuscript_missing"]},
            "ai_coverage": {"value": totals["ai_coverage"]},
        }
        return {
            "window": {
                "days": window,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "previous": {"start": prev_start.isoformat(), "end": prev_end.isoformat()},
            },
            "cards": cards,
            "totals": totals,
            "status_groups": self._status_groups(),
            "series": self._series(start, end),
            "graph": graph,
            "degraded": degraded,
        }

    # -- 内部口径 -------------------------------------------------------
    def _scalar(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        """COUNT 的取值：NULL 一律当 0。"""
        value = self.db.scalar(sql, params)
        if value is None:
            return 0
        return int(value)

    def _window_counts(self, start: date, end: date) -> dict[str, int]:
        """窗口计数。SQL 定义在 metrics（口径唯一来源），这里只装配。"""
        start_s, end_s = start.isoformat(), end.isoformat()
        return {
            "collected": metrics.collected_in_range(self.db, start_s, end_s),
            "reviewed": metrics.b_layer_reviewed_in_range(self.db, start_s, end_s),
            "created": metrics.c_layer_created_in_range(self.db, start_s, end_s),
        }

    def _totals(self) -> dict[str, Any]:
        # AI 参与率的分母用素材总数，而不是「items 里 status=reviewed 的条数」：
        # 后者和卡片「入库（B 层）」的口径（notes 表）不同源，
        # 页面上会出现「入库 4」但「已入库 0 条」的自相矛盾。
        items_n = metrics.items_total(self.db)
        ai_covered = metrics.ai_covered_count(self.db)
        return {
            "items": items_n,
            "notes": metrics.notes_total(self.db),
            # 口径统一（含 archived=0）：此前本文件与 recap_service 各写一份，
            # 一个过滤已归档一个不过滤——这正是 P0「同概念两套定义」的实例。
            "manuscript_missing": metrics.manuscript_missing_count(self.db),
            "links": metrics.links_total(self.db),
            "tags": metrics.tags_total(self.db),
            "partitions": metrics.partitions_total(self.db),
            "ai_covered": ai_covered,
            "ai_coverage": ratio(ai_covered, items_n),
        }

    def _status_groups(self) -> dict[str, dict[str, int]]:
        rows = self.db.query("SELECT status, COUNT(*) FROM items GROUP BY status")
        pairs: list[tuple[str, int]] = []
        for row in rows:
            pairs.append((row[0], row[1]))
        return group_status(pairs)

    def _series(self, start: date, end: date) -> list[dict[str, Any]]:
        start_s, end_s = start.isoformat(), end.isoformat()
        buckets: dict[str, dict[str, int]] = {}

        for row in self.db.query(
            "SELECT date(created_at) AS d, COUNT(*) AS c FROM items "
            "WHERE date(created_at) BETWEEN ? AND ? GROUP BY d",
            (start_s, end_s),
        ):
            key = str(row["d"] or "")
            if not key:
                continue
            buckets.setdefault(key, {"collected": 0, "reviewed": 0})["collected"] = int(row["c"])

        for row in self.db.query(
            "SELECT date(reviewed_at) AS d, COUNT(*) AS c FROM notes "
            "WHERE level='processed' AND date(reviewed_at) BETWEEN ? AND ? GROUP BY d",
            (start_s, end_s),
        ):
            key = str(row["d"] or "")
            if not key:
                continue
            buckets.setdefault(key, {"collected": 0, "reviewed": 0})["reviewed"] = int(row["c"])

        return series(start, end, buckets)

    def _graph_stats(self) -> tuple[dict[str, int], list[str]]:
        """图谱统计。构建失败时返回空值 + degrade 标记，不让整页挂掉。"""
        builder = self._graph_builder
        if builder is None:
            try:
                from app.services.graph_service import get_graph_service

                builder = get_graph_service().build
            except Exception:  # noqa: BLE001 - 图谱服务不可用不影响其它卡片
                return {"nodes": 0, "edges": 0, "notes": 0}, ["graph"]

        try:
            data = builder(limit=300)
        except Exception:  # noqa: BLE001
            return {"nodes": 0, "edges": 0, "notes": 0}, ["graph"]

        stats = (data or {}).get("stats") or {}
        return (
            {
                "nodes": int(stats.get("nodes", 0) or 0),
                "edges": int(stats.get("edges", 0) or 0),
                "notes": int(stats.get("notes", 0) or 0),
                "manuscripts": int(stats.get("manuscripts", 0) or 0),
                "partitions": int(stats.get("partitions", 0) or 0),
                "tags": int(stats.get("tags", 0) or 0),
            },
            [],
        )


    # ------------------------------------------------------------------
    # v45：A/B/C/D 四层 + 四个模块
    # ------------------------------------------------------------------
    def layers(self) -> dict[str, Any]:
        """四层的「入库 MD 内容情况」。

        A/B/C 是 MD 层（01_Inbox / 02_Processed / 03_Notes），
        D 是**系统日志层**（`_reports`）：运行日志落在 `_reports/logs/`，
        导出报表与周报落在 `_reports/*.md`；`files` 口径仍是任务记录数。

        口径：
        - `files` / `chars` / `bytes` 只统计 `.md`，不算图片与附件；
        - `updated` 取最近一次文件修改时间（没有文件则 null）；
        - 目录不存在不报错，返回 0 并把 `missing` 标为 true ——
          用户可能还没建 03_Notes，看板不该因此 500。
        """
        from pathlib import Path

        from app.core.config import get_config

        cfg = get_config()
        specs = [
            ("A", "采集", "inbox", True),
            ("B", "加工", "processed", True),
            ("C", "原创", "notes", True),
        ]
        out: list[dict[str, Any]] = []
        for key, label, dir_key, is_md in specs:
            try:
                directory = Path(cfg.vault.dir(dir_key))
            except Exception:  # noqa: BLE001 - 路径配置异常不该让看板挂掉
                directory = Path("")
            files = chars = total_bytes = 0
            latest: float | None = None
            missing = not directory.exists()
            if not missing:
                for p in directory.rglob("*.md"):
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    files += 1
                    total_bytes += int(st.st_size)
                    try:
                        chars += len(p.read_text(encoding="utf-8", errors="replace"))
                    except OSError:
                        pass
                    if latest is None or st.st_mtime > latest:
                        latest = st.st_mtime
            updated = None
            if latest is not None:
                from datetime import datetime

                updated = datetime.fromtimestamp(latest).isoformat(timespec="seconds")
            out.append(
                {
                    "key": key,
                    "label": label,
                    "dir": str(directory),
                    "files": files,
                    "chars": chars,
                    "bytes": total_bytes,
                    "updated": updated,
                    "md": is_md,
                    "missing": missing,
                }
            )

        # D 层：系统日志（v59 起落在 vault/_reports：运行日志 + 导出报表）
        jobs_total = int(self.db.scalar("SELECT COUNT(*) FROM jobs", ()) or 0)
        jobs_failed = int(
            self.db.scalar("SELECT COUNT(*) FROM jobs WHERE state = 'failed'", ()) or 0
        )
        last_job = self.db.query_one(
            "SELECT updated_at FROM jobs ORDER BY id DESC LIMIT 1", ()
        )
        try:
            reports_dir = Path(cfg.vault.dir("reports"))
        except Exception:  # noqa: BLE001 - 路径配置异常不该让看板挂掉
            reports_dir = Path("")
        d_files = d_bytes = 0
        d_latest: float | None = None
        if reports_dir and reports_dir.exists():
            for p in reports_dir.rglob("*"):
                if not p.is_file():
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                d_files += 1
                d_bytes += int(st.st_size)
                if d_latest is None or st.st_mtime > d_latest:
                    d_latest = st.st_mtime
        d_updated = None
        if d_latest is not None:
            from datetime import datetime

            d_updated = datetime.fromtimestamp(d_latest).isoformat(timespec="seconds")
        log_dir = reports_dir / "logs" if str(reports_dir) else Path("")
        out.append(
            {
                "key": "D",
                "label": "系统日志",
                "dir": str(reports_dir),
                "files": jobs_total,
                "chars": 0,
                "bytes": d_bytes,
                "updated": d_updated or (str(last_job["updated_at"]) if last_job else None),
                "md": False,
                "missing": bool(reports_dir) and not reports_dir.exists(),
                "log_files": d_files,
                "log_dir": str(log_dir) if str(log_dir) else "",
                "note": (
                    f"{jobs_total} 条任务记录、{jobs_failed} 条失败；"
                    f"运行日志与报表在 {reports_dir.as_posix() if str(reports_dir) else '_reports'}"
                    "（运行日志见 logs/app.log）"
                ),
                "failed": jobs_failed,
            }
        )

        return {"layers": out, "modules": self._modules()}

    def _modules(self) -> dict[str, Any]:
        """四个模块的当前状态（采集 / 加工 / 原创 / 系统日志）。

        看板顶部先给「四个模块各有多少东西」，用户一眼知道哪块积压。
        数字全部来自既有表，不新增口径。
        """
        rows = {
            str(r["status"]): int(r["n"])
            for r in self.db.query("SELECT status, COUNT(*) AS n FROM items GROUP BY status", ())
        }

        def cnt(*states: str) -> int:
            return sum(rows.get(s, 0) for s in states)

        notes_by_level = {
            str(r["level"]): int(r["n"])
            for r in self.db.query(
                "SELECT level, COUNT(*) AS n FROM notes GROUP BY level", ()
            )
        }
        return {
            "collect": {
                "label": "采集",
                "items": sum(rows.values()),
                "in_flight": cnt("queued", "extracting", "asr"),
                "to_ingest": cnt("extracted"),
                "failed": cnt("extract_failed"),
            },
            "process": {
                "label": "加工",
                "to_parse": cnt("raw_ready", "ready_to_parse"),
                "to_review": cnt("pending_review"),
                "reviewed": cnt("reviewed"),
                "ai_failed": cnt("ai_failed"),
            },
            "original": {
                "label": "原创",
                "notes": notes_by_level.get("note", 0),
                "manuscripts": notes_by_level.get("processed", 0),
            },
            "system": {
                "label": "系统日志",
                "jobs": int(self.db.scalar("SELECT COUNT(*) FROM jobs", ()) or 0),
                "failed": int(
                    self.db.scalar("SELECT COUNT(*) FROM jobs WHERE state = 'failed'", ()) or 0
                ),
            },
        }


def get_stats_service() -> StatsService:
    global _stats
    if _stats is None:
        _stats = StatsService()
    return _stats


_stats: StatsService | None = None
