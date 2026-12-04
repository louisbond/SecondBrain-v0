"""D 层运维服务：回顾卡片、周报、日报、归档。

对齐 v0.5.0 §10：
- 回顾卡片：昨日/本周采集数、待补手稿数（点击直达）、加权未引用旧笔记 1 条
  （权重=距上次被引用/查看时间，纯随机兜底）；
- 周报：每周日 21:00 自动生成 `_reports/2026-W45.md`；
- 日报：按需手动（回顾页选日期范围生成），不自动产出；
- 去重：URL 精确（拒绝）+ 向量 >0.85（软提示可强制）；
- 归档：仅手动。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.core import vault as vault_mod
from app.core.config import get_config
from app.core.db import get_db
from app.services import metrics, recap_sampling


class RecapService:
    """回顾与报表。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self.db = get_db()

    # -- 回顾卡片 ---------------------------------------------------------
    def recap_card(self) -> dict[str, Any]:
        """启动首页回顾卡片。"""
        today = datetime.now()
        yesterday = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        today_str = today.strftime("%Y-%m-%d")
        week_ago = (today - timedelta(days=7)).strftime("%Y-%m-%d")
        _month_ago = (today - timedelta(days=30)).strftime("%Y-%m-%d")

        # 计数口径统一走 metrics（此前这里与 stats_service 各写一份 SQL）
        collected_yesterday = metrics.collected_on(self.db, yesterday)
        collected_today = metrics.collected_on(self.db, today_str)
        collected_week = metrics.collected_in_range(self.db, week_ago, today_str)
        pending_review = metrics.pending_review_count(self.db)
        need_manuscript = metrics.manuscript_missing_count(self.db)
        created_week = metrics.c_layer_created_since(self.db, week_ago)

        return {
            "collected_yesterday": collected_yesterday,
            "collected_today": collected_today,
            "collected_week": collected_week,
            "pending_review": pending_review,
            "need_manuscript": need_manuscript,
            "created_notes_week": created_week,
            "unreferenced_note": self._pick_unreferenced(),
            "generated_at": vault_mod.now_iso(),
        }

    def _pick_unreferenced(self) -> dict[str, Any] | None:
        """加权未引用旧笔记（权重=距上次被引用/查看时间，纯随机兜底）。"""
        rows = self.db.query(
            "SELECT n.note_path, n.title, n.level, n.created_at, n.reviewed_at "
            "FROM notes n "
            "WHERE n.archived = 0 AND n.level IN ('processed','note') "
            "AND NOT EXISTS (SELECT 1 FROM links l WHERE l.dst_note_id = n.id) "
            "ORDER BY n.created_at ASC LIMIT 200"
        )
        if not rows:
            return None

        now = datetime.now()
        weighted: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            stamp = str(row["reviewed_at"] or row["created_at"] or "")
            age_days = 30.0
            if stamp:
                try:
                    parsed = datetime.fromisoformat(stamp)
                    age_days = max(0.0, (now - parsed).total_seconds() / 86400)
                except ValueError:
                    pass
            weight = age_days + 1.0
            weighted.append((weight, dict(row)))

        # 加权随机：按 weight 累积
        total = sum(w for w, _ in weighted)
        target = random.random() * total
        cursor = 0.0
        for weight, item in weighted:
            cursor += weight
            if cursor >= target:
                return {
                    "note_path": item["note_path"],
                    "title": item["title"],
                    "level": item["level"],
                    "age_days": round(
                        (now - datetime.fromisoformat(str(item["created_at"])))
                        .total_seconds()
                        / 86400
                    )
                    if item.get("created_at")
                    else None,
                    "reason": "加权未引用旧笔记",
                }
        item = weighted[-1][1]
        return {"note_path": item["note_path"], "title": item["title"], "reason": "加权未引用旧笔记"}

    # -- 周报 -------------------------------------------------------------
    def weekly_report(self, week_offset: int = 0) -> dict[str, Any]:
        """生成周报（默认本周；week_offset=-1 → 上周）。"""
        now = datetime.now()
        # ISO 周一为一周起点
        monday = now - timedelta(days=now.weekday() + 7 * week_offset)
        monday = monday.replace(hour=0, minute=0, second=0, microsecond=0)
        sunday = monday + timedelta(days=6, hours=23, minutes=59, seconds=59)

        start = monday.strftime("%Y-%m-%d")
        end = sunday.strftime("%Y-%m-%d")

        collected = metrics.collected_in_range(self.db, start, end)
        reviewed = metrics.items_reviewed_in_range(self.db, start, end)
        created = metrics.c_layer_created_in_range(self.db, start, end)
        new_tags = [
            str(r["name"])
            for r in self.db.query(
                "SELECT name FROM tags WHERE source IN ('ai','manual') ORDER BY id DESC LIMIT 50"
            )
        ]
        need_manuscript = metrics.manuscript_missing_list(self.db, limit=50)

        iso_year, iso_week, _ = monday.isocalendar()
        filename = f"{iso_year}-W{iso_week:02d}.md"
        path = self.cfg.vault.dir("reports") / filename

        body = self._render_weekly(
            start, end, collected, reviewed, created, new_tags, need_manuscript
        )
        self.cfg.vault.ensure()
        vault_mod.write_note(
            path,
            {
                "type": "report",
                "kind": "weekly",
                "period_start": start,
                "period_end": end,
                "generated": vault_mod.now_iso(),
            },
            body,
        )
        return {
            "ok": True,
            "path": path.as_posix(),
            "period": [start, end],
            # v32：前端要直接展示周报正文（不用再单独读文件），
            # 也给一个可读的周标签（2026-W45）。
            "week": f"{iso_year}-W{iso_week:02d}",
            "week_label": f"{start} ~ {end}",
            "body": body,
            "collected": collected,
            "reviewed": reviewed,
            "created": created,
            "need_manuscript_count": len(need_manuscript),
        }

    def _render_weekly(
        self,
        start: str,
        end: str,
        collected: int,
        reviewed: int,
        created: int,
        new_tags: list[str],
        need_manuscript: list[dict[str, Any]],
    ) -> str:
        lines = [
            f"# 周报 {start} ~ {end}",
            "",
            "## 本周统计",
            "",
            f"- 采集：{collected} 条",
            f"- 核准入库：{reviewed} 条",
            f"- 创作笔记：{created} 篇",
            "",
            "## 待补手稿",
            "",
        ]
        if need_manuscript:
            for item in need_manuscript:
                stem = Path(item["note_path"]).stem
                lines.append(f"- [[{stem}]] {item['title']}")
        else:
            lines.append("（无）")

        lines.extend(["", "## 新入词表标签", ""])
        if new_tags:
            lines.extend(f"- {tag}" for tag in new_tags)
        else:
            lines.append("（无）")
        lines.append("")
        return "\n".join(lines)

    # -- 日报 -------------------------------------------------------------
    def daily_report(self, start: str, end: str) -> dict[str, Any]:
        """按需手动生成日报（日期范围）。"""
        collected = metrics.collected_in_range(self.db, start, end)
        items = self.db.query(
            "SELECT title, platform, status, source_url FROM items "
            "WHERE date(created_at) BETWEEN ? AND ? ORDER BY id DESC LIMIT 100",
            (start, end),
        )
        lines = [
            f"# 日报 {start} ~ {end}",
            "",
            f"## 采集（{collected} 条）",
            "",
        ]
        for row in items:
            lines.append(
                f"- [{row['platform'] or 'web'}] {row['title'] or row['source_url'] or '（无标题）'}"
                f" — {row['status']}"
            )
        if not items:
            lines.append("（无）")
        lines.append("")

        path = self.cfg.vault.dir("reports") / f"daily-{start}_{end}.md"
        self.cfg.vault.ensure()
        vault_mod.write_note(
            path,
            {
                "type": "report",
                "kind": "daily",
                "period_start": start,
                "period_end": end,
                "generated": vault_mod.now_iso(),
            },
            "\n".join(lines),
        )
        return {"ok": True, "path": path.as_posix(), "collected": collected}

    # -- 周报预览（v67：弹窗用，只算不写盘） -------------------------------
    def weekly_preview(self, week_offset: int = 0) -> dict[str, Any]:
        """点「生成本周周报」时弹窗要的全部数据。

        用户要求（2026-11-21 原话）：
          「每周回顾的生成本周周报点击时前端会跳出一个窗口，窗口里会显示
            本周的工作详情……并把上周入库b/c层的所有文件做个总结（由本地
            大模型驱动），告诉你上周干了啥，语气可以生动活泼一点；还会在
            b/c 层分别随机抽 3 到 5 个文件显示（非数学随机）」

        三块内容：
          1. `week`     本周统计（采集/核准/创作/待办）
          2. `digest`   上周 B/C 层的 AI 总结（本地模型驱动）
          3. `samples`  B/C 各 3–5 篇加权抽样（见 recap_sampling）

        **只算不写盘**：弹窗是"看一眼"，用户点了"存成周报文件"才落 D 层。
        以前只有 `weekly_report()` 一个方法，一调用就写文件 + 落库，
        想先预览都没办法。
        """
        now = datetime.now()
        # 本周（用于统计）
        monday = now - timedelta(days=now.weekday() + 7 * week_offset)
        monday = monday.replace(hour=0, minute=0, second=0, microsecond=0)
        sunday = monday + timedelta(days=6, hours=23, minutes=59, seconds=59)
        start, end = monday.strftime("%Y-%m-%d"), sunday.strftime("%Y-%m-%d")

        # 上周（用于 AI 总结 + 抽样）：用户说的是"上周入库的 b/c 层"
        prev_monday = monday - timedelta(days=7)
        prev_sunday = monday - timedelta(seconds=1)

        collected = metrics.collected_in_range(self.db, start, end)
        reviewed = metrics.items_reviewed_in_range(self.db, start, end)
        created = metrics.c_layer_created_in_range(self.db, start, end)
        need_manuscript = metrics.manuscript_missing_list(self.db, limit=20)

        iso_year, iso_week, _ = monday.isocalendar()
        week_label = f"{iso_year}-W{iso_week:02d}"
        prev_year, prev_week, _ = prev_monday.isocalendar()
        prev_label = f"{prev_year}-W{prev_week:02d}"

        rows = self._recent_notes(
            prev_monday.strftime("%Y-%m-%d"), prev_sunday.strftime("%Y-%m-%d")
        )
        b_cands, c_cands = recap_sampling.split_by_level(rows)
        b_pick = recap_sampling.pick_weighted(b_cands, prev_label, "processed", count=4)
        c_pick = recap_sampling.pick_weighted(c_cands, prev_label, "note", count=4)

        return {
            "ok": True,
            "week": week_label,
            "week_label": f"{start} ~ {end}",
            "period": [start, end],
            "prev_week": prev_label,
            "prev_period": [
                prev_monday.strftime("%Y-%m-%d"),
                prev_sunday.strftime("%Y-%m-%d"),
            ],
            "stats": {
                "collected": collected,
                "reviewed": reviewed,
                "created": created,
                "need_manuscript": len(need_manuscript),
            },
            "need_manuscript": [
                {"title": it.get("title") or "", "note_path": it.get("note_path") or ""}
                for it in need_manuscript[:10]
            ],
            # AI 总结由调用方（路由）在线程池里补上，避免阻塞事件循环
            "digest": None,
            "digest_source_chars": sum(c.chars for c in (b_cands + c_cands)),
            "samples": {
                "b": self._sample_payload(b_pick),
                "c": self._sample_payload(c_pick),
                "b_total": len(b_cands),
                "c_total": len(c_cands),
            },
            "generated_at": vault_mod.now_iso(),
        }

    def _recent_notes(self, start: str, end: str) -> list[dict[str, Any]]:
        """取某时间段内入库/创建、未归档的 B/C 层笔记 + 抽样需要的特征。

        字数直接读文件（`notes` 表不存字数）。读失败按 0 处理 ——
        周报不能因为一个文件被占用就整页 500。
        """
        rows = self.db.query(
            "SELECT id, note_path, title, level, created_at, reviewed_at FROM notes "
            "WHERE archived = 0 AND level IN ('processed','note') "
            "AND date(COALESCE(reviewed_at, created_at)) BETWEEN ? AND ? "
            "ORDER BY id DESC",
            (start, end),
        )
        seen = self._seen_paths()
        out: list[dict[str, Any]] = []
        now = datetime.now()
        for r in rows:
            path = str(r["note_path"] or "")
            chars = self._chars_of(path)
            stamp = str(r["reviewed_at"] or r["created_at"] or "")
            age = 999.0
            if stamp:
                try:
                    age = max(0.0, (now - datetime.fromisoformat(stamp)).total_seconds() / 86400)
                except ValueError:
                    pass
            out.append(
                {
                    "note_path": path,
                    "title": str(r["title"] or ""),
                    "level": str(r["level"] or ""),
                    "chars": chars,
                    "age_days": age,
                    # 上一轮周报抽中过的降权（记录在 meta 表）
                    "seen_before": path in seen,
                }
            )
        return out

    def _seen_paths(self) -> set[str]:
        """上一轮周报抽中过的文件路径（逗号分隔存在 meta 里）。"""
        row = self.db.query_one("SELECT value FROM meta WHERE key = ?", ("recap_seen_paths",))
        if not row:
            return set()
        return {p for p in str(row["value"] or "").split("\n") if p}

    def _chars_of(self, note_path: str) -> int:
        """读笔记字数（读不到就是 0）。"""
        try:
            path = Path(self.cfg.vault.path) / note_path
            return len(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return 0

    def _sample_payload(self, picked: list[Any]) -> list[dict[str, Any]]:
        """抽样结果 → 前端卡片需要的字段（含摘要首段，供弹窗显示预览）。"""
        out: list[dict[str, Any]] = []
        for c in picked:
            out.append(
                {
                    "note_path": c.note_path,
                    "title": c.title,
                    "level": c.level,
                    "chars": c.chars,
                    "excerpt": self._excerpt(c.note_path),
                }
            )
        return out

    def _excerpt(self, note_path: str, limit: int = 160) -> str:
        """取正文前 `limit` 字（去掉 frontmatter 与标题行），给卡片做预览。"""
        try:
            path = Path(self.cfg.vault.path) / note_path
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        body = text
        if body.startswith("---"):
            parts = body.split("---", 2)
            if len(parts) >= 3:
                body = parts[2]
        lines = [ln.strip() for ln in body.splitlines()]
        # 跳过空行与 Markdown 标题
        content = [ln for ln in lines if ln and not ln.startswith("#")]
        joined = " ".join(content)
        return joined[:limit]

    def _digest_source(self, week_offset: int = 0, limit_chars: int = 6000) -> str:
        """拼给本地模型的输入：上周 B/C 层的标题 + 摘要片段。

        为什么要拼而不是逐篇调模型：本地 9B 模型一次调用几十秒，
        20 篇要跑十几分钟。这里把素材浓缩到一次调用能吃完的长度，
        让模型做"综述"而不是"逐篇摘要"。
        """
        now = datetime.now()
        monday = now - timedelta(days=now.weekday() + 7 * (week_offset + 1))
        monday = monday.replace(hour=0, minute=0, second=0, microsecond=0)
        sunday = monday + timedelta(days=6, hours=23, minutes=59, seconds=59)
        rows = self._recent_notes(
            monday.strftime("%Y-%m-%d"), sunday.strftime("%Y-%m-%d")
        )
        if not rows:
            return ""
        chunks: list[str] = []
        used = 0
        for r in rows:
            piece = f"· [{r['level']}] {r['title']}：{self._excerpt(r['note_path'], 200)}"
            if used + len(piece) > limit_chars:
                break
            chunks.append(piece)
            used += len(piece)
        return "\n".join(chunks)

    # -- AI 总结（本地模型） -----------------------------------------------
    def build_digest(self, week_offset: int = 0) -> dict[str, Any]:
        """让**本地模型**把上周 B/C 层的入库内容写成一段话。

        用户要求：「由本地大模型驱动，告诉你上周干了啥，语气可以生动活泼一点」。

        三点实现约束：

        1. **走 extract 链（本机 ollama）**，不是 create 链（外接 API）。
           用户明确要"本地大模型"，而且周报是随手点的，不该烧 API 额度。
        2. **一次调用吃完全部素材**：本地 9B 一次几十秒，逐篇会跑十几分钟。
           所以 `_digest_source` 把内容压到 6000 字再送进去，让模型做综述。
        3. **失败要说人话**：模型没起来/超时不能让弹窗整个白屏 ——
           返回 ok=False + 原因，前端降级成"这周没总结出来，但数字和抽样是真的"。

        这是同步阻塞方法（本地模型 20–60s），调用方必须在
        `asyncio.to_thread` 里跑，否则会把 uvicorn 事件循环冻住。
        """
        src = self._digest_source(week_offset)
        if not src.strip():
            return {
                "ok": True,
                "text": "上周没有新的入库内容，那就……好好休息一下？",
                "empty": True,
                "engine": "none",
            }

        prompt = (
            "你是一个帮人回顾知识库的助手。下面是我上周入库的笔记（B 层是从文章提炼的，"
            "C 层是我自己写的）。\n\n"
            f"{src}\n\n"
            "请用**生动活泼**的中文写一段 150–250 字的回顾，要求：\n"
            "1. 说清我上周大概在关注什么、做了哪些事，不要逐条罗列；\n"
            "2. 语气轻松，像朋友聊天，可以有恰当的比喻；\n"
            "3. 如果几篇笔记之间有关联，点出来；\n"
            "4. 不要编造笔记里没有的内容；\n"
            "5. 直接给正文，不要写「总结如下」这种前言。"
        )

        try:
            from app.providers.ai_service import get_ai_service

            svc = get_ai_service()
            raw = svc.router.complete(
                prompt,
                think=False,
                model=svc._model("extract"),  # noqa: SLF001 - 分链模型选择
                provider=svc._provider("extract"),  # noqa: SLF001
                # v71k：回顾正文 150–250 字（≈400 token），给 2 倍预算余量。
                max_tokens=max(1024, int(svc._budget("extract") or 0)),  # noqa: SLF001
            )
        except Exception as exc:  # noqa: BLE001 - 模型挂了不能让周报弹窗白屏
            return {
                "ok": False,
                "text": "",
                "error": f"本地模型没有响应（{type(exc).__name__}）。"
                "数字与抽样仍然是真实的，可以先看这些。",
                "engine": "local",
            }

        text = (raw or "").strip()
        return {
            "ok": bool(text),
            "text": text,
            "error": None if text else "本地模型返回了空内容",
            "engine": "local",
        }

    # -- 统一报表生成（v68）------------------------------------------------
    #
    # 用户要求：「【生成本周周报】按钮改为【生成报表】列表，列表中还可选
    # 【生成日报】【生成周报】【生成月报】，加一个[生成]按钮，逻辑改为
    # 列表选择报表种类，点击【生成】，调用本地大模型工作，
    # 进度在任务栏也要能看到；在弹出的窗口中有【保存报表】的按钮，
    # 点击会将报表存在 d 层的某一文件夹中」。
    #
    # 所以这里提供一个**统一入口** `build_report(kind, anchor)`：
    #   · kind = daily / weekly / monthly
    #   · 只生成、不落盘（用户点「保存报表」才写 D 层）
    #   · 全程 ai_activity 上报，顶栏任务栏能看到"生成报表 · 正在总结…"
    #   · 走 extract 链（本机 ollama），符合"本地大模型驱动"

    def _period_of(self, kind: str, anchor: datetime | None = None) -> tuple[str, str, str]:
        """算报表周期，返回 (标签, 起始日, 结束日)。

        · daily   = 当天
        · weekly  = 本周一 ~ 本周日
        · monthly = 本月 1 号 ~ 月末
        """
        now = anchor or datetime.now()
        # 未知类型必须报错：静默回退成周报会让人以为"月报生成了"，
        # 实际拿到的是周报内容 —— 这种错误在界面上完全看不出来。
        if kind not in ("daily", "weekly", "monthly"):
            raise ValueError(f"不支持的报表类型：{kind}")
        if kind == "daily":
            d = now.strftime("%Y-%m-%d")
            return f"日报 {d}", d, d
        if kind == "monthly":
            first = now.replace(day=1)
            # 下月 1 号减一天 = 本月最后一天（不用手算闰年）
            nxt = (first + timedelta(days=32)).replace(day=1)
            last = nxt - timedelta(days=1)
            a, b = first.strftime("%Y-%m-%d"), last.strftime("%Y-%m-%d")
            return f"月报 {now.strftime('%Y-%m')}", a, b
        monday = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        sunday = monday + timedelta(days=6)
        iso_y, iso_w, _ = monday.isocalendar()
        return (
            f"周报 {iso_y}-W{iso_w:02d}",
            monday.strftime("%Y-%m-%d"),
            sunday.strftime("%Y-%m-%d"),
        )

    def build_report(self, kind: str = "weekly") -> dict[str, Any]:
        """生成一份报表（只生成，不写盘）。

        同步阻塞（本地模型 20–60s），调用方必须放进 `asyncio.to_thread`。
        """
        from app.core import ai_activity

        if kind not in ("daily", "weekly", "monthly"):
            raise ValueError(f"不支持的报表类型：{kind}")

        label, start, end = self._period_of(kind)
        kind_cn = {"daily": "日报", "weekly": "周报", "monthly": "月报"}[kind]
        ai_activity.start(f"生成{kind_cn}", stage="汇总数据", est_s=45)

        try:
            # ① 统计（纯 SQL，很快）
            collected = metrics.collected_in_range(self.db, start, end)
            reviewed = metrics.items_reviewed_in_range(self.db, start, end)
            created = metrics.c_layer_created_in_range(self.db, start, end)
            need_manuscript = metrics.manuscript_missing_list(self.db, limit=10)

            ai_activity.update("读取入库内容")
            rows = self._recent_notes(start, end)
            b_list = [r for r in rows if r["level"] == "processed"]
            c_list = [r for r in rows if r["level"] == "note"]

            # ② 拼素材给模型（本地 9B 一次几十秒，必须一次喂完）
            src_parts: list[str] = []
            used = 0
            for r in rows:
                piece = f"· [{'B' if r['level'] == 'processed' else 'C'}] {r['title']}：{self._excerpt(r['note_path'], 180)}"
                if used + len(piece) > 6000:
                    break
                src_parts.append(piece)
                used += len(piece)

            ai_activity.update("本地模型正在写")
            narrative = ""
            engine = "none"
            narrative_error = ""
            if src_parts:
                prompt = (
                    f"这是我的知识库{label}期间的内容。请写一份生动的中文小结（200–320 字）：\n"
                    "1. 说清我这段时间在关注什么、做了什么，不要逐条罗列；\n"
                    "2. 语气轻松，可以有恰当的比喻；\n"
                    "3. 如果几篇之间有关联，点出来；\n"
                    "4. 不要编造内容里没有的事；\n"
                    "5. 直接给正文，不要写「总结如下」。\n\n"
                    + "\n".join(src_parts)
                )
                try:
                    from app.providers.ai_service import get_ai_service

                    svc = get_ai_service()
                    narrative = str(
                        svc.router.complete(
                            prompt,
                            think=False,
                            model=svc._model("extract"),  # noqa: SLF001
                            provider=svc._provider("extract"),  # noqa: SLF001
                            # v71k：报表叙述比回顾长（300–500 字），给同样余量。
                            max_tokens=max(1024, int(svc._budget("extract") or 0)),  # noqa: SLF001
                        )
                        or ""
                    ).strip()
                    engine = "local"
                except Exception as exc:  # noqa: BLE001 - 模型挂了仍要有报表
                    narrative = ""
                    engine = f"failed:{type(exc).__name__}"
                    # v58：数字统计仍然有效，但必须把"小结没生成"如实告诉前端。
                    # 原来只塞在 engine 字段里，前端只看 ok，用户以为生成成功
                    # 却不知道少了小结段 —— 这是"静默降级"的老毛病。
                    narrative_error = f"{type(exc).__name__}: {str(exc)[:120]}"

            ai_activity.update("排版")
            body = self._render_report(
                label, start, end, collected, reviewed, created,
                need_manuscript, b_list, c_list, narrative,
            )
            return {
                "ok": True,
                "kind": kind,
                "label": label,
                "period": [start, end],
                "stats": {
                    "collected": collected,
                    "reviewed": reviewed,
                    "created": created,
                    "need_manuscript": len(need_manuscript),
                },
                "counts": {"b": len(b_list), "c": len(c_list)},
                "narrative": narrative,
                "engine": engine,
                # v58：模型失败时为非空，前端据此提示"小结没生成，统计仍可用"
                "narrative_error": narrative_error,
                "body": body,
                "generated_at": vault_mod.now_iso(),
            }
        finally:
            ai_activity.finish()

    def _render_report(
        self,
        label: str,
        start: str,
        end: str,
        collected: int,
        reviewed: int,
        created: int,
        need_manuscript: list[dict[str, Any]],
        b_list: list[dict[str, Any]],
        c_list: list[dict[str, Any]],
        narrative: str,
    ) -> str:
        """把报表渲染成 Markdown。

        v68 重写（用户反馈「报表的生成太简陋了，也要改进」）。

        旧版只有一张三行表格 + 三个清单，读起来像日志。
        新版按"人看报表的顺序"组织：

          ① 摘要卡：一行 ASCII 进度条，直观看出采集→入库的转化
          ② 本段时间线：按天分组的采集量（长什么样一眼可见）
          ③ 入库明细：B/C 层分列，带字数与占比
          ④ 主题词：从标题里抽的高频词（不需要模型，纯统计）
          ⑤ 待办建议：明确告诉用户"接下来做什么"

        v71ar：同时生成 Markdown 表格与 Mermaid `xychart-beta` 趋势图，
        报表弹窗会渲染成阅读视图；ASCII 条形保留给纯 md 阅读器兼容。
        """
        total_in = collected + reviewed + created
        lines = [
            f"# {label}",
            "",
            f"> 周期：`{start}` ~ `{end}`　·　生成于 {vault_mod.now_iso()}",
            "",
            "## ① 这段时间做了什么",
            "",
            "```",
            self._ascii_bar("采集", collected, total_in),
            self._ascii_bar("核准入库", reviewed, total_in),
            self._ascii_bar("原创写作", created, total_in),
            "```",
            "",
        ]

        if narrative:
            lines += ["> **小结**", ">", *[f"> {ln}" for ln in narrative.split("\n") if ln.strip()], ""]

        # v71ar：汇总表 —— 报表弹窗用 markdown-it 表格渲染，纯 md 阅读器也能看
        lines += [
            "| 指标 | 数量 |",
            "| --- | ---: |",
            f"| 采集 | {collected} |",
            f"| 核准入库 | {reviewed} |",
            f"| 原创写作 | {created} |",
            f"| B 层笔记 | {len(b_list)} |",
            f"| C 层笔记 | {len(c_list)} |",
            "",
        ]

        # ② 按天分布（从 b/c 列表的 age_days 推不出来，改查 items 的采集日）
        daily = self._daily_counts(start, end)
        if daily:
            peak = max((v for _, v in daily), default=1) or 1
            lines += ["## ② 每天采集量", "", "```"]
            for d, v in daily:
                bar = "█" * max(0, round((v / peak) * 24)) if v else ""
                lines.append(f"{d[5:]}  {bar} {v}")
            lines += ["```", ""]
            # v71ar：同一份数据再画一张真趋势图（报表弹窗渲染，md 阅读器忽略）
            xs = ", ".join(f'"{d[5:]}"' for d, _ in daily)
            ys = ", ".join(str(v) for _, v in daily)
            lines += [
                "```mermaid",
                "xychart-beta",
                '    title "每日采集量"',
                f"    x-axis [{xs}]",
                f'    y-axis "篇" 0 --> {peak}',
                f"    bar [{ys}]",
                "```",
                "",
            ]

        # ③ 入库明细
        lines += ["## ③ 入库明细", ""]
        if b_list:
            lines += [f"### B 层 · 提炼稿（{len(b_list)} 篇）", ""]
            bchars = sum(int(r.get("chars") or 0) for r in b_list)
            lines += [
                f"> 合计 {bchars:,} 字，平均 {bchars // max(1, len(b_list)):,} 字/篇",
                "",
            ]
            lines += [f"- **{r['title']}** — {int(r.get('chars') or 0):,} 字" for r in b_list[:40]]
            if len(b_list) > 40:
                lines.append(f"- …另有 {len(b_list) - 40} 篇")
            lines.append("")
        else:
            lines += ["B 层这期间没有新入库。", ""]

        if c_list:
            lines += [f"### C 层 · 原创（{len(c_list)} 篇）", ""]
            cchars = sum(int(r.get("chars") or 0) for r in c_list)
            lines += [
                f"> 合计 {cchars:,} 字，平均 {cchars // max(1, len(c_list)):,} 字/篇",
                "",
            ]
            lines += [f"- **{r['title']}** — {int(r.get('chars') or 0):,} 字" for r in c_list[:40]]
            if len(c_list) > 40:
                lines.append(f"- …另有 {len(c_list) - 40} 篇")
            lines.append("")
        else:
            lines += ["C 层这期间没有新创作。", ""]

        # ④ 主题词（纯统计，不花模型）
        freq = self._title_terms(b_list + c_list)
        if freq:
            lines += ["## ④ 高频主题", ""]
            lines.append("　".join(f"`{w}` ×{n}" for w, n in freq[:12]))
            lines.append("")

        # ⑤ 待办
        todos: list[str] = []
        if need_manuscript:
            todos.append(
                f"补 {len(need_manuscript)} 篇的个人手稿（"
                + "、".join(str(it.get("title") or "未命名") for it in need_manuscript[:3])
                + ("…" if len(need_manuscript) > 3 else "")
                + "）"
            )
        stuck = self._stuck_count()
        if stuck:
            todos.append(f"处理 {stuck} 条卡住的素材（抓取失败 / AI 失败），去「失败」页看原因")
        if collected and not reviewed:
            todos.append("这期间只采集没入库 —— 抽空把待审阅的过一遍，否则库里都是半成品")
        if not c_list:
            todos.append("这期间没有原创 —— 光收集不输出，知识会一直停在别人的观点上")
        lines += ["## ⑤ 建议下一步", ""]
        if todos:
            lines += [f"{i + 1}. {t}" for i, t in enumerate(todos)]
        else:
            lines += ["没有明显待办，保持节奏就行。"]
        lines.append("")
        return "\n".join(lines)

    # -- 报表辅助 -------------------------------------------------------
    def _ascii_bar(self, name: str, value: int, total: int, width: int = 22) -> str:
        """一行 ASCII 条形（等宽字体里对齐）。"""
        n = 0 if not total else round((value / total) * width)
        bar = "█" * max(0, n)
        return f"{name:<6} {bar:<{width}} {value:>5}"

    def _daily_counts(self, start: str, end: str) -> list[tuple[str, int]]:
        """区间内按天的采集量（只统计有数据的天，避免长串 0）。"""
        try:
            rows = self.db.query(
                "SELECT date(created_at) AS d, COUNT(*) AS n FROM items "
                "WHERE date(created_at) BETWEEN ? AND ? GROUP BY d ORDER BY d",
                (start, end),
            )
        except Exception:  # noqa: BLE001 - 报表不能因为一个统计挂掉
            return []
        return [(str(r["d"]), int(r["n"])) for r in rows if r["d"]]

    def _title_terms(self, rows: list[dict[str, Any]], top: int = 12) -> list[tuple[str, int]]:
        """从标题里抽高频词（纯统计，不调模型）。

        中文不分词也能粗抽：按标点/空白切开，取 2–6 字片段。
        这不够"准"，但报表里给的是"这阵子在关心什么"的直觉，够用。
        """
        import re
        from collections import Counter

        cnt: Counter[str] = Counter()
        for r in rows:
            title = str(r.get("title") or "")
            for part in re.split(r"[\s，。、·：:；;！!？?（）()\[\]【】\-—|]+", title):
                p = part.strip()
                if 2 <= len(p) <= 6 and not p.isdigit():
                    cnt[p] += 1
        # 只保留出现 ≥2 次的（出现 1 次的无法说明"主题"）
        return [(w, n) for w, n in cnt.most_common(top) if n >= 2][:top]

    def _stuck_count(self) -> int:
        """卡住的素材数（抓取失败 + AI 失败）。"""
        try:
            return int(
                self.db.scalar(
                    "SELECT COUNT(*) FROM items WHERE status IN ('extract_failed','ai_failed')",
                    (),
                )
                or 0
            )
        except Exception:  # noqa: BLE001
            return 0

    def save_report(self, kind: str, body: str, label: str) -> dict[str, Any]:
        """把报表存到 D 层 `_reports/reports/`（v68 新增的子目录）。

        为什么不放 `_reports/` 根：那里已经有 `logs/` 与自动周报，
        手动生成的报表混在一起会很快看不出哪份是哪份。单独一个
        `reports/` 子目录，文件名带类型与日期。
        """
        cfg = self.cfg
        base = cfg.vault.dir("reports") / "reports"
        base.mkdir(parents=True, exist_ok=True)
        safe = str(label).replace("/", "-").replace("\\", "-").strip() or kind
        path = vault_mod.unique_path(base, safe)
        vault_mod.write_note(
            path,
            {
                "type": "report",
                "kind": kind,
                "generated": vault_mod.now_iso(),
            },
            body,
        )
        return {"ok": True, "path": path.as_posix(), "relative": f"_reports/reports/{path.name}"}

    # -- 自动周报调度 -----------------------------------------------------
    def should_generate_weekly(self) -> bool:
        """判断当前是否到了周报生成时间（每周日 21:00）。"""
        if not self.cfg.maintain.weekly_report:
            return False
        now = datetime.now()
        if now.weekday() != self.cfg.maintain.weekly_report_weekday:
            return False
        if now.hour < self.cfg.maintain.weekly_report_hour:
            return False
        # 同一天只生成一次
        key = f"weekly_report_{now.strftime('%Y-%m-%d')}"
        # 已生成过（meta 里有这个 key）→ 不用再生成
        return not self.db.query_one("SELECT value FROM meta WHERE key = ?", (key,))

    def mark_weekly_generated(self) -> None:
        now = datetime.now()
        key = f"weekly_report_{now.strftime('%Y-%m-%d')}"
        self.db.write(
            lambda conn: conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                (key, vault_mod.now_iso()),
            )
        )


_recap: RecapService | None = None


def get_recap_service() -> RecapService:
    global _recap
    if _recap is None:
        _recap = RecapService()
    return _recap
