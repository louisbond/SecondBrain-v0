"""B 层核准服务：最简驾驶舱 → confirmed → B 层 md 落盘。

对齐 v0.5.0 §6.3 / §4.3：
- 核准页数据：AI 摘要 + 手稿编辑器 + A 层回查链接 + 标签/分区勾选 + 相关笔记勾选；
- **AI 摘要在上、个人手稿在下垂直排布**（不并排）；
- 逐条确认，无批量全收；
- 手稿为空也可确认入库（软门槛不拦截），但进入"待补手稿"清单；
- 确认后 personal_summary 非空 → digested=true。

字段语义（§4.3 修订）：
- `tags` 仅在核准确认后写入 = AI 建议勾选 ∪ 用户手动新增；
- 用户拒绝全部建议 → `tags` 为空数组，不继承任何 AI 值；
- `ai_suggested_tags` / `ai_suggested_partitions` 永远保留 AI 原始建议供追溯；
- `confirmed_related` 是唯一参与反链/图谱的链接字段。
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from app.core import vault as vault_mod
from app.core.config import get_config
from app.core.db import get_db
from app.core.tokenizer import normalize_tag
from app.services.ingest_service import get_ingest_service

logger = logging.getLogger(__name__)

# 允许"人工直接核准"的状态。
#
# v70（用户 2026-11-22 明确）：
#     「采集完的 a 层素材没进审阅区，直接到核准区了，逻辑上应该先进审阅区，
#       审核通过再到 ai 总结候选框，设置好标准，经过 ai 总结后再到核准区」。
#
# 所以核准区（B 层入库）只接受**跑完 AI 总结**的条目：
#   · `pending_review` —— 正常路径（AI 总结完成，等人工核准）
#   · `ai_failed`     —— AI 挂了但用户已经在核准页手写摘要的场景
#
# 被移除的三个（历史上允许"手写摘要直接入库"，等于绕过整条流程）：
#   · `extracted`     —— 采集完、等审阅，属采集区
#   · `raw_ready`     —— 审阅通过、等 AI 总结，属加工区的 AI 总结候选
#   · `ready_to_parse`—— 同上，只是被手动点进了待加工队列
# 它们现在都进不来，用户必须走「审阅通过 → AI 总结 → 核准」这条正路。
MANUAL_CONFIRMABLE = {
    "pending_review",
    "ai_failed",
}


class ReviewService:
    """核准闭环服务。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self.db = get_db()
        self.ingest = get_ingest_service()

    # -- 读取核准页数据 ---------------------------------------------------
    def get_review_item(self, item_id: int) -> dict[str, Any]:
        """构造核准页的完整数据。"""
        item = self.ingest.get_item(item_id)
        if item is None:
            raise KeyError("条目不存在")

        db = self.db
        suggestions = db.query(
            "SELECT suggestion_type, suggestion_value, suggestion_reason FROM "
            "ai_suggestions WHERE note_path = ? ORDER BY id",
            (f"item:{item_id}",),
        )

        suggested_tags: list[str] = []
        pending_tags: list[dict[str, str]] = []
        suggested_partitions: list[str] = []
        pending_partitions: list[dict[str, str]] = []
        keywords: list[str] = []

        for row in suggestions:
            stype = row["suggestion_type"]
            value = str(row["suggestion_value"] or "")
            if not value:
                continue
            if stype == "tag":
                suggested_tags.append(value)
            elif stype == "new_tag":
                pending_tags.append(
                    {
                        "name": value,
                        "reason": str(row["suggestion_reason"] or ""),
                    }
                )
            elif stype == "partition":
                suggested_partitions.append(value)
            elif stype == "partition_new":
                pending_partitions.append(
                    {
                        "name": value,
                        "reason": str(row["suggestion_reason"] or ""),
                    }
                )
            elif stype == "related_keyword":
                keywords.append(value)

        # v63（用户 2026-11-20）：「归档建议」改为**按钮手动触发** ——
        # 打开核准页不再自动跑本地模型（避免用户只是看一眼就占住 ollama），
        # 由「✦ 生成建议」按钮调 POST /api/review/{id}/suggest 显式入队。
        # 这里只把已有的建议读出来给前端。

        # embedding 召回的相关笔记（P9 启用后才有内容）
        related = self._embedding_related(item_id)

        return {
            "item": {
                "id": item_id,
                "title": item.get("title") or "",
                "source_url": item.get("source_url") or "",
                "platform": item.get("platform") or "",
                "platform_label": item.get("platform_label") or "",
                "status": item.get("status") or "",
                "status_label": item.get("status_label") or "",
                "inbox_path": item.get("inbox_path") or "",
                "asr": bool(item.get("asr")),
                "extractor": item.get("extractor") or "",
                "raw_length": item.get("raw_length") or 0,
                # 摘要样式（bullets/structured）——前端据此显示「摘要样式」徽标，
                # 不返回的话徽标会永远回落成「要点式」，在结构化摘要时说谎。
                "ai_summary_type": str(item.get("ai_summary_type") or ""),
                # **原文正文**：用户在加工区要能直接看到抓到了什么，
                # 才能判断这条素材是不是真的有效（抖音只抓到一句文案、
                # ASR 没转出字幕这类问题，肉眼一看就知道）。
                # 以前只给 raw_length，用户只能看到字数，点开正文却看不到内容。
                "raw_text": str(item.get("raw_text") or ""),
                "created_at": item.get("created_at") or "",
            },
            "ai_summary": self._ai_summary(item),
            "ai_model": self._ai_model(),
            "suggested_tags": suggested_tags,
            "pending_tags": pending_tags,
            "suggested_partitions": suggested_partitions,
            "pending_partitions": pending_partitions,
            "keywords": keywords,
            "embedding_related": related,
            "vocab": self._vocab(),
        }

    def _ai_summary(self, item: dict[str, Any]) -> str:
        """AI 摘要正文（items.ai_summary，由 AI worker 写入）。"""
        return str(item.get("ai_summary") or "")

    def _ai_model(self) -> str:
        row = self.db.query_one(
            "SELECT ai_model FROM items WHERE ai_model IS NOT NULL "
            "ORDER BY id DESC LIMIT 1"
        )
        return str(row["ai_model"]) if row else ""

    def _vocab(self) -> dict[str, Any]:
        # v44：分区同时给 name + path。只有裸名时前端想选「知识管理/方法论」
        # 拼不出完整路径（裸名会被挂到根分区），提示词里也没法引用层级。
        # 兼容说明：partitions 现在是 dict 列表；确认页若只要名字，
        # 自己取 entry["name"] 即可，不必再拼路径。
        partitions = [
            {"name": str(r["name"]), "path": str(r["path"])}
            for r in self.db.query(
                "SELECT name, path FROM partitions ORDER BY path"
            )
        ]
        tags = [str(r["name"]) for r in self.db.query("SELECT name FROM tags ORDER BY name")]
        return {"partitions": partitions, "tags": tags}

    def _embedding_related(self, item_id: int) -> list[dict[str, Any]]:
        try:
            from app.services.embedding_service import get_embedding_service

            svc = get_embedding_service()
            if not svc.available():
                return []
            return svc.related_for_item(item_id, top_k=5)
        except Exception:
            return []

    # -- 确认入库 ---------------------------------------------------------
    def confirm(
        self,
        item_id: int,
        title: str | None = None,
        personal_summary: str = "",
        tags: list[str] | None = None,
        partitions: list[str] | None = None,
        confirmed_related: list[str] | None = None,
        ai_summary: str | None = None,
        summary_type: str = "bullets",
    ) -> dict[str, Any]:
        """逐条确认 → B 层 md 落盘 → 索引更新。

        允许的状态（v70：只认 AI 总结过的）：
        - pending_review：AI 已完成，走正常核准；
        - ai_failed：AI 挂了，用户手写摘要直接入库（不必反复重试）。

        `extracted` / `raw_ready` / `ready_to_parse` 已经**不能**从这里入库了
        —— 用户要求「审核通过 → AI 总结 → 核准」这条顺序不可跳过。
        """
        item = self.ingest.get_item(item_id)
        if item is None:
            raise KeyError("条目不存在")

        current_status = str(item.get("status") or "")
        if current_status not in MANUAL_CONFIRMABLE:
            raise ValueError(
                f"当前状态 {current_status} 不能核准（可核准状态："
                f"{', '.join(sorted(MANUAL_CONFIRMABLE))}）"
            )

        final_title = (title or item.get("title") or "").strip()
        if not final_title:
            final_title = "未命名"

        # v62（用户 2026-11-20）：审核通过 = 原素材在 A 层归档定稿。
        # 采集阶段的 A 层草稿会把正文更新成最终版、保留镶嵌的音频；
        # 万一文件被删了也能按 DB 重建，保证 B 层的相对路径索引不会断。
        try:
            self.ingest.ensure_inbox_archived(item_id, final_title)
        except Exception as exc:  # noqa: BLE001 - 归档失败不该阻塞入库
            # v58 / T1.11：行为不变（B 层照样落盘），但不能静默 ——
            # A 层没归档会导致 source_inbox 断链，日后排查毫无头绪。
            logger.error("A 层归档失败（item=%s），source_inbox 可能断链：%s", item_id, exc)

        # v62：标题被改过就先同步 A 层文件名，再重取条目。
        # 顺序很关键 —— B 层的 source_inbox 必须指向改名后的真实文件，
        # 否则用户点「回查原文」会断链（这是用户要的核心索引）。
        if final_title != str(item.get("title") or ""):
            try:
                self.ingest.rename_inbox(item_id, final_title)
            except Exception:  # noqa: BLE001 - 改名失败用旧路径也能索引
                pass
            refreshed = self.ingest.get_item(item_id)
            if refreshed:
                item = refreshed

        manuscript = (personal_summary or "").strip()
        summary = (ai_summary or self._ai_summary(item) or "").strip()
        summary = summary or self._fallback_summary(item)

        # 标签：用户确认的 = AI 建议勾选 ∪ 手动新增；拒绝全部则为空数组
        final_tags = [normalize_tag(t) for t in (tags or [])]
        final_tags = [t for t in final_tags if t]
        final_partitions = [normalize_tag(p) for p in (partitions or [])]
        final_partitions = [p for p in final_partitions if p]

        related = [r for r in (confirmed_related or []) if r]

        # 词表 upsert（用户确认的新标签入受控词表，source=ai 或 manual）
        self._upsert_vocab(final_tags, final_partitions)

        # B 层 md 落盘
        ai_suggested_tags, ai_suggested_partitions, llm_keywords = self._ai_originals(
            item_id
        )
        path = self._write_processed(
            title=final_title,
            source_url=str(item.get("source_url") or ""),
            platform=str(item.get("platform") or ""),
            inbox_path=str(item.get("inbox_path") or ""),
            partitions=final_partitions,
            tags=final_tags,
            ai_summary=summary,
            personal_summary=manuscript,
            summary_type=summary_type,
            related=related,
            ai_suggested_tags=ai_suggested_tags,
            ai_suggested_partitions=ai_suggested_partitions,
            llm_keywords=llm_keywords,
            layout_text=str(item.get("layout_text") or ""),
        )

        # 索引 + 链接 + 建议状态
        self._index_processed(
            path,
            final_title,
            summary,
            manuscript,
            final_tags,
            related,
            item_id=item_id,
            partitions=final_partitions,
        )

        # 状态流转 → reviewed
        # 非 pending_review 的来源状态（ai_failed / extracted / extract_failed）
        # 不在状态机的合法迁移表里，这里直接落库（用户已显式确认）。
        if current_status == "pending_review":
            self.ingest.transition(item_id, "reviewed")
        else:
            self.ingest.update_item(item_id, status="reviewed")
        self.ingest.update_item(item_id, title=final_title)
        # v62：A 层文件名已在写 B 层之前同步改名（见上方），
        # 这里不再改名 —— 否则 B 层 source_inbox 会指回旧文件名。
        # B 层产物路径写回条目（之后能在工作区/详情里看到产物在哪）
        self.ingest.update_item(item_id, processed_path=path.as_posix())
        # v44：摘要类型也回写 items。此前只写 B 层 md，条目行还是 AI worker
        # 当时的旧值 → 核准后徽标不跟着变。路由默认 bullets，与 DB 列默认一致。
        self.ingest.update_item(item_id, ai_summary_type=summary_type)

        # 排 embedding job（P9）
        from app.workers.queue import get_queue

        get_queue().enqueue(item_id, "embed", priority=7)

        return {
            "ok": True,
            "path": path.as_posix(),
            "digested": bool(manuscript),
            "title": final_title,
            "tags": final_tags,
        }

    def _fallback_summary(self, item: dict[str, Any]) -> str:
        """AI 摘要缺失时的兜底（用原文前 500 字）。"""
        raw = str(item.get("raw_text") or "")
        if not raw:
            return ""
        return raw[:500]

    def _upsert_vocab(self, tags: list[str], partitions: list[str]) -> None:
        if not tags and not partitions:
            return

        def _run(conn: sqlite3.Connection) -> None:
            for name in tags:
                conn.execute(
                    "INSERT INTO tags(name, source) VALUES(?, 'ai') "
                    "ON CONFLICT(name) DO NOTHING",
                    (name,),
                )
        # 分区是树：走 partition_service 按路径去重（同名可存在于不同父级）
        from app.services.partition_service import get_partition_service

        psvc = get_partition_service()
        for name in partitions:
            try:
                psvc.ensure_by_name(name)
            except ValueError:
                continue

        self.db.write(_run)

    def _ai_originals(self, item_id: int) -> tuple[list[str], list[str], list[str]]:
        """取回 AI 的原始建议（供 frontmatter 追溯，永不被用户勾选结果覆盖）。"""
        rows = self.db.query(
            "SELECT suggestion_type, suggestion_value FROM ai_suggestions "
            "WHERE note_path = ? ORDER BY id",
            (f"item:{item_id}",),
        )
        tags: list[str] = []
        partitions: list[str] = []
        keywords: list[str] = []
        for row in rows:
            value = str(row["suggestion_value"] or "")
            if not value:
                continue
            stype = row["suggestion_type"]
            if stype == "tag" or stype == "new_tag":
                tags.append(value)
            elif stype == "partition":
                partitions.append(value)
            elif stype == "related_keyword":
                keywords.append(value)
        return tags, partitions, keywords

    def _write_processed(
        self,
        title: str,
        source_url: str,
        platform: str,
        inbox_path: str,
        partitions: list[str],
        tags: list[str],
        ai_summary: str,
        personal_summary: str,
        summary_type: str,
        related: list[str],
        ai_suggested_tags: list[str] | None = None,
        ai_suggested_partitions: list[str] | None = None,
        llm_keywords: list[str] | None = None,
        layout_text: str = "",
    ) -> Path:
        """写 B 层 md（§4.3 frontmatter）。

        v58：正文不再是空壳。用户要求「最终只有排版后的文件显示和入库」——
        所以排过版的条目把排版稿写进正文；没排版就保持原来的「回查原文」
        一行（原文在 A 层，不重复抄一份）。
        """
        self.cfg.vault.ensure()
        date_str = vault_mod.datetime.now().strftime("%Y-%m-%d")
        stem = vault_mod.sanitize_filename(f"{date_str}-{title}")
        # v71k：分区要**落到目录**（用户口径：Obsidian 打开要能看到结构）。
        # 以前所有 B 层 md 都平铺在 02_Processed/ 根下，分区只活在数据库里，
        # 换任何别的 Markdown 工具打开都只剩一坨文件 —— 等于分区没起作用。
        # 有分区就写 02_Processed/<分区路径>/，无分区保持平铺。
        from app.core.partition_paths import dir_for

        target_dir = dir_for(self.cfg.vault.dir("processed"), partitions)
        path = vault_mod.unique_path(target_dir, stem, ".md")

        # A 层引用（回查原文）
        source_inbox = ""
        if inbox_path:
            try:
                rel = Path(inbox_path).relative_to(self.cfg.vault.path).as_posix()
                source_inbox = f"[[{rel[:-3]}]]" if rel.endswith(".md") else f"[[{rel}]]"
            except (ValueError, OSError):
                source_inbox = f"[[{Path(inbox_path).stem}]]"

        frontmatter: dict[str, Any] = {
            "title": title,
            "type": "processed",
            "source_inbox": source_inbox,
            "source_url": source_url,
            "platform": platform,
            "partitions": partitions,
            "tags": tags,
            "ai_summary": ai_summary,
            "personal_summary": personal_summary,
            "ai_model": self._ai_model(),
            "ai_suggested_tags": ai_suggested_tags or [],
            "ai_suggested_partitions": ai_suggested_partitions or [],
            "embedding_related": related,
            "llm_related_keywords": llm_keywords or [],
            "confirmed_related": related,
            "digested": bool(personal_summary.strip()),
            "created": vault_mod.now_iso(),
            "reviewed_at": vault_mod.now_iso(),
        }
        body = f"回查原文：{source_inbox}\n" if source_inbox else ""
        laid_out = (layout_text or "").strip()
        if laid_out:
            # 排版稿才是用户最终要留的那份正文（v58 用户要求）。
            body += f"\n## 正文\n\n{laid_out}\n"
        return vault_mod.write_note(path, frontmatter, body)

    def _index_processed(
        self,
        path: Path,
        title: str,
        summary: str,
        manuscript: str,
        tags: list[str],
        related: list[str],
        item_id: int | None = None,
        partitions: list[str] | None = None,
    ) -> None:
        """写 notes 表 / FTS / links / suggestions 状态。"""
        from app.core import fts as fts_mod

        tags_text = " ".join(tags)
        columns = fts_mod.build_columns(
            title=title,
            summary=summary,
            manuscript=manuscript,
            body="",
            tags=tags_text,
        )
        snippet_src = fts_mod.build_snippet_src(
            title=title, summary=summary, manuscript=manuscript, tags=tags_text
        )
        rel_path = path.as_posix()
        digested = 1 if manuscript.strip() else 0

        # 解析 related 中的 [[...]] → 目标笔记路径
        # v58 / T2.6：建一次 resolver 共享，别在循环里反复全库扫描
        from app.services.link_resolver import LinkResolver

        link_resolver = LinkResolver(self.cfg.vault.path).build()
        targets: list[str] = []
        for rel in related:
            target = self._resolve_link(rel, resolver=link_resolver)
            if target:
                targets.append(target)

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO notes(note_path, level, title, form, "
                "personal_summary_empty, digested, archived, created_at, reviewed_at) "
                "VALUES(?, 'processed', ?, '', ?, ?, 0, ?, ?) "
                "ON CONFLICT(note_path) DO UPDATE SET title=excluded.title, "
                "personal_summary_empty=excluded.personal_summary_empty, "
                "digested=excluded.digested, reviewed_at=excluded.reviewed_at",
                (
                    rel_path,
                    title,
                    0 if digested else 1,
                    digested,
                    vault_mod.now_iso(),
                    vault_mod.now_iso(),
                ),
            )
            conn.execute(
                "DELETE FROM notes_fts WHERE note_path = ?", (rel_path,)
            )
            conn.execute(
                "INSERT INTO notes_fts(title, summary, manuscript, body, tags, level, "
                "note_path, snippet_src) VALUES(?,?,?,?,?,?,?,?)",
                (
                    columns["title"],
                    columns["summary"],
                    columns["manuscript"],
                    columns["body"],
                    columns["tags"],
                    "processed",
                    rel_path,
                    snippet_src,
                ),
            )
            # note_tags
            conn.execute("DELETE FROM note_tags WHERE note_id IN "
                         "(SELECT id FROM notes WHERE note_path = ?)", (rel_path,))
            row = conn.execute(
                "SELECT id FROM notes WHERE note_path = ?", (rel_path,)
            ).fetchone()
            if row is not None:
                for tag in tags:
                    trow = conn.execute(
                        "SELECT id FROM tags WHERE name = ?", (tag,)
                    ).fetchone()
                    if trow is not None:
                        conn.execute(
                            "INSERT OR IGNORE INTO note_tags(note_id, tag_id) VALUES(?,?)",
                            (row["id"], trow["id"]),
                        )
                # note_partitions —— 漏写会让「按分区搜索」永远命中 0 条
                conn.execute(
                    "DELETE FROM note_partitions WHERE note_id = ?", (row["id"],)
                )
                for part in (partitions or []):
                    # v71k：分区按 **path** 查，不是按 name。
                    # 分区是树，`方法论` 这个名字在不同父级下可以重复出现
                    # （`知识管理/方法论` 与 `写作/方法论`）；
                    # 按 name 查会随机命中一个，把笔记挂到错的分区上 ——
                    # 表现为「按分区搜索」搜出来一堆不相干的笔记。
                    # path 才是唯一键（与 ai_service._load_vocab 的用法一致）。
                    prow = conn.execute(
                        "SELECT id FROM partitions WHERE path = ? OR "
                        "(path = '' AND name = ?)",
                        (part, part),
                    ).fetchone()
                    if prow is not None:
                        conn.execute(
                            "INSERT OR IGNORE INTO note_partitions(note_id, partition_id) "
                            "VALUES(?,?)",
                            (row["id"], prow["id"]),
                        )
            # confirmed_related → links
            if row is not None:
                conn.execute(
                    "DELETE FROM links WHERE src_note_id = ? AND kind = 'confirmed'",
                    (row["id"],),
                )
                for target in targets:
                    trow = conn.execute(
                        "SELECT id FROM notes WHERE note_path = ?", (target,)
                    ).fetchone()
                    if trow is not None:
                        conn.execute(
                            "INSERT OR IGNORE INTO links(src_note_id, dst_note_id, kind) "
                            "VALUES(?,?,'confirmed')",
                            (row["id"], trow["id"]),
                        )

            # 建议状态落库：只标记用户实际确认的为 accepted，其余为 rejected
            conn.execute(
                "UPDATE ai_suggestions SET status = 'rejected' WHERE note_path = ? "
                "AND suggestion_type IN ('tag','partition')",
                (f"item:{item_id}",),
            )
            for name in tags or []:
                conn.execute(
                    "UPDATE ai_suggestions SET status = 'accepted' WHERE note_path = ? "
                    "AND suggestion_type IN ('tag','new_tag') AND suggestion_value = ?",
                    (f"item:{item_id}", name),
                )
            for name in partitions or []:
                conn.execute(
                    "UPDATE ai_suggestions SET status = 'accepted' WHERE note_path = ? "
                    "AND suggestion_type = 'partition' AND suggestion_value = ?",
                    (f"item:{item_id}", name),
                )

        self.db.write_tx(_run)

    def _resolve_link(self, raw: str, resolver: Any | None = None) -> str:
        """把 [[目标]] 或路径解析成 vault 内绝对路径（找不到则跳过）。

        v58 / T2.6：`related` 循环里原来每次调用都 `LinkResolver().build()`
        —— build 会全库 rglob 所有 md，k 个 related 就是 k 次全库扫描。
        confirm 里建一次传进来，k 次解析共享同一份映射（build 自带 _built 幂等）。
        """
        target = raw.strip()
        if target.startswith("[[") and target.endswith("]]"):
            target = target[2:-2]
        if not target:
            return ""
        if resolver is None:
            from app.services.link_resolver import LinkResolver

            resolver = LinkResolver(self.cfg.vault.path).build()
        return resolver.resolve(target)

    def _decorate_title(self, rows: list[Any]) -> list[dict[str, Any]]:
        """给列表补一个可读标题 `display_title`（v70k，用户 2026-11-23）。

        用户报：「核准区的文件名字又不太对劲」—— 实测他的条目
        `title` 字段存的是 `ff82faf3c7c0f549...`（源文件名本身是内容哈希），
        而审阅区早就通过 `title_hint` 显示了可读标题。

        核准区这边三个列表（pending / manual / ai_failed）都直接查 DB 的
        `title`，于是同一批数据在审阅区叫「分类的三大技巧」、
        到核准区又变回哈希 —— 用户当然觉得"不对劲"。

        这里统一补 `display_title`，**不动 DB 的 title**（那是溯源用的）。
        """
        from app.core.title_hint import title_hint

        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            # v70m：文件是否已被删除（前端据此标记，见用户 2026-11-24 的第 4 条）
            from app.core.md_check import md_exists

            _p = str(d.get("inbox_path") or "").strip()
            d["md_missing"] = bool(_p) and not md_exists(_p)
            # 传**真实正文和原始文件名**：只传空 body 会退到「（转写中 xxxx）」
            # 那种兜底措辞，而这条可能早就总结完了 —— 文案会自相矛盾。
            d["display_title"] = title_hint(
                str(d.get("title") or ""),
                str(d.get("raw_text") or ""),
                str(d.get("source_name") or ""),
                str(d.get("status") or ""),
                # v70ax：没有正文时用它当区分符（见 title_hint 第 4 步）。
                # 数据库列叫 `audio_ms`。
                duration_ms=d.get("audio_ms"),
            )
            out.append(d)
        return out

    # -- 待核准列表 -------------------------------------------------------
    def list_pending(self, limit: int = 50) -> list[dict[str, Any]]:
        """待核准队列（AI 已完成，**已在 A 层**，等写 B 层）。

        另见 list_manual——AI 挂了时用户仍需能手工核准那些条目。

        ## v71u（用户 2026-11-30）：「那核准区是干什么用的」

        这里收 `pending_review` 是**对的**：它们已经通过审阅、写进了
        `01_Inbox`、也跑完了 AI 总结，剩下的事只有"核准 → 写 B 层"。

        之前出问题的是**审阅区**也收了同一批状态，导致同一条素材在两个
        区域同时出现，而且审阅区那个按钮还写着「审阅通过（A 层）」——
        按下去是空操作。现在审阅区只认 `extracted` / `extract_failed`
        （见 `ingest_service._REVIEW_QUEUE_STATUSES`），两边彻底分开。
        """
        rows = self.db.query(
            "SELECT id, title, platform, source_url, created_at, status, inbox_path, asr, "
            "raw_text, source_name, length(raw_text) AS raw_length, "
            # v70ax：转写中还没正文时，时长是唯一有意义的区分依据。
            # **列名是 `audio_ms`**，不是 `duration_ms` —— 后者是
            # `workbench_service` 输出给前端的字段名，数据库里没有这一列
            # （我一开始照输出字段名写 SQL，直接 no such column）。
            "audio_ms "
            "FROM items WHERE status = 'pending_review' "
            "ORDER BY id ASC LIMIT ?",
            (limit,),
        )
        return self._decorate_title(rows)

    def list_manual(self, limit: int = 50) -> list[dict[str, Any]]:
        """需要人工介入的条目（AI 失败 / 已生成但没确认）。

        这些条目不阻塞在"反复重试 AI"上——用户可以直接手写摘要并入库。
        但**入口仍然是 AI 总结过**（v70：`extracted` / `raw_ready` /
        `ready_to_parse` 都从这里移除了，它们分别是审阅区、AI 总结候选，
        不该出现在核准区）。

        **不含 pending_review**：那批已经在「待核准」队列里了，
        再放一遍会让同一条目在界面出现两次，剩余条数也会算重。
        """
        placeholders = ",".join("?" for _ in MANUAL_CONFIRMABLE)
        rows = self.db.query(
            f"SELECT id, title, platform, source_url, created_at, status, inbox_path, "
            f"asr, error_reason, error_detail, raw_text, source_name, "
            f"length(raw_text) AS raw_length "
            f"FROM items WHERE status IN ({placeholders}) "
            f"AND status != 'pending_review' "
            f"ORDER BY id ASC LIMIT ?",
            [*sorted(MANUAL_CONFIRMABLE), limit],
        )
        return self._decorate_title(rows)

    def list_ai_failed(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, title, platform, source_url, created_at, status, error_detail, "
            "raw_text, source_name FROM items WHERE status = 'ai_failed' "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return self._decorate_title(rows)

    def skip(self, item_id: int) -> dict[str, Any]:
        """放弃核准：退回 pending_review 或标记跳过（§6.3）。"""
        item = self.ingest.get_item(item_id)
        if item is None:
            raise KeyError("条目不存在")
        return {"ok": True, "item": item}

    def list_digest_pending(self, limit: int = 100) -> list[dict[str, Any]]:
        """待补手稿清单（digested 软门槛）。"""
        rows = self.db.query(
            "SELECT note_path, title, created_at FROM notes "
            "WHERE level='processed' AND personal_summary_empty=1 AND archived=0 "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]


_review: ReviewService | None = None


def get_review_service() -> ReviewService:
    global _review
    if _review is None:
        _review = ReviewService()
    return _review
