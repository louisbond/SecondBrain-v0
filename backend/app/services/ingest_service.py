"""A 层采集服务：解析 → 去重 → 入队 → 落盘。

对齐 v0.5.0 §5.1 / §5.4：
    批量粘贴 → 智能解析 → 预览 → 精确去重 + 向量软提示 → 生成 extract job
    → 后台处理（抓取/转写/AI）→ 状态机流转 → 隔天集中核准

状态机（§5.4）：
    queued → extracting ─┬→ extracted → ai_processing ─┬→ pending_review → reviewed
                         └→ extract_failed（手动粘贴→extracted）  └→ ai_failed
"""

from __future__ import annotations

import logging
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.core import vault as vault_mod
from app.core.config import get_config
from app.core.db import get_db
from app.core.parser import (
    PLATFORM_LABELS,
    ParsedLink,
    canonical_source_url,
    detect_platform,
)
from app.core.transcript import strip_timestamps
from app.services.ingest import dedupe


def _queue_full() -> type[Exception]:
    """延迟取 `QueueFull` —— 直接顶部导入会成环。

    环是这样形成的：`workers.queue` →（导入）`ingest.dispatch`
    →（导入）`ingest_service` →（导入）`workers.queue`。

    `dispatch` 里已经用函数内导入打断了这个环；这里同样处理。
    """
    from app.workers.queue import QueueFull

    return QueueFull

logger = logging.getLogger(__name__)

# 状态机合法迁移
VALID_TRANSITIONS: dict[str, set[str]] = {
    # queued 也允许直达 extracted（用户手动提供内容时）
    "queued": {"extracting", "extract_failed", "extracted", "cancelled"},
    "extracting": {"extracted", "extract_failed"},
    # v31：采集完成后**不再自动排 AI job**（AI 加工是加工区的活，
    # 要模板/字数档位/用户确认）。原文就绪 → 待用户触发 AI。
    "extracted": {
        # v71aq：补传视频重跑 ASR 时从这里退回「抓取中」
        "extracting",
        "ai_processing",
        "ai_failed",
        "raw_ready",
        # v58：加工区的 AI 总结就是直接在「已抓取」条目上跑的（用户从审阅
        # 区通过后不会先手工点「进待加工」）。总结成功后要能直接进「待手核」，
        # 否则状态永远停在「待加工」，用户在任务栏看不到它已经完成。
        "pending_review",
        # 抓取阶段先落 A 层再排 ASR job。若 ASR 失败（本地模型读不到字幕/
        # 音频），条目要退回「待采集」而不是停在「已采集」——
        # 否则用户看到一条"采集成功"但正文里什么都没有的素材。
        "extract_failed",
        "queued",
    },
    "raw_ready": {
        "ai_processing",
        "pending_review",
        "ai_failed",
        "extracting",
        # 重试路径：ASR 失败过的条目点「重试」要能回队列重跑抓取+转写。
        # 原来缺这条 → transition 静默拒绝，条目卡在 raw_ready，
        # 但 extract job 照排（状态机被绕过，用户看不到「排队中」）。
        "queued",
        # 用户点选「未加工」条目 → 进待加工队列（再点一下退回）
        "ready_to_parse",
        # 重试路径：raw_ready → extracted → ai_processing
        # （retry 接口先回 extracted 再排 ai job）
        "extracted",
    },
    # 待加工：用户点选进来的条目；加工成功 → 待入库，失败/取消 → 退回未加工
    "ready_to_parse": {
        # v71ar：待加工条目也能补传视频重跑 ASR（TaskRow.canTranscribe 不判状态）
        "extracting",
        "raw_ready",
        "pending_review",
        "extracted",
        "ai_failed",
        # v68：待加工 → 加工中。这是跑 AI 的**主路径**（用户先点进待加工队列
        # 再点 AI 总结），原来缺这条 → transition 静默拒绝 → 任务栏永远看不到
        # 「加工中」计数。用户反馈的"状态栏没同步到加工中"就是这个。
        "ai_processing",
    },
    "extract_failed": {"extracted", "queued", "cancelled", "extracting"},
    "ai_processing": {"pending_review", "ai_failed"},
    "ai_failed": {
        "extracting",
        "ai_processing",
        "pending_review",
        "queued",
        # 「重试」按钮要把条目退回「已抓取」再重跑 AI 阶段。
        # 原来 items.py 写的是 extracted，但这条迁移不在表里 →
        # transition 静默返回 False，条目永远留在 ai_failed。
        "extracted",
    },
    "pending_review": {
        "extracting",
        "reviewed",
        "pending_review",
        # v71g（用户 2026-11-28）：「加工中始终为零」。
        #
        # 「重新分析」是在 pending_review 的条目上点的，但这里没有
        # → ai_processing 这条迁移，`transition()` 静默拒绝，
        # 状态一直停在 pending_review，任务栏「加工中」永远是 0。
        "ai_processing",
        # v0.14：任务栏 ✕「终止」要把待手核的条目也送进失败组
        # （用户否掉这条）。没有这条迁移，terminate_target 说能转、
        # 状态机却静默拒绝，条目卡在原地从任务栏消失。
        "ai_failed",
        # v31：ASR 失败过的条目点「重试」要能回队列重跑抓取+转写
        # （正文只有一句简介时，pending_review 的摘要是没意义的）。
        "queued",
        # v0.7.9：待核准条目补传视频转写后，旧摘要一定过期，
        # 必须能回到「已抓取 → 原文就绪」重新走 AI，否则摘要永远对不上正文。
        "extracted",
    },
    "reviewed": {"archived"},
    "archived": {"pending_review"},
    # v73：cancelled 原来有入边无出边 —— 老库里残留的已取消条目既不显示
    # 也无法重试/删除，永久死胡同。给一条回队列的路，可重新采集。
    "cancelled": {"queued"},
}

STATUS_LABELS: dict[str, str] = {
    "queued": "排队中",
    "extracting": "抓取中",
    "extracted": "已抓取",
    "raw_ready": "未加工",
    "ready_to_parse": "待加工",
    "extract_failed": "抓取失败",
    "ai_processing": "AI 处理中",
    "ai_failed": "AI 失败",
    "pending_review": "待入库",
    "reviewed": "已入库",
    "archived": "已归档",
    "cancelled": "已取消",
}


@dataclass
class SubmitResult:
    """一次批量提交的结果汇总。"""

    accepted: list[dict[str, Any]] = field(default_factory=list)
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    similar: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    batch_limit: int = 100

    def summary(self) -> str:
        return (
            f"本轮 {len(self.accepted) + len(self.duplicates) + len(self.rejected)} 条："
            f"成功 {len(self.accepted)}、重复 {len(self.duplicates)}、"
            f"拒绝 {len(self.rejected)}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "duplicates": self.duplicates,
            "similar": self.similar,
            "rejected": self.rejected,
            "truncated": self.truncated,
            "batch_limit": self.batch_limit,
            "summary": self.summary(),
        }


#: 审阅区可见的状态（v70s 从后端定义，前端不再自己筛）。
#:
#: 判据：**还没写入 A 层的都要在这里**。少一个状态，那批素材就会
#: "任务栏有数字、审阅区是空的"，而且完全静默 —— 这个 bug 反复出现过
#: （v70g 漏 extract_failed、v70s 之前漏过 extracting）。
#:
#: 与前端 `stages.js` 的 REVIEWABLE 必须一致；改这里记得同步改那里，
#: 并有 `test_review_queue_statuses_in_sync` 兜着。
#:
#: ## v71u（用户 2026-11-30）：「你全放审阅区，那核准区是干什么用的」
#:
#: `pending_review` / `ai_failed` 被移出。它们**已经在 A 层**（`inbox_path`
#: 指向 `01_Inbox`），而且已经跑过 AI 总结 —— 那是**核准区**的活
#: （核准 → 写 B 层）。
#:
#: 之前把它们一起收进来，造成同一条素材在两个区域同时出现：
#:   · 采集区「审阅」：显示它，按钮写「审阅通过（A 层）」—— 但它早就在 A 层了
#:   · 加工区「核准」：同一个标题又出现一次
#: 用户截图里「6 篇」全列在审阅区，而加工区核准区只有 3 条，就此产生。
#:
#: 现在的边界与用户 2026-11-22 确认的流程严格对齐：
#:   解析 → 等待 → 采集中 → **待审阅**（extracted，缓存区，未入 A）
#:   →【审阅通过】→ 待加工（raw_ready，已在 A）→【AI 总结】→ **待手核**
#:   →【核准】→ 写 B 层
#:
#: 所以审阅区只认「还没入 A 层」的两类，`extract_failed` 保留：
#: 它同样停在缓存区、同样需要用户就地重试/补正文/删除。
_REVIEW_QUEUE_STATUSES = (
    "extracted",       # 采集中完毕，等审阅 ← 审阅区从这里开始
    "extract_failed",  # 抓取/转写失败，最需要被看到（能就地重试/补正文/删除）
)
#: v71d（用户 2026-11-28）：**还没采完的不进审阅区**。
#:
#: 用户原话：「【解析】操作-等待-采集中-待审阅-【审阅通过】操作-待加工
#: -【ai总结】操作-待手核。一般【采集中】完毕的任务再到【审阅】区和
#: 【待审阅】列表中显示比较好」。
#:
#: 所以 `queued`（等待）与 `extracting`（采集中）移出白名单 —— 它们
#: 还没有内容可审，混在待审列表里会让用户以为"还没审过的也算待审"，
#: 也会让「审阅通过」按钮对着空正文。
#:
#: 这两个状态仍然在**任务栏**可见（「N 采集中」），只是不进审阅区。
_REVIEW_EXCLUDED_IN_PROGRESS = ("queued", "extracting")


class IngestService:
    """采集入队服务。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self.db = get_db()

    # -- 解析 -------------------------------------------------------------
    #
    # 批次 6 第 1 步：实现搬进了 `services/ingest/url_parser.py`
    # （只读、纯判断，是最安全的一块）。这里保留同名方法做**薄转发**，
    # 因为 `collect.py` 等调用方用的是 `svc.preview()` —— 签名不变，
    # 20 处调用方零改动。
    def parse(self, text: str) -> list[ParsedLink]:
        from app.services.ingest import url_parser

        return url_parser.parse(text)

    def preview(self, text: str) -> dict[str, Any]:
        """采集页预览：解析 + 标记已存在/相似。"""
        from app.services.ingest import url_parser

        return url_parser.preview(
            text, self.db, int(self.cfg.collect.batch_limit)
        )

    def _existing_map(self) -> dict[str, dict[str, Any]]:
        from app.services.ingest import url_parser

        return url_parser.existing_map(self.db)

    # -- 提交 -------------------------------------------------------------
    def _expand_if_needed(self, url: str, platform: str) -> str:
        """短链展开 —— 实现见 `services/ingest/url_parser.expand_if_needed`。"""
        from app.services.ingest import url_parser

        return url_parser.expand_if_needed(
            url, platform, int(self.cfg.collect.web_timeout)
        )

    def _record_alive(self, row: Any) -> bool:
        """这条记录还算不算存在 —— 实现见 `url_parser.record_alive`。"""
        from app.services.ingest import url_parser

        return url_parser.record_alive(row)

    def submit(
        self,
        entries: list[dict[str, Any]],
        force_similar: bool = False,
    ) -> SubmitResult:
        """提交批量采集。

        entries 每项：{url, platform?, title?, force?}
        精确去重（UNIQUE 冲突）→ 已存在则拒绝并提示；
        向量相似度 > 0.85 → 软提示（不阻断，除非 force）。
        """
        result = SubmitResult(batch_limit=self.cfg.collect.batch_limit)
        limit = self.cfg.collect.batch_limit

        for entry in entries[:limit]:
            url = str(entry.get("url") or "").strip()
            if not url:
                result.rejected.append(
                    {"url": url, "reason": "empty_url", "message": "URL 为空"}
                )
                continue

            platform = str(entry.get("platform") or detect_platform(url))
            url = self._expand_if_needed(url, platform)
            canonical = canonical_source_url(url, platform)
            title = str(entry.get("title") or "").strip()

            # 该不该收 —— 精确重复 / 相似提示 / 放行，判定全在 dedupe 层
            verdict = dedupe.evaluate(
                db=self.db,
                canonical=canonical,
                title=title,
                force=bool(force_similar or entry.get("force")),
                threshold=self.cfg.duplicate.vector_threshold,
            )
            if verdict.kind == dedupe.KIND_DUPLICATE:
                result.duplicates.append(
                    {
                        "url": canonical,
                        "id": verdict.item_id,
                        "title": verdict.title,
                        "status": verdict.status,
                        "reason": "exact_duplicate",
                        "message": "已存在（"
                        f"{STATUS_LABELS.get(verdict.status, verdict.status)}）",
                    }
                )
                continue
            if verdict.kind == dedupe.KIND_SIMILAR:
                result.similar.append(
                    {
                        "url": canonical,
                        "platform": platform,
                        "title": title,
                        "candidates": list(verdict.candidates),
                        "message": dedupe.SIMILAR_MESSAGE,
                    }
                )
                continue

            item_id = self._insert_item(
                canonical, platform, title, collect_audio=bool(entry.get("collect_audio"))
            )
            if item_id is None:
                result.rejected.append(
                    {
                        "url": canonical,
                        "reason": "duplicate_conflict",
                        "message": "并发写入冲突，URL 已存在",
                    }
                )
                continue

            # 批次 6 第 4 步：`_enqueue` 现在会抛 `QueueFull`（它走 dispatch 了）。
            # 这里必须接住，否则**整批提交会 500**，而用户其实只想看到
            # "这条没排上，等前面的处理完再试"。
            #
            # 注意顺序：`_insert_item` 已经把条目建出来了，所以入队失败
            # 必须把这条刚建的删掉，否则又是一条停在 queued 的僵尸
            # （正是批次 4 在上传接口修过的那个问题）。
            try:
                self._enqueue(item_id, "extract", priority=5)
            except Exception as exc:
                # `except _queue_full()` 这种写法不直白，改成先抓 Exception
                # 再判断 —— 顺便避免"延迟导入的类在 except 子句里求值"
                # 这种容易被误解的语义。
                if not isinstance(exc, _queue_full()):
                    raise
                self._discard_unenqueued_item(item_id)
                result.rejected.append(
                    {
                        "url": canonical,
                        "reason": "queue_full",
                        "message": str(exc),
                        "queue_full": True,
                        "depth": getattr(exc, "depth", 0),
                        "limit": getattr(exc, "limit", 0),
                    }
                )
                continue
            result.accepted.append(
                {
                    "id": item_id,
                    "url": canonical,
                    "platform": platform,
                    "platform_label": PLATFORM_LABELS.get(platform, platform),
                    "title": title,
                    "status": "queued",
                }
            )

        if len(entries) > limit:
            result.truncated = True
            for entry in entries[limit:]:
                result.rejected.append(
                    {
                        "url": str(entry.get("url") or ""),
                        "reason": "batch_limit",
                        "message": f"单次提交上限 {limit} 条，超出部分未入队",
                    }
                )
        return result

    def _discard_unenqueued_item(self, item_id: int) -> None:
        """删掉一条"建了条目但没能入队"的记录（队列满时用）。

        ## 为什么必须删

        `submit()` 的顺序是「先 insert 条目 → 再 enqueue」。队列满时
        enqueue 抛 `QueueFull`，如果只是 continue，库里就留下一条
        `queued` 但没有任何 job 的僵尸 —— 用户看到"导入失败"，
        任务栏却有一条永远不动的条目。批次 4 在上传接口修过同一个问题，
        这次在 `submit` 里再出现一次（两条路各写一份代码的代价）。

        只删 items 行与它的 jobs：缓存 md 还没写（那时还在解析阶段）、
        音频是内容寻址的共享资源，都不能动。
        """

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM jobs WHERE item_id = ?", (item_id,))
            conn.execute("DELETE FROM items WHERE id = ?", (item_id,))

        try:
            self.db.write_tx(_run)
        except Exception as exc:  # noqa: BLE001 - 清理失败不该盖住原始错误
            logger.warning("清理未入队条目失败 item=%s：%s", item_id, exc)

    def _similar_candidates(self, url: str, title: str) -> list[dict[str, Any]]:
        """向量软提示 —— 实现见 `services/ingest/dedupe.similar_candidates`。

        `submit()` 已经不走这里了（它直接调 `dedupe.evaluate`）。
        保留这个方法是因为它是**对外可观测的行为**，单测和排查脚本
        会直接打它来确认阈值是否生效；删掉等于让阈值无法被单独验证。
        """
        from app.services.ingest import dedupe

        return list(
            dedupe.similar_candidates(
                url, title, self.cfg.duplicate.vector_threshold
            )
        )

    def _insert_item(
        self, url: str, platform: str, title: str, collect_audio: bool = False
    ) -> int | None:
        """插入新条目；若同 URL 已有**死记录**则把它复活成排队中。

        v70k（用户 2026-11-23）：「源文件已被删除的任务，这里显示已存在，
        逻辑有问题」。调用方已经用 `_record_alive` 判掉活记录，所以到这里
        撞唯一约束的只可能是死记录（文件/正文都没了）。

        以前直接 `return None`，于是采集**静默失败**，用户看到「已存在跳过」
        却什么都没有 —— 正是他截图里的样子。现在复活它：清空旧内容与状态，
        重新排队。
        """
        now = vault_mod.now_iso()

        def _run(conn: sqlite3.Connection) -> int | None:
            try:
                cur = conn.execute(
                    "INSERT INTO items(source_url, platform, title, status, collect_audio, created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        url,
                        platform,
                        title or None,
                        "queued",
                        1 if collect_audio else 0,
                        now,
                    ),
                )
                # sqlite3.Cursor.lastrowid 类型是 int | None；INSERT 后必有值
                assert cur.lastrowid is not None
                return int(cur.lastrowid)
            except sqlite3.IntegrityError:
                # 死记录：原地复活，别让用户卡在"已存在"
                row = conn.execute(
                    "SELECT id FROM items WHERE source_url = ?", (url,)
                ).fetchone()
                if row is None:
                    return None
                item_id = int(row["id"])
                conn.execute(
                    "UPDATE items SET platform = ?, title = ?, status = 'queued', "
                    "raw_text = NULL, ai_summary = NULL, asr = 0, audio_path = NULL, "
                    "inbox_path = NULL, processed_path = NULL, error_reason = NULL, "
                    "error_detail = NULL, collect_audio = ?, created_at = ?, "
                    "processed_at = NULL WHERE id = ?",
                    (
                        platform,
                        title or None,
                        1 if collect_audio else 0,
                        now,
                        item_id,
                    ),
                )
                conn.execute("DELETE FROM jobs WHERE item_id = ?", (item_id,))
                return item_id

        return self.db.write_tx(_run)

    # -- 队列 -------------------------------------------------------------
    def _enqueue(self, item_id: int, kind: str, priority: int = 5) -> int:
        """给条目排任务（走 `dispatch`，因此受配额与状态语义约束）。

        ## 为什么不能自己写 SQL（批次 6 第 4 步修的真漏洞）

        这里原来直接 `INSERT INTO jobs(...)` —— **完全绕过 `JobQueue.enqueue`**。
        后果是批次 4 加的配额检查在**采集主路径上从来没生效过**：
        批量粘贴 50 条链接时，`/api/collect/submit` 会一条不拒地全部入队，
        而上传接口那条路有预检。同一个上限，两条路两种行为。

        真机验证抓到的证据：上限设 2，连提交 3 条，`accepted=3`。

        现在统一走 `dispatch()`，也就同时获得"容量 → 状态 → 入队，
        失败回滚"这套保证。

        :raises QueueFull: 队列满（调用方 `submit()` 会把它翻成
            `rejected` 里的一条，而不是让整批失败）
        """
        from app.services.ingest import dispatch as dispatch_mod

        res = dispatch_mod.dispatch(
            item_id=item_id,
            kind=kind,
            priority=priority,
            svc=self,
        )
        if not res.ok:
            if res.queue_full:
                from app.workers.queue import QueueFull

                raise QueueFull(res.depth, res.limit)
            raise RuntimeError(res.message)
        return int(res.job_id or 0)

    # -- 状态流转 ---------------------------------------------------------
    def transition(
        self,
        item_id: int,
        to_status: str,
        error_reason: str | None = None,
        error_detail: str | None = None,
    ) -> bool:
        """状态机流转（非法迁移拒绝）。"""

        def _run(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                "SELECT status FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is None:
                return False
            current = row["status"]
            if current == to_status:
                return True
            if to_status not in VALID_TRANSITIONS.get(current, set()):
                # **必须留下痕迹**：这里原来直接 return False，
                # 调用方全都忽略返回值 → 非法迁移变成"条目静默卡死"，
                # 界面上看不出任何异常。只有加日志才查得到。
                logger.warning(
                    "拒绝非法状态迁移：item=%s %s → %s", item_id, current, to_status
                )
                return False
            conn.execute(
                "UPDATE items SET status = ?, error_reason = ?, error_detail = ?, "
                "processed_at = ? WHERE id = ?",
                (
                    to_status,
                    error_reason,
                    error_detail,
                    vault_mod.now_iso(),
                    item_id,
                ),
            )
            return True

        return self.db.write(_run)

    def update_item(
        self,
        item_id: int,
        title: str | None = None,
        raw_text: str | None = None,
        extractor: str | None = None,
        asr: bool | None = None,
        inbox_path: str | None = None,
        processed_path: str | None = None,
        media_url: str | None = None,
        audio_path: str | None = None,
        audio_hash: str | None = None,
        audio_ms: int | None = None,
        status: str | None = None,
        error_reason: str | None = None,
        error_detail: str | None = None,
        ai_summary: str | None = None,
        ai_summary_type: str | None = None,
        ai_model: str | None = None,
        layout_text: str | None = None,
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if title is not None:
            sets.append("title = ?")
            params.append(title)
        if raw_text is not None:
            sets.append("raw_text = ?")
            params.append(raw_text)
        if extractor is not None:
            sets.append("extractor = ?")
            params.append(extractor)
        if asr is not None:
            sets.append("asr = ?")
            params.append(1 if asr else 0)
        if inbox_path is not None:
            sets.append("inbox_path = ?")
            params.append(inbox_path)
        if processed_path is not None:
            sets.append("processed_path = ?")
            params.append(processed_path)
        if media_url is not None:
            sets.append("media_url = ?")
            params.append(media_url)
        if audio_path is not None:
            sets.append("audio_path = ?")
            params.append(audio_path)
        if audio_hash is not None:
            sets.append("audio_hash = ?")
            params.append(audio_hash)
        if audio_ms is not None:
            sets.append("audio_ms = ?")
            params.append(audio_ms)
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if error_reason is not None:
            sets.append("error_reason = ?")
            params.append(error_reason)
        if error_detail is not None:
            sets.append("error_detail = ?")
            params.append(error_detail)
        if ai_summary is not None:
            sets.append("ai_summary = ?")
            params.append(ai_summary)
        if ai_summary_type is not None:
            sets.append("ai_summary_type = ?")
            params.append(ai_summary_type)
        if ai_model is not None:
            sets.append("ai_model = ?")
            params.append(ai_model)
        # v60：审阅区可以直接改排版稿；传空字符串表示清掉（回到「不排版」）
        if layout_text is not None:
            sets.append("layout_text = ?")
            params.append(layout_text or None)
        if not sets:
            return
        params.append(item_id)

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                f"UPDATE items SET {', '.join(sets)} WHERE id = ?", params
            )

        self.db.write(_run)

    # -- 手动补充（extract_failed 兜底）----------------------------------
    def manual_fill(self, item_id: int, text: str, title: str | None = None) -> bool:
        """行内手动粘贴 → 直接落 A 层，extractor=manual，不再重试。"""
        text = (text or "").strip()
        if not text:
            return False

        row = self.db.query_one(
            "SELECT source_url, platform, title FROM items WHERE id = ?", (item_id,)
        )
        if row is None:
            return False

        title = title or row["title"] or f"手动补充-{item_id}"

        # 已有原文文件就**更新它**，别再新建一个
        # （否则同一条目会出现两个文件：一个旧的空壳 + 一个新的正文）
        path = self._update_inbox_body(item_id, title, text)
        if path is None:
            # v70：手工补齐仍是采集阶段 → 写缓存区，审阅通过才入 A 层
            path = self._write_inbox(
                url=row["source_url"] or "",
                platform=row["platform"] or "web",
                title=title,
                text=text,
                extractor="manual",
                asr=False,
                staged=True,
            )
        self.update_item(
            item_id,
            title=title,
            raw_text=text,
            extractor="manual",
            asr=False,
            inbox_path=path.as_posix(),
        )
        # 采集链路到此为止：原文就绪后不再自动调模型，
        # 摘要/标签由加工区（review）按需触发。
        self.transition(item_id, "extracted")

        # v69g：手工补齐的内容也要立刻可搜（同 quick_note 的理由）。
        # 这一步尤其重要：用户手工粘贴的往往是"抓不到但很想找回来"的内容，
        # 搜不到等于白补。
        try:
            from app.services.index_service import get_index_service

            get_index_service().reindex_one(path)
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).warning(
                "手动补齐写入 A 层但索引失败：%s", path, exc_info=True
            )
        return True

    # -- A 层落盘 ---------------------------------------------------------
    def _update_inbox_body(
        self, item_id: int, title: str, text: str, audio_file: str = ""
    ) -> Path | None:
        """把已有 A 层 md 的正文替换为新内容；没有可用文件时返回 None。

        v62：正文里的音频内嵌行（`![[xxx.mp3]]`）会被保留 ——
        用户要求「原素材如有音频，是镶嵌在文本文件里的」，
        编辑正文时不能把这段弄丢。
        """
        row = self.db.query_one(
            "SELECT inbox_path FROM items WHERE id = ?", (item_id,)
        )
        if row is None or not row["inbox_path"]:
            return None
        path = Path(str(row["inbox_path"]))
        if not path.exists():
            return None
        note = vault_mod.read_note(path)
        if note is None:
            return None
        from app.services.ingest import inbox_doc

        fm = dict(note.frontmatter)
        # v62：只替换正文，别把采集阶段记下的 extractor（ytdlp / media_asr / …）
        # 冲成 manual —— 否则用户看不出这份原素材是转写来的还是贴进来的。
        # 这里原本是**无条件** `fm["status"] = "extracted"` —— 一个真缺陷。
        #
        # ## 现象（运维在 item 7 上实测到的分叉）
        #
        # 抢救脚本调 `_update_inbox_body(7, title, "")`（text 传了空串）：
        #   md frontmatter status = 'extracted'   ← 被这行硬写了
        #   md 正文章节            = 0 字符
        #   DB items.status        = 'extract_failed'
        # 于是 **md 说"已采集"，库说"采集失败"**。`reindex` 以 md 为准，
        # 下一轮重建会把这条从失败组"复活"成已采集 —— 而正文是空的，
        # 用户点开还是什么都没有。两个真相源打架，谁赢取决于谁后跑。
        #
        # ## 根因：这个函数把"改正文"和"标完成"耦合了
        #
        # 调用方要的是"把正文换成这段文字"，函数却顺手断言"这条已经采集完"。
        # 正文为空时那个断言是**假的** —— 没有任何内容被采集到。
        #
        # 现在只在**真的写进了正文**时才标 extracted；空正文保留原状态，
        # 让 DB 那边的失败态得以维持。两个真相源不再互相覆盖。
        fm["extractor"] = fm.get("extractor") or "manual"
        # 「有正文」不等于「`strip()` 非空」—— 采集链路上有三处会写占位:
        #   · items.py 上传后先写「（等待本地视频转写）」
        #   · bilibili.py 拿不到字幕时写「（本视频确实没有字幕，正文仅为简介）」
        #   · inbox_doc.PLACEHOLDER_PENDING（转写未完成的说明）
        # 这些 `strip()` 都非空，但一个字的用户内容都没有。只判 strip()
        # 的话它们会被标成 extracted —— 运维在 item 7 上看到的就是这一类
        # （md 说 extracted、正文 0 字符）。
        # 判据统一收在 `inbox_doc.is_placeholder_text`（与抢救脚本同一口径）。
        has_real_body = not inbox_doc.is_placeholder_text(text)
        if has_real_body:
            fm["status"] = "extracted"
        else:
            # 没实质正文 → **不许**声明采集完成，且顺手把"这是占位"标出来，
            # 让 reindex / 界面对账时能区分"真内容"和"还没到"。
            fm["placeholder_body"] = True

        # 批次 6 第 3 步：读到结构里改，再整体渲染回去。
        #
        # 旧实现自己 `partition("## 字幕/正文全文")` + `partition("## 来源")`
        # 再拼回来，有三处坑：
        #   ① 手工补齐正文时**保留 OCR 段**要单独写一段 find/slice 逻辑
        #      （批次 3 补的），漏一次就把 OCR 清空；
        #   ② 音频内嵌行要靠正则从正文里"捞"出来再放回最前面；
        #   ③ 用户自己加的 `## 我的笔记` 会被整段吃掉。
        # 现在这三件事都由结构层保证，调用方只需说"换正文"。
        doc = inbox_doc.AInboxDoc.parse(note.body)
        doc.title = title or doc.title
        doc.with_transcript(text)
        if audio_file:
            doc.ensure_audio(inbox_doc.audio_embed_for(audio_file))
            fm["audio_file"] = audio_file
        vault_mod.write_note_atomic(path, fm, doc.render())
        return path

    # -- 审核通过时的 A 层归档（v62） ------------------------------------
    def _vault_relative(self, file_path: str) -> str:
        """把媒体绝对路径转成相对笔记库的 posix 路径（拿不到时返回空串）。"""
        try:
            ap = Path(file_path).resolve()
            root = Path(get_config().vault.path).resolve()
            return ap.relative_to(root).as_posix()
        except (ValueError, OSError):
            return ""

    def ensure_inbox_archived(self, item_id: int, title: str | None = None) -> str:
        """审核通过时把原素材归档到 A 层（v62，用户 2026-11-20 要求）。

        采集阶段 A 层可能已经落过一份草稿（编辑要同步过去）；这里做的是「定稿」：
        · 文件还在 → 把正文更新成库里最新的原文，保留音频内嵌行；
        · 文件没了 / 没有路径 → 按 DB 重建一份（含音频内嵌），并写回 inbox_path。
        返回 A 层文件路径（失败返回空串）。B 层用相对路径指向它，用户靠
        `source_inbox` 就能从提炼稿找到原素材。

        v70：先 `promote_inbox()` 把缓存区的草稿搬进 `01_Inbox`，再定稿正文。
        顺序不能反 —— 直接改缓存文件再搬，中间任何一步失败都会留下
        「DB 指向缓存路径」的脏状态。
        """
        item = self.get_item(item_id)
        if item is None:
            return ""
        final_title = (title or str(item.get("title") or "")).strip() or "未命名"
        self.promote_inbox(item_id, final_title)
        # 搬完重新取一次（inbox_path 已指向 A 层）
        item = self.get_item(item_id) or item
        raw = str(item.get("raw_text") or "")
        audio_file = ""
        if str(item.get("audio_path") or ""):
            audio_file = self._vault_relative(str(item.get("audio_path")))
        path = self._update_inbox_body(
            item_id, final_title, raw, audio_file=audio_file
        )
        if path is not None:
            return path.as_posix()
        path = self._write_inbox(
            url=str(item.get("source_url") or ""),
            platform=str(item.get("platform") or ""),
            title=final_title,
            text=raw,
            extractor=str(item.get("extractor") or "manual"),
            asr=bool(item.get("asr")),
            audio_file=audio_file,
            staged=False,
        )
        self.update_item(item_id, inbox_path=path.as_posix())
        return path.as_posix()

    def staged_dir(self) -> Path:
        """未审阅素材的暂存目录（`<data>/cache/review`）。

        v70（用户 2026-11-22）：**采集阶段不写 A 层**。

        用户原话：「待审阅的内容你可以放在与软件相关的缓存文件夹里，
        逻辑上是审阅通过才入库，现在是解析之后即入库」。

        所以采集/转写阶段落的 md 都在这个缓存目录里：它是软件的临时区，
        不参与 vault 扫描、不进 FTS、不进图谱，用户在文件树里也看不到。
        只有点了「审阅通过」才 `promote_inbox()` 搬到 `01_Inbox`。
        """
        target = Path(get_config().cache_dir) / "review"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def find_orphan_cache(self) -> list[dict[str, object]]:
        """缓存区里没有对应 items 记录的孤儿 md（v71m）。

        ## 用户 2026-11-30 报的现象

        「库删干净了，怎么还有已存在，删除异常？」

        ## 根因

        采集阶段 md 落在 `<data>/cache/review/`，但**删除条目时从没搬走这一份**
        （只搬了 A 层 md 和音频）。于是记录删了、文件还在，而
        `vault_hit()` 判重只看磁盘 md 存不存在 —— 孤儿把新采集全挡成
        「已存在，跳过」。

        ## 判定

        缓存区每个 md 拿文件名去 items 里找：`inbox_path` 的文件名相同
        就算「有人认领」。找不到的即为孤儿。

        注意**只读**：这个方法不删任何东西，由调用方决定（前端弹确认、
        或者搬进回收站）。
        """
        staged = self.staged_dir()
        if not staged.is_dir():
            return []
        rows = self.db.query(
            "SELECT id, title, inbox_path FROM items WHERE inbox_path IS NOT NULL"
        )
        claimed = {Path(str(r["inbox_path"])).name for r in rows if r["inbox_path"]}
        orphans: list[dict[str, object]] = []
        for f in sorted(staged.glob("*.md")):
            if f.name in claimed:
                continue
            try:
                size = f.stat().st_size
                mtime = f.stat().st_mtime
            except OSError:
                continue
            orphans.append(
                {
                    "name": f.name,
                    "path": f.as_posix(),
                    "size": size,
                    "mtime": mtime,
                }
            )
        return orphans

    def is_staged(self, path: str | Path | None) -> bool:
        """这个路径是不是还在缓存区（未入 A 层）。"""
        raw = str(path or "").strip()
        if not raw:
            return False
        try:
            p = Path(raw).resolve()
            root = self.staged_dir().resolve()
        except (OSError, ValueError):
            return False
        try:
            p.relative_to(root)
        except ValueError:
            return False
        return True

    def _write_inbox(
        self,
        url: str,
        platform: str,
        title: str,
        text: str,
        extractor: str,
        asr: bool,
        screenshots: list[str] | None = None,
        audio_file: str = "",
        staged: bool = False,
    ) -> Path:
        """写原素材 md（§4.2 frontmatter）。

        v62：`audio_file` 给了就同时写进 frontmatter，并把音频以
        Obsidian 内嵌语法 `![[xxx.mp3]]` 镶嵌在正文最前面 ——
        原素材的音频跟着文本走，B 层索引过来就能直接播。

        v70：`staged=True` 时写到**缓存区**（`<data>/cache/review`）而不是
        A 层。采集链路全部走 staged，审阅通过才由 `promote_inbox()` 搬进
        `01_Inbox` —— 这才是「审阅通过才入库」。
        """
        cfg = get_config()
        target_dir = self.staged_dir() if staged else cfg.vault.dir("inbox")
        if not staged:
            cfg.vault.ensure()
        date_str = datetime.now().strftime("%Y-%m-%d")
        stem = vault_mod.sanitize_filename(f"{date_str}-{title or '未命名'}")
        path = vault_mod.unique_path(target_dir, stem, ".md")

        # 批次 6 第 3 步：正文由 `inbox_doc` 渲染，不再手工拼字符串。
        # 段落标记（`## 字幕/正文全文` / `## 画面文字（OCR）` / `## 来源`）
        # 现在只在 `inbox_doc.py` 里出现一次 —— 以前有 9 处各自切片。
        from app.services.ingest import inbox_doc

        frontmatter = inbox_doc.default_frontmatter(
            url=url,
            platform=platform,
            extractor=extractor,
            asr=asr,
            screenshots=screenshots,
            staged=staged,
            captured_at=vault_mod.now_iso(),
            audio_file=audio_file,
        )
        doc = inbox_doc.AInboxDoc(
            title=title or "未命名",
            audio_embed=inbox_doc.audio_embed_for(audio_file),
            transcript=text,
            source=url,
        )
        return vault_mod.write_note_atomic(path, frontmatter, doc.render())

    def promote_inbox(self, item_id: int, title: str | None = None) -> str:
        """把缓存区的原素材搬进 A 层（`01_Inbox`）—— 「审阅通过」的真正含义。

        v70：采集阶段 md 落在 `<data>/cache/review`，本方法负责：
          1. 文件搬到 `01_Inbox`（同一磁盘 → rename，跨盘退化复制）；
          2. 改 frontmatter：去掉 `staged` 标记，`status` 落 extracted；
          3. `items.inbox_path` 指向新路径；
          4. 清掉旧缓存路径可能残留的索引/向量行（缓存区不该有，但旧数据
             或早期版本的残留要一并收拾），再按新路径重建索引。

        没搬过（路径已经在 A 层 / 文件不存在）时返回当前路径，调用方
        可以无条件调用它。
        """
        item = self.get_item(item_id)
        if item is None:
            return ""
        raw_path = str(item.get("inbox_path") or "")
        final_title = (title or str(item.get("title") or "")).strip() or "未命名"
        if not raw_path:
            # 从来没有落过盘（历史条目）→ 按 DB 重建一份直接进 A 层
            audio_file = ""
            if str(item.get("audio_path") or ""):
                audio_file = self._vault_relative(str(item.get("audio_path")))
            path = self._write_inbox(
                url=str(item.get("source_url") or ""),
                platform=str(item.get("platform") or ""),
                title=final_title,
                text=str(item.get("raw_text") or ""),
                extractor=str(item.get("extractor") or "manual"),
                asr=bool(item.get("asr")),
                audio_file=audio_file,
            )
            self.update_item(item_id, inbox_path=path.as_posix())
            self._index_promoted(path)
            return path.as_posix()

        src = Path(raw_path)
        if not self.is_staged(src):
            # 已经在 A 层（或用户自己挪过位置）→ 什么都不用做
            return raw_path
        if not src.is_file():
            # 缓存被清过 → 按 DB 重建，走上面的兜底逻辑。
            #
            # v70u：**这里原来会无限递归**。
            # `update_item(inbox_path=None)` 是空操作 —— update_item 里
            # 全是 `if xxx is not None` 才拼 SET，传 None 等于什么都不改。
            # 于是递归后 src 还是同一个不存在的文件 → 再次进入本分支 →
            # RecursionError，整个晋升流程崩掉。
            #
            # 改成空串（空串能真的写进去），让上面的兜底分支能命中
            # "没有 inbox_path → 从 DB 重建" 那条路。
            self.update_item(item_id, inbox_path="")
            return self.promote_inbox(item_id, final_title)

        cfg = get_config()
        cfg.vault.ensure()
        # 保留原日期前缀（重命名不该把「采集日期」改成今天）
        m = re.match(r"^(\d{4}-\d{2}-\d{2})-", src.stem)
        date_prefix = m.group(1) if m else datetime.now().strftime("%Y-%m-%d")
        stem = vault_mod.sanitize_filename(f"{date_prefix}-{final_title}")
        dst = vault_mod.unique_path(cfg.vault.dir("inbox"), stem, ".md")

        # frontmatter 定稿：摘掉暂存标记
        note = vault_mod.read_note(src)
        if note is not None:
            fm = dict(note.frontmatter)
            body_text = note.body
            fm.pop("staged", None)
            fm["type"] = "inbox"
            fm["status"] = "extracted"
            # v70：音频也一起从缓存区搬进 A 层 —— 音频是原素材的一部分，
            # 不能出现「md 进了 A 层、mp3 还在缓存区被「清理缓存」删掉」。
            old_audio = str(item.get("audio_path") or "")
            if old_audio:
                new_audio = old_audio
                try:
                    from app.services.media_service import get_media_service

                    new_audio = get_media_service().promote_audio(old_audio, final_title)
                except Exception:  # noqa: BLE001 - 搬音频失败不该阻断入库
                    logger.warning("晋升 A 层时搬音频失败：%s", old_audio, exc_info=True)
                if new_audio and new_audio != old_audio:
                    # 正文里的 `![[旧名.mp3]]` 跟着换，否则内嵌播放会断链
                    body_text = body_text.replace(
                        f"![[{Path(old_audio).name}]]", f"![[{Path(new_audio).name}]]"
                    )
                    rel = self._vault_relative(new_audio)
                    if rel:
                        fm["audio_file"] = rel
                    self.update_item(item_id, audio_path=new_audio)
            try:
                vault_mod.write_note(src, fm, body_text)
            except OSError:
                logger.warning("晋升前重写 frontmatter 失败：%s", src, exc_info=True)

        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.replace(dst)
        except OSError:
            # 跨盘 replace 会失败 → 退回复制
            import shutil

            try:
                shutil.copy2(src, dst)
                src.unlink(missing_ok=True)
            except OSError:
                logger.warning("晋升 A 层失败（保留在缓存区）：%s → %s", src, dst, exc_info=True)
                return raw_path

        self.update_item(item_id, inbox_path=dst.as_posix())
        self._index_promoted(dst, old=src)
        return dst.as_posix()

    def _index_promoted(self, path: Path, old: Path | None = None) -> None:
        """刚进 A 层的文件：清掉旧路径的行 + 重建索引（失败不阻断）。"""
        try:
            if old is not None:
                old_rel = old.as_posix()
                self.db.write(
                    lambda conn: (
                        conn.execute("DELETE FROM notes_fts WHERE note_path = ?", (old_rel,)),
                        conn.execute("DELETE FROM notes WHERE note_path = ?", (old_rel,)),
                        conn.execute("DELETE FROM embeddings WHERE note_path = ?", (old_rel,)),
                    )
                )
            from app.services.index_service import get_index_service

            get_index_service().reindex_one(path)
        except Exception:  # noqa: BLE001 - 索引失败不该让入库回滚
            logger.warning("晋升 A 层后重建索引失败：%s", path, exc_info=True)
        # 向量跟着路径走：旧路径的向量上面已删，这里补一份指向 A 层新路径的。
        # 失败不影响入库（embed 队列自己会重试）。
        try:
            from app.workers.queue import get_queue

            item_id = 0
            row = self.db.query_one(
                "SELECT id FROM items WHERE inbox_path = ? LIMIT 1", (path.as_posix(),)
            )
            if row is not None:
                item_id = int(row["id"])
            if item_id:
                get_queue().enqueue(item_id, "embed", priority=8)
        except Exception:  # noqa: BLE001
            logger.warning("晋升 A 层后排向量任务失败：%s", path, exc_info=True)

    def rename_inbox(self, item_id: int, new_title: str) -> str | None:
        """标题改动后，把 A 层 md 文件一起改名，返回新路径（无需改则返回原名）。

        以前只更新 DB 的 title 和 frontmatter，文件名永远停在「日期-旧标题」，
        用户在 Obsidian / 资源管理器里看到的还是旧名字 —— 这就是"文件名改不了"。
        保留原文件的日期前缀（重命名不该把创建日期改成今天）。
        """
        item = self.get_item(item_id)
        if item is None:
            return None
        old_raw = str(item.get("inbox_path") or "")
        if not old_raw:
            return None
        old = Path(old_raw)
        if not old.exists():
            return None

        cfg = get_config()
        m = re.match(r"^(\d{4}-\d{2}-\d{2})-", old.stem)
        date_prefix = m.group(1) if m else datetime.now().strftime("%Y-%m-%d")
        stem = vault_mod.sanitize_filename(f"{date_prefix}-{new_title or '未命名'}")
        # v70：文件还在缓存区（未审阅通过）时就地改名 —— 不能把它挪进
        # 01_Inbox，那等于「改个标题就入库」，与「审阅通过才入库」冲突。
        target_dir = self.staged_dir() if self.is_staged(old) else cfg.vault.dir("inbox")
        new_path = vault_mod.unique_path(target_dir, stem, ".md")
        if new_path.resolve() == old.resolve():
            return old_raw

        # v65（用户 2026-11-20）：音频按标题命名后，改标题要把音频与 md 内的
        # 引用一起改，否则 A 层里 `![[旧标题.mp3]]` 会指向一个不存在的文件。
        from app.services.media_service import get_media_service

        note = vault_mod.read_note(old)
        fm = dict(note.frontmatter) if note is not None else {}
        body = note.body if note is not None else ""
        audio_changed = False
        old_audio_rel = str(fm.get("audio_file") or "")
        if old_audio_rel:
            cfg0 = get_config()
            abs_audio = Path(old_audio_rel)
            if not abs_audio.is_absolute():
                for root in (Path(cfg0.vault.path), Path(cfg0.data_dir)):
                    if (root / old_audio_rel).exists():
                        abs_audio = root / old_audio_rel
                        break
            if abs_audio.is_file():
                new_abs = get_media_service().rename_audio(
                    str(abs_audio), new_title, replace=True
                )
                if new_abs != str(abs_audio):
                    audio_changed = True
                    new_rel = self._vault_relative(new_abs) or new_abs
                    fm["audio_file"] = new_rel
                    body = body.replace(
                        f"![[{Path(old_audio_rel).name}]]",
                        f"![[{Path(new_abs).name}]]",
                    )

        try:
            old.rename(new_path)
        except OSError:
            return None
        if note is not None and (audio_changed or fm != dict(note.frontmatter)):
            try:
                vault_mod.write_note(new_path, fm, body)
            except OSError:
                logger.warning("改标题后重写 A 层 md 失败：%s", new_path)
        updates: dict[str, Any] = {"inbox_path": new_path.as_posix()}
        if audio_changed:
            # 音频跟着标题改了名，DB 里的绝对路径也要指到新文件，
            # 否则播放 / 导出会拿着一个已经不存在的路径去读。
            updates["audio_path"] = str(Path(new_abs))
        self.update_item(item_id, **updates)
        return new_path.as_posix()

    def mark_parse_failed(self, item_id: int, detail: str = "") -> bool:
        """加工失败：只打标记（error_reason='parse_failed'），**不改状态、不改文件名**。

        用户要求：失败条目留在原队列不动，界面上用红色加粗 + ✗ 标识即可，
        文件名保持原样（改文件名会让 Obsidian 里的链接全部失效）。
        """
        try:
            self.update_item(
                item_id,
                error_reason="parse_failed",
                error_detail=(detail or "")[:500],
            )
            return True
        except Exception:  # noqa: BLE001
            return False

    def write_inbox(
        self,
        url: str,
        platform: str,
        title: str,
        text: str,
        extractor: str,
        asr: bool,
        screenshots: list[str] | None = None,
        audio_file: str = "",
        staged: bool = False,
    ) -> Path:
        """公开版本：供适配器调用。

        v70：采集 worker **显式传 `staged=True`** 写到缓存区
        （`<data>/cache/review`），审阅通过才由 `promote_inbox()` 搬进 A 层。
        默认仍是 False —— 速记、按 DB 重建这些"用户已经在库里看到的东西"
        必须直接落 A 层，否则重建出来的条目又变成"未审阅"。
        """
        return self._write_inbox(
            url, platform, title, text, extractor, asr, screenshots, audio_file,
            staged=staged,
        )

    # -- 配图 -------------------------------------------------------------
    def insert_screenshot(
        self,
        item_id: int,
        position: int,
        image_ref: str,
        caption: str = "",
    ) -> dict[str, Any]:
        """在正文指定位置插入一张配图。

        position = 段落序号（0 表示第一段之前；-1 / 超界则追加到末尾）。
        插完把图片登记到 A 层 md 的 frontmatter.screenshots 里。
        """
        image_ref = (image_ref or "").strip()
        if not image_ref:
            raise ValueError("图片地址不能为空")

        item = self.get_item(item_id)
        if item is None:
            raise KeyError("条目不存在")
        inbox_path = str(item.get("inbox_path") or "")
        if not inbox_path:
            raise ValueError("该条目没有 A 层原文文件，无法插入配图")

        path = Path(inbox_path)
        note = vault_mod.read_note(path)
        if note is None:
            raise ValueError("A 层原文读取失败")

        # 批次 6 第 3 步：在结构里插，不再切字符串。
        #
        # **这里修掉了一个真 bug**：旧实现是
        #   `head, _, tail = body.partition("## 字幕/正文全文")`
        #   `content, _, source_part = tail.partition("## 来源")`
        # 于是 `content` 里**带着整个 `## 画面文字（OCR）` 段**（它在正文和
        # 来源之间）。后果有两个，都静默：
        #   ① 配图会被插进 OCR 段里（用户看到图片跑到"画面文字"标题下面）；
        #   ② 重排时把 `\n\n` 重新拼，OCR 段的标题行被当普通段落，
        #      和上一段挤在一起 → 那段标题失效，OCR 内容混进正文。
        from app.services.ingest import inbox_doc

        doc = inbox_doc.AInboxDoc.parse(note.body)
        paragraphs = doc.transcript.split("\n\n")
        # 去掉首尾空段，落点更符合直觉
        while paragraphs and not paragraphs[0].strip():
            paragraphs.pop(0)
        while paragraphs and not paragraphs[-1].strip():
            paragraphs.pop()

        caption_text = (caption or "").strip()
        img_md = f"![{caption_text}]({image_ref})" if caption_text else f"![]({image_ref})"

        idx = int(position)
        if idx < 0 or idx > len(paragraphs):
            idx = len(paragraphs)
        paragraphs.insert(idx, img_md)

        doc.transcript = "\n\n".join(paragraphs)

        fm = dict(note.frontmatter)
        shots = fm.get("screenshots") or []
        if not isinstance(shots, list):
            shots = []
        # frontmatter 的 YAML 只支持标量列表（嵌套对象会被写成字符串），
        # 所以配图登记成 "说明｜图片地址" 这样的字符串
        shots.append(f"{caption_text}｜{image_ref}" if caption_text else image_ref)
        fm["screenshots"] = shots
        vault_mod.write_note_atomic(path, fm, doc.render())

        return {
            "ok": True,
            "item_id": item_id,
            "position": idx,
            "paragraphs": len(paragraphs),
            "screenshots": shots,
            "path": path.as_posix(),
        }

    def remove_screenshot(self, item_id: int, index: int) -> dict[str, Any]:
        """按 frontmatter.screenshots 的序号移除一张配图（含正文里的图片行）。"""
        item = self.get_item(item_id)
        if item is None:
            raise KeyError("条目不存在")
        inbox_path = str(item.get("inbox_path") or "")
        path = Path(inbox_path)
        note = vault_mod.read_note(path)
        if note is None:
            raise ValueError("A 层原文读取失败")

        fm = dict(note.frontmatter)
        shots = list(fm.get("screenshots") or [])
        if index < 0 or index >= len(shots):
            raise ValueError("配图序号越界")
        removed = shots.pop(index)

        # 批次 6 第 3 步：只在**主正文段**里删图片行，不碰 OCR 段。
        # 旧实现在整个 `## 字幕/正文全文` 到 `## 来源` 之间扫，会把
        # OCR 段里长得像图片的行一并删掉（OCR 识别出的 `![...]()` 罕见但不是不可能）。
        from app.services.ingest import inbox_doc

        doc = inbox_doc.AInboxDoc.parse(note.body)
        ref = removed.split("｜")[-1] if isinstance(removed, str) else str(removed)
        kept = [
            p
            for p in doc.transcript.split("\n\n")
            if not (p.strip().startswith("![") and ref and ref in p)
        ]
        doc.transcript = "\n\n".join(kept)

        fm["screenshots"] = shots
        vault_mod.write_note_atomic(path, fm, doc.render())
        return {"ok": True, "removed": removed, "screenshots": shots}

    # -- 从 A 层重建条目（md 是真相源）----------------------------------
    def rebuild_items_from_inbox(self) -> dict[str, Any]:
        """扫描 A 层 md，为丢失的条目补建记录。

        md 是唯一真相源：DB 被清空后，靠这里的扫描把"原文 → 条目"这条链
        重新接上（不重抓、不重转写）。
        """
        cfg = get_config()
        inbox = cfg.vault.dir("inbox")
        if not inbox.exists():
            return {"created": 0, "skipped": 0}

        existing = {
            str(r["source_url"]): int(r["id"])
            for r in self.db.query(
                "SELECT id, source_url FROM items WHERE source_url IS NOT NULL AND source_url != ''"
            )
        }

        created = 0
        skipped = 0
        for path in sorted(inbox.glob("*.md")):
            note = vault_mod.read_note(path)
            if note is None:
                continue
            fm = note.frontmatter
            url = str(fm.get("source_url") or "")
            platform = str(fm.get("platform") or "web")
            title = str(fm.get("title") or "").strip()
            if not title:
                # 文件名形如 2026-11-02-标题 → 去掉日期前缀
                title = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", path.stem).strip() or path.stem
            body = note.body
            if "## 字幕/正文全文" in body:
                body = body.split("## 字幕/正文全文", 1)[1]
                body = body.split("## 来源")[0].strip()
                # v70ai（批次 3）：md 正文带 `[mm:ss]` 时间轴，但 raw_text 是
                # 检索/AI/向量共用的纯文本字段 —— 带时间码进去会让 `[00:00]`
                # 变成 `00` 这种 token，也会喂给模型一堆无意义的数字。
                body = strip_timestamps(body)
            if url and url in existing:
                skipped += 1
                continue

            def _run(conn, url=url, platform=platform, title=title, body=body,
                     extractor=str(fm.get("extractor") or "manual"),
                     asr=int(bool(fm.get("asr"))),
                     inbox_path=path.as_posix()) -> None:
                conn.execute(
                    "INSERT OR IGNORE INTO items(source_url, platform, raw_text, title, "
                    "status, extractor, asr, inbox_path) VALUES(?,?,?,?,?,?,?,?)",
                    (url or None, platform, body, title, "extracted", extractor, asr, inbox_path),
                )

            self.db.write(_run)
            created += 1
        return {"created": created, "skipped": skipped}

    # -- 速记 -------------------------------------------------------------
    def quick_note(self, text: str, title: str | None = None) -> dict[str, Any]:
        """页面速记入口：纯文本直接入 A 层（extracted），并排队 AI。"""
        text = (text or "").strip()
        if not text:
            raise ValueError("速记内容不能为空")
        title = (title or text[:40]).strip()
        path = self._write_inbox(
            url="",
            platform="quick_note",
            title=title,
            text=text,
            extractor="manual",
            asr=False,
        )

        def _run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO items(source_url, platform, raw_text, title, status, "
                "extractor, asr, inbox_path, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    # source_url 是 items 的唯一键，而 now_iso() 精确到秒：
                    # 同一秒里记两条速记会撞 UNIQUE，接口直接 500。
                    # 加一段随机后缀，既保持「速记没有真实来源」的语义，
                    # 又不会把第二条挡在门外。
                    f"quicknote:{vault_mod.now_iso()}:{uuid.uuid4().hex[:8]}",
                    "quick_note",
                    text,
                    title,
                    "extracted",
                    "manual",
                    0,
                    path.as_posix(),
                    vault_mod.now_iso(),
                ),
            )
            # sqlite3.Cursor.lastrowid 类型是 int | None；INSERT 后必有值
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

        item_id = self.db.write(_run)

        # v69g 修：**写完 A 层必须建索引**，否则这条笔记搜不到。
        #
        # 根因：此前这里直接 return，既不写 notes 表也不写 notes_fts。
        # 于是「刚速记的内容立刻去搜」永远 0 条 —— 用户会以为搜索坏了。
        # 采集 worker 里是有 reindex 的，但速记/手工补齐这些**同步入口**没有，
        # 所以问题只在"不走 worker 的写入路径"上暴露。
        #
        # 用 reindex_one 而不是全量 scan_vault：单文件 O(1)，
        # 全量扫描在几千篇的库上要几秒，用户按一次速记不该等。
        try:
            from app.services.index_service import get_index_service

            get_index_service().reindex_one(path)
        except Exception:  # noqa: BLE001 - 索引失败不该让写入回滚
            # 静默会让人查不出问题，所以留日志
            import logging

            logging.getLogger(__name__).warning(
                "速记写入 A 层但索引失败：%s", path, exc_info=True
            )

        # 同上：采集/速记只落原文，不自动跑 AI。
        return {"id": item_id, "path": path.as_posix(), "title": title}

    # -- 查询 -------------------------------------------------------------
    def list_items(
        self,
        status: str | None = None,
        platform: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("status = ?")
            params.append(status)
        if platform:
            where.append("platform = ?")
            params.append(platform)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        params.extend([limit, offset])
        rows = self.db.query(
            f"SELECT * FROM items {clause} ORDER BY id DESC LIMIT ? OFFSET ?", params
        )
        return [self._item_dict(r) for r in rows]

    def list_review_queue(self, limit: int = 500) -> list[dict[str, Any]]:
        """审阅区队列：**由后端按状态查**（v70s）。

        ## 为什么要单独一个方法（用户 2026-11-24）

        原话：「旧病复发了，这一模块关乎后面的整个流程的进行，不要老是出问题。
        而且【ai总结】的文件好像就一直能正常进入【核准】，没出过错。
        这两个过程相似，怎么差别这么大。」

        差别确实很大，而且这就是审阅区反复出错的原因：

          · **核准区**：`review_service.list_pending()` 直接
            `SELECT ... WHERE status = 'pending_review'` —— 后端一次查准，
            前端拿到什么显示什么。所以它从没出过错。

          · **审阅区**：前端 `workbenchApi.status(500)` 拉**全量** items，
            再在客户端 `filter(isReviewable)`。这条链路有 4 个环节都可能
            让它变空：① 接口没拿到 ② 列表被 limit 截断 ③ 前端白名单
            漏了某个状态 ④ 客户端过滤逻辑写错。任何一环出问题，
            表现都是「任务栏有数字、审阅区是空的」，而且**全部静默**。

        现在改成和核准区同一个套路：后端按状态查，前端只管显示。
        白名单在这里定义一次（`_REVIEW_QUEUE_STATUSES`），
        前端 `REVIEWABLE` 只作为"能不能通过审阅"的补充判断，不再决定可见性。

        排序用 `id DESC`（最新在前）——用户刚导入的应该出现在列表首位。
        """
        statuses = list(_REVIEW_QUEUE_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        rows = self.db.query(
            "SELECT * FROM items "
            f"WHERE status IN ({placeholders}) "
            "ORDER BY id DESC LIMIT ?",
            [*statuses, limit],
        )
        return [self._item_dict(r) for r in rows]

    def get_item(self, item_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM items WHERE id = ?", (item_id,))
        return self._item_dict(row) if row else None

    def get_item_by_inbox(self, inbox_path: str) -> dict[str, Any] | None:
        """按 A 层路径回查条目（阅读页「查看原文」用）。

        支持两种写法：
        - 完整路径（`2000xx采集/2026-11-16-某标题.md`）→ 精确匹配 inbox_path；
        - 裸文件名（frontmatter 里 `[[名字]]` 去掉括号）→ 按文件名精确匹配，
          `LIKE %/名字` 收尾，杜绝子串误命中（`-测试` 命中 `-测试 2` 那种）。

        以前的替代做法是前端拉 500 条 list 自己过滤——分页一深就找不到，
          还把整个列表在网络上跑一遍。
        """
        q = str(inbox_path or "").strip().replace("\\", "/")
        if not q:
            return None
        row = self.db.query_one(
            "SELECT * FROM items WHERE inbox_path = ?", (q,)
        )
        if row:
            return self._item_dict(row)
        # 裸文件名：匹配任意目录下的同名文件（收尾锚定，避免子串误命中）
        stem = q[:-3] if q.lower().endswith(".md") else q
        row = self.db.query_one(
            "SELECT * FROM items WHERE inbox_path LIKE ? "
            "ORDER BY id DESC LIMIT 1",
            (f"%/{stem}.md",),
        )
        return self._item_dict(row) if row else None

    # -- 加工队列 ---------------------------------------------------------
    def ready_to_parse_ids(self, limit: int = 3) -> list[int]:
        """「待加工」队列里最早的 N 条（FIFO，先加入先处理）。

        这个状态以前没有任何消费者：用户把素材加入「待加工」后什么都不发生，
        它只是个标记。队列推动端点（`POST /api/workbench/queue/run`）从这里取候选。
        """
        rows = self.db.query(
            "SELECT id FROM items WHERE status = 'ready_to_parse' ORDER BY id ASC LIMIT ?",
            (max(1, int(limit)),),
        )
        return [int(r["id"]) for r in rows]

    def count_by_status(self, status: str) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS c FROM items WHERE status = ?", (status,)
        )
        return int(row["c"]) if row else 0

    def find_by_inbox_path(self, inbox_path: str) -> dict[str, Any] | None:
        """按 A 层 md 的绝对路径反查条目。

        阅读页要知道「这篇 B 层笔记的原文在 A 层哪一条」，以前是前端
        `GET /api/items?limit=500` 拉回来在客户端逐条 includes 匹配 ——
        超过 500 条就查不到，而且是把整表搬进浏览器。这里给一个精确查询。
        """
        target = (inbox_path or "").strip().replace("\\", "/")
        if not target:
            return None
        row = self.db.query_one(
            "SELECT * FROM items WHERE REPLACE(inbox_path, '\\', '/') = ? "
            "ORDER BY id DESC LIMIT 1",
            (target,),
        )
        return self._item_dict(row) if row else None

    def set_content_warning(self, item_id: int, warning: str) -> None:
        """写入「内容可能不完整」的提示（v71e，用户 2026-11-28）。

        存**给人看的完整文案**而不是布尔值 —— 界面直接显示，不用再拼一遍。
        空串表示正常（同时把旧提示清掉：重新采集后内容补齐了，标记必须消失，
        否则用户会对着一条已经修好的素材看到"内容不完整"）。
        """
        self.db.write(
            lambda conn: conn.execute(
                "UPDATE items SET content_warning = ? WHERE id = ?",
                (str(warning or "") or None, item_id),
            )
        )

    def _item_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
        data["platform_label"] = PLATFORM_LABELS.get(
            row["platform"] or "", row["platform"] or ""
        )
        raw = row["raw_text"] or ""
        data["raw_preview"] = raw[:200]
        data["raw_length"] = len(raw)
        # v70：这条素材的原文还在**缓存区**（未审阅通过、未入 A 层）。
        # 界面据此显示「待审阅 · 未入 A 层」，用户能看出它还没正式入库。
        inbox = str(row["inbox_path"] or "")
        data["staged"] = self.is_staged(inbox) if inbox else True
        return data
    def stats(self) -> dict[str, Any]:
        """队列统计（供回顾卡片 / 队列页）。"""
        rows = self.db.query("SELECT status, COUNT(*) c FROM items GROUP BY status")
        by_status = {r["status"]: r["c"] for r in rows}
        total = sum(by_status.values())
        pending_review = by_status.get("pending_review", 0)

        # 待补手稿（B 层已入库但 personal_summary 空）
        need_manuscript = self.db.scalar(
            "SELECT COUNT(*) FROM notes WHERE level='processed' AND personal_summary_empty=1"
        ) or 0

        # v58 / T2.5：用字符串范围比较替代 date(created_at)，
        # 让 idx_items_created 生效（date() 包装会让索引失效）。
        today = datetime.now().strftime("%Y-%m-%d")
        tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        today_count = self.db.scalar(
            "SELECT COUNT(*) FROM items WHERE created_at >= ? AND created_at < ?",
            (today, tomorrow),
        ) or 0
        yesterday_count = self.db.scalar(
            "SELECT COUNT(*) FROM items WHERE created_at >= ? AND created_at < ?",
            (yesterday, today),
        ) or 0

        week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        week_count = self.db.scalar(
            "SELECT COUNT(*) FROM items WHERE created_at >= ?", (week_ago,)
        ) or 0

        # 未归类：知识库里没被归到任何分区（归类）下的笔记。
        # 任务栏右侧的「未归类 · 库中 N 条」入口显示这个数。
        #
        # v70（用户 2026-11-22）：**只算 B/C 层**。A 层是原始素材，
        # 它靠 B 层的 `source_inbox` 双链表达归属，不需要分区；
        # 把 A 层算进来等于每采一条就多一条"待整理"，永远清不完。
        # 与 notes_service.list_uncategorized 保持同一口径。
        uncategorized = self.db.scalar(
            "SELECT COUNT(*) FROM notes n WHERE n.archived = 0 "
            "AND n.level IN ('processed','note') AND NOT EXISTS ("
            "SELECT 1 FROM note_partitions np WHERE np.note_id = n.id)"
        ) or 0

        return {
            "total": total,
            "by_status": by_status,
            "pending_review": pending_review,
            "need_manuscript": need_manuscript,
            "uncategorized": uncategorized,
            "today": today_count,
            "yesterday": yesterday_count,
            "week": week_count,
        }


_ingest: IngestService | None = None


def get_ingest_service() -> IngestService:
    global _ingest
    if _ingest is None:
        _ingest = IngestService()
    return _ingest
