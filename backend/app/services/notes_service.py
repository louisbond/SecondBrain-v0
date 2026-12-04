"""C 层笔记服务：创作笔记 CRUD、引用解析、外部导入、灵感推荐。

对齐 v0.5.0 §9：
- 单一笔记类型 `type: note`，`form: fragment|article` 字段区分形式；
- 引用：编辑器插入 `[[]]`，`citations` 解析为 `links(kind=citation)`；
- 外部导入：粘贴 md 或纯文本，自动建 C 层笔记并解析已有 `[[]]`；
- 灵感推荐：编辑时取（标题+正文前 500 字）向量召回 Top-5。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core import vault as vault_mod
from app.core.config import get_config
from app.core.db import get_db
from app.core.tokenizer import normalize_tag
from app.services.link_resolver import LinkResolver


def _fts_or_like(q: str) -> str:
    """把用户输入转成 FTS5 MATCH 串；拿不到合法的就返回一个不命中的占位。

    为什么不能直接传原文：FTS5 的 MATCH 语法对引号、括号、`*`、`-`
    等字符敏感。实测 `()`、`C++`、`"引号"` 这些会让 SQL 直接抛
    `unterminated string` —— 双链补全当场崩掉（这是 2026-11-22 抓到的真 bug：
    `build_match_query("()")` 返回了一个引号没闭合的串）。

    所以这里做**双向保险**：
      ① 先让分词器构造；
      ② 再检查构造结果是否"看起来合法"（引号成对）；
      ③ 不合法就返回不命中占位，让"正文兜底"这一路静默失效，
         而不是把整个候选列表搞挂。

    静默失效是可接受的：标题/标签/分区三路仍然工作，
    用户看到的只是"正文没参与匹配"，而不是功能报错。
    """
    try:
        from app.core.tokenizer import build_match_query

        mq = build_match_query(q)
        if not mq:
            return _NO_MATCH
        # 引号必须成偶数，否则 SQLite 会报 unterminated string
        if mq.count('"') % 2 != 0:
            return _NO_MATCH
        return mq
    except Exception:  # noqa: BLE001
        return _NO_MATCH


# FTS5 里一个不存在的 token：保证不会命中任何行，且语法合法
_NO_MATCH = '"__sb_no_match__"'


def _refresh_vector(path: Path) -> None:
    """为 C 层笔记生成/刷新向量（智能检索的语义通道要用）。

    单独抽出来是因为 create_note / update_note 两处都要用，
    而且都遵循同一条原则：**失败不能阻塞保存**。
    笔记已经落盘，向量丢了下次还能重建；但保存失败用户会丢内容。

    为什么 C 层此前完全没有向量：B 层走「核准时 enqueue embed job」，
    C 层走的是另一条 create_note 路径，那条路径从来没接过向量生成。
    实测症状：库里有 2 篇原创，`embeddings` 表里 0 条，
    智能检索只召回 B 层 —— 用户「我自己写的东西搜不到」。
    """
    try:
        from app.services.embedding_service import get_embedding_service

        es = get_embedding_service()
        if es.available():
            es.embed_note(path.as_posix())
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning(
            "笔记已保存但生成向量失败：%s", path, exc_info=True
        )


class NotesService:
    """C 层笔记服务。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self.db = get_db()

    # -- 路径边界 ---------------------------------------------------------
    def _vault_root(self) -> Path:
        return Path(self.cfg.vault.path).resolve()

    def _resolve_in_vault(self, note_path: str) -> Path | None:
        """把传入的笔记路径解析成**知识库内**的绝对路径。

        没有这一步，持有令牌的调用者能用 `D:/任意文件` 或 `../../etc/passwd`
        让 get/update/delete 读写 vault 之外的任意文件。
        （move 接口本来就有校验，是 get/update/delete 漏了。）

        返回 None 表示越界 —— 调用方应报 400/404。
        """
        root = self._vault_root()
        raw = Path(note_path)
        # 相对路径按知识库根解析；绝对路径必须本身就在知识库内
        candidate = raw if raw.is_absolute() else (root / raw)
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (ValueError, OSError):
            return None
        return resolved

    # -- 读取 -------------------------------------------------------------
    def get_note(self, note_path: str) -> dict[str, Any] | None:
        path = self._resolve_in_vault(note_path)
        if path is None:
            return None
        if not path.exists():
            # 尝试按文件名解析
            resolved = vault_mod.link_target_to_relpath(note_path, self.cfg.vault.path)
            path = self._resolve_in_vault(resolved)
            if path is None or not path.exists():
                return None

        note = vault_mod.read_note(path)
        if note is None:
            return None

        from app.services.search_service import get_search_service

        search = get_search_service()
        rel = path.as_posix()
        return {
            "note_path": rel,
            "title": note.title,
            "level": note.level,
            "form": note.form,
            "frontmatter": note.frontmatter,
            # 双摘要（AI 在上、个人手稿在下）——阅读页直接用这两个顶层字段，
            # 不要让前端去 frontmatter 里翻（v29 时前端读 note.summary / note.manuscript，
            # 后端没返回 → 两块永远不渲染）。
            "summary": note.summary,
            "manuscript": note.manuscript,
            "body": note.body,
            "tags": note.tags,
            "partitions": note.partitions,
            "digested": note.digested,
            "citations": vault_mod.parse_wikilinks(
                str(note.frontmatter.get("citations") or "")
            ),
            "backlinks": search.backlinks(rel),
            "outlinks": search.outlinks(rel),
        }

    def list_notes(
        self, limit: int = 100, offset: int = 0, include_processed: bool = False
    ) -> list[dict[str, Any]]:
        """笔记列表（首页/原创区的文件树数据源）。

        v58：`include_processed=True` 时把 B 层 processed 也带上 —— 首页要能
        看到「审阅通过后入库的成品」，以前只查 level='note'，用户明明通过了
        审阅、vault 里也有文件，首页文件树却一片空白（2026-11-20 反馈）。
        """
        levels = ("note", "processed") if include_processed else ("note",)
        marks = ",".join("?" for _ in levels)
        rows = self.db.query(
            "SELECT n.note_path, n.title, n.form, n.digested, n.archived, n.created_at, "
            "n.reviewed_at FROM notes n WHERE n.level IN (" + marks + ") "
            "ORDER BY n.created_at DESC LIMIT ? OFFSET ?",
            (*levels, limit, offset),
        )
        # rel_path：相对知识库根目录的路径，文件树按它建目录结构
        root = str(get_config().vault.path).replace("\\", "/").rstrip("/")
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            p = str(d.get("note_path") or "").replace("\\", "/")
            d["rel_path"] = p[len(root) + 1 :] if p.startswith(root + "/") else p
            out.append(d)
        return out

    def list_uncategorized(self, limit: int = 50) -> dict[str, Any]:
        """未归类的笔记：没有任何分区（归类）关联、且没归档。

        用户库里总有些笔记从没被归到任何分类下，自己都忘了它们还躺着。
        任务栏右侧要给一个「未归类 · 库中 N 条」的入口，点开就能看到并进去归类。

        口径：`notes` 里没有 `note_partitions` 关联行 + `archived = 0`。
        已归档的不算 —— 归档意味着处理完了。

        v70（用户 2026-11-22 明确）：**只算 B/C 层**。
        用户原话：「图中的未归类改为只计算 b/c 层文件，a 层要能通过 b/c 层的
        双链找到（无论是否移动位置），所以不计算 a 层」。

        A 层（`level='inbox'`）是原始素材，不需要「归类」—— 它的归属由
        B 层 md 的 `source_inbox` 双链表达，素材挪到哪个子目录都还找得到。
        把 A 层算进未归类，等于每采一条素材就多一条"待整理"，
        永远清不完（用户看到的 5 条其实就是刚采的 5 个视频）。
        """
        base_where = (
            "n.archived = 0 AND n.level IN ('processed','note') "
            "AND NOT EXISTS (SELECT 1 FROM note_partitions np WHERE np.note_id = n.id)"
        )
        total = int(
            self.db.scalar(f"SELECT COUNT(*) FROM notes n WHERE {base_where}") or 0
        )
        rows = self.db.query(
            "SELECT n.id, n.note_path, n.title, n.level, n.created_at FROM notes n "
            f"WHERE {base_where} "
            "ORDER BY n.created_at DESC, n.id DESC LIMIT ?",
            (max(1, int(limit)),),
        )
        root = str(get_config().vault.path).replace("\\", "/").rstrip("/")
        items: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            p = str(d.get("note_path") or "").replace("\\", "/")
            d["rel_path"] = p[len(root) + 1 :] if p.startswith(root + "/") else p
            d["partitions"] = []  # 未归类：分区列表恒为空（前端据此显示「未归类」）
            items.append(d)
        return {"count": total, "items": items}

    # -- 写入 -------------------------------------------------------------
    def create_note(
        self,
        title: str,
        body: str = "",
        form: str = "fragment",
        tags: list[str] | None = None,
        partitions: list[str] | None = None,
        citations: list[str] | None = None,
        digested: bool = False,
    ) -> dict[str, Any]:
        """新建 C 层笔记。"""
        self.cfg.vault.ensure()
        title = (title or "").strip() or "未命名"
        stem = vault_mod.sanitize_filename(
            f"{datetime.now().strftime('%Y-%m-%d')}-{title}"
        )

        final_tags = [normalize_tag(t) for t in (tags or [])]
        final_tags = [t for t in final_tags if t]
        final_parts = [normalize_tag(p) for p in (partitions or [])]
        final_parts = [p for p in final_parts if p]

        # v71k：分区要落到磁盘目录（Obsidian 只看目录树，不认数据库）。
        # 无分区时保持平铺在 03_Notes/ 根下。
        from app.core.partition_paths import dir_for

        target_dir = dir_for(self.cfg.vault.dir("notes"), final_parts)
        path = vault_mod.unique_path(target_dir, stem, ".md")

        # 引用来源：显式 citations ∪ 正文中的 [[...]]
        citation_links = [c.strip() for c in (citations or []) if c.strip()]
        body_links = vault_mod.parse_wikilinks(body or "")
        for link in body_links:
            if link not in citation_links:
                citation_links.append(link)

        frontmatter: dict[str, Any] = {
            "title": title,
            "type": "note",
            "form": form if form in ("fragment", "article") else "fragment",
            "tags": final_tags,
            "partitions": final_parts,
            "citations": [f"[[{c}]]" for c in citation_links],
            "digested": bool(digested),
            "created": vault_mod.now_iso(),
        }
        vault_mod.write_note(path, frontmatter, body or "")
        self._upsert_tags(final_tags)
        self._upsert_partitions(final_parts)
        self._index_note(path, frontmatter, body or "")

        # v69g 修：**原创笔记也要生成向量**（见 _refresh_vector 的说明）。
        # 同步生成而不是排队：原创保存是用户主动操作，保存后立刻搜就该搜得到。
        _refresh_vector(path)

        return {"note_path": path.as_posix(), "title": title}

    def update_note(
        self,
        note_path: str,
        title: str | None = None,
        body: str | None = None,
        form: str | None = None,
        tags: list[str] | None = None,
        partitions: list[str] | None = None,
        digested: bool | None = None,
    ) -> dict[str, Any]:
        """更新 C 层笔记。"""
        path = self._resolve_in_vault(note_path)
        if path is None:
            # 越界路径：不是"不存在"，是"不让你碰"
            raise PermissionError("笔记路径不在知识库内")
        if not path.exists():
            resolved = vault_mod.link_target_to_relpath(note_path, self.cfg.vault.path)
            path = self._resolve_in_vault(resolved)
            if path is None or not path.exists():
                raise KeyError("笔记不存在")

        note = vault_mod.read_note(path)
        if note is None:
            raise KeyError("笔记读取失败")

        fm = dict(note.frontmatter)
        if title is not None:
            fm["title"] = title.strip()
        if form is not None:
            fm["form"] = form
        if tags is not None:
            final_tags = [normalize_tag(t) for t in tags]
            fm["tags"] = [t for t in final_tags if t]
            self._upsert_tags(fm["tags"])
        if partitions is not None:
            final_parts = [normalize_tag(p) for p in partitions]
            fm["partitions"] = [p for p in final_parts if p]
            self._upsert_partitions(fm["partitions"])
        if digested is not None:
            fm["digested"] = bool(digested)

        new_body = note.body if body is None else body

        # v71k：分区改了 → 文件也要跟着搬到对应目录。
        # 不搬的话，Obsidian 里看到的目录结构会和界面上的分区不一致：
        # 用户把笔记从「速度」改到「方法」，磁盘上还留在 速度/ 里，
        # 下次重建索引又会按目录把它推回「速度」—— 分区白改。
        if partitions is not None:
            path, fm = self._move_to_partition_dir(path, fm)

        vault_mod.write_note(path, fm, new_body)

        # 引用从正文自动补全（[[...]] → citations）
        links = vault_mod.parse_wikilinks(new_body)
        if links:
            fm["citations"] = [f"[[{stem}]]" for stem in dict.fromkeys(links)]
            vault_mod.write_note(path, fm, new_body)

        self._index_note(path, fm, new_body)

        # v69g：正文改了 → 向量必须重算，否则智能检索还按旧内容召回。
        # 这与 create_note 里的理由相同，只是"过时"比"缺失"更隐蔽：
        # 搜出来的摘要和实际内容对不上，用户会以为检索错乱。
        _refresh_vector(path)

        return {"note_path": path.as_posix(), "title": fm.get("title", "")}

    def _move_to_partition_dir(
        self, path: Path, fm: dict[str, Any]
    ) -> tuple[Path, dict[str, Any]]:
        """分区变了就把文件搬到 `层目录/<分区路径>/`（v71k）。

        **为什么必须搬**：Obsidian 没有数据库，它只看目录树。分区只改
        frontmatter 而文件留在原目录时，两边立刻不一致；更糟的是
        `index_service._dir_partition_candidates` 会按**目录**再推一次分区，
        重建索引时把旧分区又塞回笔记里 —— API 返回「改成功了」但用户看到的
        分区没变。这是"改了没反应"类缺陷的典型形态。

        安全边界：
        - 只在 B/C 层目录内搬（A 层原文不属于任何分区，_reports 是工具产出）；
        - 目标目录算不出来（无分区/分区名全被净化掉）→ 原地不动；
        - 目标已有同名文件 → 用 unique_path 生成新名，绝不覆盖；
        - 搬完同步 notes/notes_fts/embeddings 的路径，并改写别处指向它的链接。
        """
        from app.core.partition_paths import dir_for

        # v58：两边都 resolve 再比 —— %TEMP% 在用户名带空格的机器上是
        # 8.3 短名（C:\Users\LOUISB~1\...），而 _resolve_in_vault 内部用
        # resolve() 展开成长名（C:\Users\Louis bond2\...）。
        # 直接 relative_to 会抛 ValueError → 提前 return → 分区改了但文件不搬，
        # 同一篇笔记在旧目录留一份（test_v71k 抓到的真 bug）。
        try:
            rel = path.resolve().relative_to(self.cfg.vault.path.resolve())
        except ValueError:
            return path, fm
        top = rel.parts[0] if rel.parts else ""
        if top not in (self.cfg.vault.processed_dir, self.cfg.vault.notes_dir):
            return path, fm

        # 同样用 resolve 后的 vault 根，保证 base/target_dir 与 path 同源
        #（否则一个短名一个长名，下面 target_dir.resolve() == path.parent.resolve()
        # 虽能比对，但 dst 写回 DB 时路径格式又不一致）。
        base = self.cfg.vault.path.resolve() / top
        parts = [str(p) for p in (fm.get("partitions") or []) if str(p).strip()]
        target_dir = dir_for(base, parts)
        if target_dir.resolve() == path.parent.resolve():
            return path, fm

        target_dir.mkdir(parents=True, exist_ok=True)
        dst = target_dir / path.name
        if dst.exists():
            dst = vault_mod.unique_path(target_dir, path.stem, path.suffix)

        old_rel = path.as_posix()
        new_rel = dst.as_posix()
        try:
            # Obsidian 打开时文件可能被占用；搬不动就保持原位，
            # 让用户能继续保存内容（内容比目录结构重要）。
            path.replace(dst)
        except OSError:
            import logging

            logging.getLogger(__name__).warning(
                "分区改目录失败，文件保持原位：%s → %s", old_rel, new_rel, exc_info=True
            )
            return path, fm

        self._rewrite_links(old_rel, new_rel)

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE notes SET note_path = ? WHERE note_path = ?", (new_rel, old_rel)
            )
            conn.execute(
                "UPDATE notes_fts SET note_path = ? WHERE note_path = ?",
                (new_rel, old_rel),
            )
            # 向量按 note_path 存，不改就会出现「旧路径有向量、新路径没有」，
            # 智能检索再也召不回这篇笔记（而且看不出来）。
            conn.execute(
                "UPDATE embeddings SET note_path = ? WHERE note_path = ?",
                (new_rel, old_rel),
            )

        self.db.write_tx(_run)
        return dst, fm

    def backlinks(self, note_path: str, limit: int = 50) -> list[dict[str, Any]]:
        """谁引用了这篇笔记（反向链接）。

        links 表在每次保存时就地维护（`_index_note` 里按 src 删旧插新），
        所以这里直接读即可，不需要临时重扫 vault。
        """
        row = self.db.query_one("SELECT id FROM notes WHERE note_path = ?", (note_path,))
        if row is None:
            # 前端可能传文件名/stem（笔记被重命名过），退化成后缀匹配
            name = Path(note_path).name
            row = self.db.query_one(
                "SELECT id FROM notes WHERE note_path LIKE ? ORDER BY id DESC LIMIT 1",
                (f"%{name}",),
            )
        if row is None:
            return []

        rows = self.db.query(
            "SELECT n.note_path, n.title, n.level, l.kind "
            "FROM links l JOIN notes n ON n.id = l.src_note_id "
            "WHERE l.dst_note_id = ? "
            "ORDER BY CASE n.level WHEN 'processed' THEN 0 ELSE 1 END, n.id DESC "
            "LIMIT ?",
            (int(row["id"]), max(1, int(limit))),
        )
        return [
            {
                "note_path": str(r["note_path"]),
                "title": str(r["title"] or Path(str(r["note_path"])).stem),
                "level": str(r["level"] or "note"),
                "kind": str(r["kind"] or "citation"),
            }
            for r in rows
        ]

    def suggest(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """双链补全候选：按**标题 / 路径 / 标签 / 分区 / 正文**召回。

        v69d 修正（用户口径：「编辑区要有双链、关键词、归类（分区）和标签」）：
        以前只 `WHERE title LIKE ? OR note_path LIKE ?` —— 打 `[[知识管理`
        只找得到**标题里含这四个字**的笔记。可用户的库里大量笔记是靠
        标签/分区归档的（标题是「一天只做三件事的安排方式」，分区是「时间管理」），
        所以按分区名反而搜不出来，双链的"手动连接"能力等于半残。

        现在四路一起匹配，并按**证据强度**排序：
          · 标题命中       → 最优先（用户往往记得标题）
          · 标签/分区命中  → 次之（这正是"靠归类检索"的场景）
          · 路径命中       → 再次
          · 正文命中       → 最后（兜底，避免把候选刷满）
        C 层（原创）依然在同等条件下优先于 B 层与 A 层：
        引用一篇自己写的笔记，比引用一条采集原文更常见。
        """
        q = (query or "").strip()
        limit = max(1, min(int(limit or 12), 50))
        if not q:
            rows = self.db.query(
                "SELECT note_path, title, level FROM notes WHERE archived = 0 "
                "ORDER BY CASE level WHEN 'note' THEN 0 WHEN 'processed' THEN 1 ELSE 2 END, "
                "id DESC LIMIT ?",
                (limit,),
            )
            return [
                {
                    "note_path": str(r["note_path"]),
                    "title": str(r["title"] or Path(str(r["note_path"])).stem),
                    "level": str(r["level"] or "note"),
                    "reason": "",
                }
                for r in rows
            ]

        pattern = f"%{q}%"
        rows = self.db.query(
            """SELECT n.note_path, n.title, n.level,
                      (CASE WHEN n.title LIKE ? THEN 3 ELSE 0 END
                     + CASE WHEN EXISTS (
                         SELECT 1 FROM note_tags nt JOIN tags t ON t.id = nt.tag_id
                         WHERE nt.note_id = n.id AND t.name LIKE ?
                       ) THEN 2 ELSE 0 END
                     + CASE WHEN EXISTS (
                         SELECT 1 FROM note_partitions np
                         JOIN partitions p ON p.id = np.partition_id
                         WHERE np.note_id = n.id
                           AND (p.name LIKE ? OR p.path LIKE ?)
                       ) THEN 2 ELSE 0 END
                     + CASE WHEN n.note_path LIKE ? THEN 1 ELSE 0 END
                      ) AS score
               FROM notes n
               WHERE n.archived = 0
                 AND (n.title LIKE ? OR n.note_path LIKE ?
                      OR EXISTS (
                        SELECT 1 FROM note_tags nt JOIN tags t ON t.id = nt.tag_id
                        WHERE nt.note_id = n.id AND t.name LIKE ?
                      )
                      OR EXISTS (
                        SELECT 1 FROM note_partitions np
                        JOIN partitions p ON p.id = np.partition_id
                        WHERE np.note_id = n.id
                          AND (p.name LIKE ? OR p.path LIKE ?)
                      )
                      OR EXISTS (
                        SELECT 1 FROM notes_fts f
                        WHERE f.note_path = n.note_path AND notes_fts MATCH ?
                      ))
               ORDER BY score DESC,
                        CASE n.level WHEN 'note' THEN 0 WHEN 'processed' THEN 1 ELSE 2 END,
                        n.id DESC
               LIMIT ?""",
            (
                pattern,          # score: 标题
                pattern,          # score: 标签
                pattern, pattern,  # score: 分区名/路径
                pattern,          # score: 路径
                pattern, pattern,  # where: 标题/路径
                pattern,          # where: 标签
                pattern, pattern,  # where: 分区
                _fts_or_like(q),  # where: 正文（FTS，失败时由外层兜底）
                limit,
            ),
        )
        return [
            {
                "note_path": str(r["note_path"]),
                "title": str(r["title"] or Path(str(r["note_path"])).stem),
                "level": str(r["level"] or "note"),
            }
            for r in rows
        ]

    def fill_manuscript(self, note_path: str, manuscript: str) -> dict[str, Any]:
        """补写个人手稿（已入库但手稿为空的 B 层笔记）。

        设计文档 §438：手稿为空也可确认入库（软门槛不拦截），
        但条目进入「待补手稿」清单，回顾卡片持续提醒 —— 必须有个补写入口，
        否则软门槛就变成了「永远补不上」的死路。

        md 是唯一真相源：改 frontmatter 的 personal_summary 后重写 md，
        再重索引（notes.personal_summary_empty / digested / FTS 的 manuscript 列）。
        """
        path = Path(note_path)
        if not path.exists():
            resolved = vault_mod.link_target_to_relpath(note_path, self.cfg.vault.path)
            path = Path(resolved)
            if not path.exists():
                raise KeyError("笔记不存在")

        note = vault_mod.read_note(path)
        if note is None:
            raise KeyError("笔记读取失败")

        fm = dict(note.frontmatter)
        text = (manuscript or "").strip()
        fm["personal_summary"] = text
        # 有手稿即视为已消化（与 _write_processed 的 digested 规则一致）
        fm["digested"] = bool(text)
        vault_mod.write_note(path, fm, note.body)

        # 重索引：让 notes.digested / personal_summary_empty 与 FTS 同步
        from app.services.index_service import get_index_service

        get_index_service().reindex_one(path)

        return {
            "ok": True,
            "note_path": path.as_posix(),
            "title": fm.get("title", ""),
            "digested": bool(text),
        }

    def delete_note(self, note_path: str, cascade: bool = True) -> bool:
        """删除一篇笔记。**A/B 层会级联清理 items 与派生物**（v71aa）。

        ## 为什么必须级联（用户 2026-12-01）

        报的现象是三个，根子是同一个：

          1. 「删除怎么就失败了」—— 从右侧知识库树删文件，文件确实没了，
             但 items 里那条记录还是 `reviewed`，任务栏仍显示这条任务，
             状态写着「文件已被删除」。用户看到的是"删了但没删掉"。
          2. 「a 删除完了，关联的 b/c 没变化」—— 删 A 层 md 只删了这一个
             文件，它的 B 层成品、引用成品的 C 层笔记全留着。
          3. 「删除了的文件再导入还是显示已存在」—— 去重查的是 items
             记录 / 索引，记录还在就说已存在，哪怕磁盘上什么都没有。

        ## 语义（沿用用户 2026-11-20 定的 A→B/C 单向关系）

          · 删 **A 层**（01_Inbox）：删 A 层 md + 它的 B 层成品
            + 引用了该成品的 C 层笔记 + items 记录
          · 删 **B 层**（02_Processed）：删这个成品 + 把 items 的
            `processed_path` 清空、状态退回 `raw_ready`（A 层原素材保留）
          · 删 **C 层 / 其它**：只删自己（原创笔记没有上游）

        `cascade=False` 给「只想删这个文件」的场景留后门（目前没有调用方，
        但删档/迁移脚本可能需要）。
        """
        path = self._resolve_in_vault(note_path)
        if path is None:
            # 越界：宁可当成"没这个笔记"，也不能让它去删 vault 外的文件
            return False
        if not path.exists():
            return False
        rel = path.as_posix()  # notes/notes_fts/embeddings 里存的就是绝对路径

        # v71aa：先算出级联清单（**必须在删文件之前**，删完就查不到关联了）
        cascade_info = self._plan_cascade(path) if cascade else {"level": "", "notes": [], "clear_processed": False}

        # 批次 9：先落一份可复原的快照 + 把 md 搬进回收站，再硬删。
        #
        # **顺序不能反**：先删后快照就等于没有回收站（数据已经没了）。
        # 快照失败时不阻断删除（用户点了删就该删掉），但要记日志 ——
        # 静默丢快照的表现是"回收站里少一条"，很难追溯到是哪次删除漏的。
        trash_id = ""
        try:
            from app.core import trash as trash_mod

            payload = trash_mod.snapshot_note(self.db, rel)
            title = str((payload["notes"][0].get("title") if payload["notes"] else "") or "")
            meta = trash_mod.create(
                kind="note",
                title=title or Path(rel).stem,
                payload=payload,
                files=[path],
                extra={"note_path": rel, "level": str((payload["notes"][0].get("level") if payload["notes"] else "") or "")},
            )
            trash_id = str(meta.get("trash_id") or "")
        except Exception:  # noqa: BLE001 - 快照失败不该阻断删除
            import logging

            logging.getLogger(__name__).warning("笔记删除未能存入回收站：%s", rel, exc_info=True)

        def _run(conn: sqlite3.Connection) -> None:
            row = conn.execute(
                "SELECT id FROM notes WHERE note_path = ?", (rel,)
            ).fetchone()
            if row is not None:
                conn.execute("DELETE FROM links WHERE src_note_id = ?", (row["id"],))
                conn.execute("DELETE FROM links WHERE dst_note_id = ?", (row["id"],))
                conn.execute("DELETE FROM note_tags WHERE note_id = ?", (row["id"],))
                conn.execute("DELETE FROM note_partitions WHERE note_id = ?", (row["id"],))
                conn.execute("DELETE FROM notes WHERE id = ?", (row["id"],))
            conn.execute("DELETE FROM notes_fts WHERE note_path = ?", (rel,))
            conn.execute("DELETE FROM embeddings WHERE note_path = ?", (rel,))
            # v73：手动关系边不在 links 表里，之前删笔记不清它们 ——
            # 同名新笔记被索引后，旧关系会挂到无关的新笔记上。
            # graph_edges 的路径可能是绝对或相对 vault，两种形态都清。
            try:
                paths = {rel}
                try:
                    paths.add(Path(rel).resolve().relative_to(self._vault_root()).as_posix())
                except (ValueError, OSError):
                    pass
                for p in paths:
                    conn.execute(
                        "DELETE FROM graph_edges WHERE source_path = ? OR target_path = ?",
                        (p, p),
                    )
            except sqlite3.OperationalError:
                pass  # 老库没有 graph_edges 表

        self.db.write_tx(_run)
        # md 已经被 trash.create 搬走了（快照成功时）；没搬走才用 unlink。
        if not trash_id:
            try:
                path.unlink()
            except OSError:
                return False

        # v71aa：级联清理 items 与派生物。
        #
        # 放在文件删除**之后**执行：`_plan_cascade` 已经在前面算好了清单，
        # 这里只负责落地。顺序这样安排是因为"文件真的没了"比"记录没了"
        # 更重要 —— 如果先清记录再删文件失败，会留下一个既查不到、
        # 又占着磁盘的孤儿文件。
        if cascade:
            try:
                self._apply_cascade(cascade_info)
            except Exception:  # noqa: BLE001 - 级联失败不该让"已删除"变成报错
                import logging

                logging.getLogger(__name__).warning(
                    "级联清理失败：%s", rel, exc_info=True
                )
        return True

    # -- 删除级联（v71aa）--------------------------------------------------
    def _plan_cascade(self, path: Path) -> dict[str, Any]:
        """算出"删这个文件"要连带处理什么。**纯只读**。

        返回：
          · `level`            —— `inbox` / `processed` / `note` / `""`
          · `item_id`         —— 对应的 items 记录 id（0 = 没有）
          · `notes`           —— 要一起删的其它 md（绝对路径 str）
          · `clear_processed` —— 是否要把 items.processed_path 清空
        """
        root = self._vault_root()
        try:
            rel_path = path.resolve().relative_to(root)
        except (ValueError, OSError):
            return {"level": "", "item_id": 0, "notes": [], "clear_processed": False}

        parts = rel_path.parts
        if not parts:
            return {"level": "", "item_id": 0, "notes": [], "clear_processed": False}

        layer_dir = parts[0]
        cfg = self.cfg.vault
        level = ""
        if layer_dir == cfg.inbox_dir:
            level = "inbox"
        elif layer_dir == cfg.processed_dir:
            level = "processed"
        elif layer_dir == cfg.notes_dir:
            level = "note"

        out: dict[str, Any] = {
            "level": level,
            "item_id": 0,
            "notes": [],
            "clear_processed": False,
        }
        if level not in ("inbox", "processed"):
            return out

        abs_posix = path.resolve().as_posix()
        # 找对应条目：A 层按 inbox_path，B 层按 processed_path。
        # 两种都兜不住时再用**文件名**匹配（用户可能手工挪过文件，
        # 数据库里的绝对路径就过期了 —— 那种情况仍然应该级联）。
        col = "inbox_path" if level == "inbox" else "processed_path"
        row = self.db.query_one(
            f"SELECT id, inbox_path, processed_path FROM items WHERE {col} = ?",
            (abs_posix,),
        )
        if row is None:
            row = self.db.query_one(
                f"SELECT id, inbox_path, processed_path FROM items "
                f"WHERE {col} LIKE ? ORDER BY id DESC LIMIT 1",
                (f"%/{path.name}",),
            )
        if row is None:
            return out

        item_id = int(row["id"])
        out["item_id"] = item_id

        if level == "inbox":
            # A→B/C：删它的 B 层成品 + 引用成品的 C 层
            b_path = str(row["processed_path"] or "")
            if b_path and Path(b_path).is_file():
                out["notes"].append(b_path)
                # 复用 items 路由里那套"谁引用了这条 B 层"的查询，
                # 保证删 A 时和从审阅区删 A 走同一份语义。
                try:
                    from app.api.routes.items import _related_files

                    item = self.db.query_one("SELECT * FROM items WHERE id = ?", (item_id,))
                    if item is not None:
                        rel_files = _related_files(dict(item))
                        for c in rel_files.get("citations") or []:
                            p = str(c.get("path") or "")
                            if p and p not in out["notes"]:
                                out["notes"].append(p)
                except Exception:  # noqa: BLE001 - 算不出引用就只删直属成品
                    import logging

                    logging.getLogger(__name__).warning(
                        "算 A 层引用清单失败：item=%s", item_id, exc_info=True
                    )
        else:
            # B 层：只清 items 上的成品指针，A 层原素材保留
            out["clear_processed"] = True

        return out

    def _apply_cascade(self, plan: dict[str, Any]) -> None:
        """执行 `_plan_cascade` 的清单。"""
        level = str(plan.get("level") or "")
        item_id = int(plan.get("item_id") or 0)

        # 1) 先删连带的 md（B 层成品 / 引用它的 C 层）。
        #    **每条独立 try**：一个删不掉不该让其余留下。
        for p in plan.get("notes") or []:
            try:
                pp = Path(str(p))
                if pp.is_file():
                    self.delete_note(pp.as_posix(), cascade=False)
            except Exception:  # noqa: BLE001
                import logging

                logging.getLogger(__name__).warning("级联删除失败：%s", p, exc_info=True)

        if not item_id:
            return

        # 2) 再处理 items 记录
        def _run(conn: sqlite3.Connection) -> None:
            if level == "inbox":
                # A 层没了 = 这条素材彻底不存在，记录必须一起走。
                # 留着它的后果就是"文件已被删除"那 9 行任务，
                # 以及新采集永远被判"已存在"。
                conn.execute("DELETE FROM jobs WHERE item_id = ?", (item_id,))
                conn.execute(
                    "DELETE FROM ai_suggestions WHERE note_path = ?", (f"item:{item_id}",)
                )
                conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            elif level == "processed" and plan.get("clear_processed"):
                # B 层成品没了，但 A 层原素材还在 → 退回"已采集未加工"，
                # 用户可以在加工区重新总结，而不是整条素材消失。
                conn.execute(
                    "UPDATE items SET processed_path = NULL, "
                    "status = CASE WHEN status IN "
                    "('reviewed', 'pending_review', 'ai_failed') "
                    "THEN 'raw_ready' ELSE status END "
                    "WHERE id = ?",
                    (item_id,),
                )

        self.db.write_tx(_run)

    # -- 外部导入 ---------------------------------------------------------
    def import_external(self, content: str, title: str | None = None) -> dict[str, Any]:
        """粘贴 md 或纯文本 → 自动建 C 层笔记并解析已有 [[]]。"""
        content = (content or "").strip()
        if not content:
            raise ValueError("导入内容为空")

        frontmatter: dict[str, Any] = {}
        body = content
        if content.startswith("---"):
            fm, body = vault_mod.parse_frontmatter(content)
            if fm:
                frontmatter = fm

        note_title = (
            (title or "").strip()
            or str(frontmatter.get("title") or "").strip()
            or self._derive_title(body)
        )
        links = vault_mod.parse_wikilinks(body)

        self.cfg.vault.ensure()
        stem = vault_mod.sanitize_filename(
            f"{datetime.now().strftime('%Y-%m-%d')}-{note_title}"
        )
        path = vault_mod.unique_path(self.cfg.vault.dir("notes"), stem, ".md")

        final_tags = [
            normalize_tag(str(t))
            for t in (frontmatter.get("tags") or [])
            if str(t).strip()
        ]
        merged = {
            "title": note_title,
            "type": "note",
            "form": str(frontmatter.get("form") or "fragment"),
            "tags": final_tags,
            "citations": [f"[[{stem}]]" for stem in dict.fromkeys(links)],
            "digested": bool(frontmatter.get("digested", False)),
            "created": vault_mod.now_iso(),
            "imported_from": "external",
        }
        vault_mod.write_note(path, merged, body)
        self._index_note(path, merged, body)
        self._upsert_tags(final_tags)
        return {
            "note_path": path.as_posix(),
            "title": note_title,
            "citations": links,
        }

    @staticmethod
    def _derive_title(body: str) -> str:
        for line in (body or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("#"):
                return line.lstrip("#").strip()[:80] or "未命名"
            return line[:60] or "未命名"
        return "未命名"

    # -- 灵感推荐 ---------------------------------------------------------
    def inspiration(self, title: str, body: str, top_k: int = 5) -> dict[str, Any]:
        """C 层编辑时的"你可能想引用"。"""
        text = f"{title}\n{body[:500]}"
        try:
            from app.services.embedding_service import get_embedding_service

            svc = get_embedding_service()
            if svc.available():
                results = svc.similar_to_text(text, top_k=top_k)
                return {"results": results, "available": True}
        except Exception:
            pass
        return {"results": [], "available": False}

    # -- 归档 -------------------------------------------------------------
    def archive(self, note_path: str) -> dict[str, Any]:
        """手动归档：移入 99_Archive/（保留引用有效性）。"""
        path = Path(note_path)
        if not path.exists():
            raise KeyError("笔记不存在")
        rel = path.as_posix()

        # 引用该笔记的路径需要跟着更新
        self.cfg.vault.ensure()
        target_dir = self.cfg.vault.dir("archive")
        target = target_dir / path.name
        if target.exists():
            target = vault_mod.unique_path(target_dir, path.stem, ".md")

        # 归档：archived=1 在下面才落库，此刻刷新 links 会把归档笔记又索引回去
        self._rewrite_links(rel, target.as_posix(), refresh=False, tables=False)

        path.rename(target)
        new_rel = target.as_posix()

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE notes SET note_path = ?, archived = 1 WHERE note_path = ?",
                (new_rel, rel),
            )
            conn.execute(
                "UPDATE notes_fts SET note_path = ? WHERE note_path = ?", (new_rel, rel)
            )

        self.db.write_tx(_run)
        return {"ok": True, "note_path": new_rel}

    def _rewrite_links(self, old_path: str, new_path: str, *, refresh: bool = True, tables: bool = True) -> None:
        """把 vault 内指向旧路径的 [[...]] 链接改写为新路径。

        v71ac 批次 2：改成 relink 原语的**薄包装**，不再自己 str.replace。
        旧实现只覆盖 `[[旧stem]]` 与完整路径替换，别名/锚点/Markdown 链接
        全部漏掉，而且改完不重建 links 表。两个调用点（归档、分区搬家）
        因此自动升级，不再有两套实现并存。
        """
        from app.services import relink_service as rs

        root = Path(self.cfg.vault.path)
        # 这些调用点在磁盘改名**之前**执行，capture 拿到的正是旧快照
        cap = rs.capture(root)
        result = rs.relink_with_capture(
            cap,
            [rs.PathChange(str(old_path), str(new_path))],
            refresh=refresh,
            tables=tables,
        )
        if result.errors:
            import logging

            logging.getLogger(__name__).warning("重链失败：%s", result.errors)

    # -- 索引 -------------------------------------------------------------
    def _upsert_tags(self, tags: list[str]) -> None:
        if not tags:
            return

        def _run(conn: sqlite3.Connection) -> None:
            for name in tags:
                conn.execute(
                    "INSERT INTO tags(name, source) VALUES(?, 'manual') "
                    "ON CONFLICT(name) DO NOTHING",
                    (name,),
                )

        self.db.write(_run)

    def _upsert_partitions(self, partitions: list[str]) -> None:
        """分区也要先入词表，否则 note_partitions 关联写不进去。

        分区是树（同名可存在于不同父级），所以走 partition_service 按路径去重。
        """
        if not partitions:
            return
        from app.services.partition_service import get_partition_service

        svc = get_partition_service()
        for name in partitions:
            try:
                svc.ensure_by_name(name)
            except ValueError:
                continue

    def _index_note(
        self, path: Path, frontmatter: dict[str, Any], body: str
    ) -> None:
        """写 notes / notes_fts / note_tags / links(kind=citation)。"""
        from app.core import fts as fts_mod

        rel = path.as_posix()
        title = str(frontmatter.get("title") or path.stem)
        tags = [str(t) for t in (frontmatter.get("tags") or [])]
        partitions = [str(p) for p in (frontmatter.get("partitions") or [])]
        citations = vault_mod.parse_wikilinks(str(frontmatter.get("citations") or ""))
        if not citations:
            citations = vault_mod.parse_wikilinks(body)
        digested = bool(frontmatter.get("digested"))

        tags_text = " ".join(tags)
        columns = fts_mod.build_columns(
            title=title, body=body, tags=tags_text
        )
        snippet_src = fts_mod.build_snippet_src(
            title=title, body=body, tags=tags_text
        )

        # 解析引用目标 → 目标笔记路径
        # 用 LinkResolver（一次性建索引）而不是逐条扫 vault——
        # 逐条扫在笔记多时是 O(n²)。
        resolver = LinkResolver(self.cfg.vault.path).build()
        targets: list[str] = []
        for target in citations:
            resolved = resolver.resolve(target)
            if resolved and resolved not in targets:
                targets.append(resolved)

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO notes(note_path, level, title, form, "
                "personal_summary_empty, digested, archived, created_at) "
                "VALUES(?, 'note', ?, ?, 1, ?, 0, ?) "
                "ON CONFLICT(note_path) DO UPDATE SET title=excluded.title, "
                "form=excluded.form, digested=excluded.digested",
                (
                    rel,
                    title,
                    str(frontmatter.get("form") or ""),
                    1 if digested else 0,
                    str(frontmatter.get("created") or vault_mod.now_iso()),
                ),
            )
            conn.execute("DELETE FROM notes_fts WHERE note_path = ?", (rel,))
            conn.execute(
                "INSERT INTO notes_fts(title, summary, manuscript, body, tags, level, "
                "note_path, snippet_src) VALUES(?,?,?,?,?,?,?,?)",
                (
                    columns["title"],
                    columns["summary"],
                    columns["manuscript"],
                    columns["body"],
                    columns["tags"],
                    "note",
                    rel,
                    snippet_src,
                ),
            )
            row = conn.execute(
                "SELECT id FROM notes WHERE note_path = ?", (rel,)
            ).fetchone()
            if row is None:
                return
            note_id = row["id"]
            conn.execute("DELETE FROM note_tags WHERE note_id = ?", (note_id,))
            for tag in tags:
                trow = conn.execute(
                    "SELECT id FROM tags WHERE name = ?", (tag,)
                ).fetchone()
                if trow is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO note_tags(note_id, tag_id) VALUES(?,?)",
                        (note_id, trow["id"]),
                    )
            # note_partitions —— 不写的话「按分区搜索」对 C 层笔记永远命中 0 条
            conn.execute(
                "DELETE FROM note_partitions WHERE note_id = ?", (note_id,)
            )
            for part in partitions or []:
                prow = conn.execute(
                    "SELECT id FROM partitions WHERE name = ?", (part,)
                ).fetchone()
                if prow is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO note_partitions(note_id, partition_id) "
                        "VALUES(?,?)",
                        (note_id, prow["id"]),
                    )
            # citations → links(kind=citation)
            conn.execute(
                "DELETE FROM links WHERE src_note_id = ? AND kind = 'citation'",
                (note_id,),
            )
            for target in targets:
                trow = conn.execute(
                    "SELECT id FROM notes WHERE note_path = ?", (target,)
                ).fetchone()
                if trow is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO links(src_note_id, dst_note_id, kind) "
                        "VALUES(?,?,'citation')",
                        (note_id, trow["id"]),
                    )

        self.db.write_tx(_run)

        # 对齐 Obsidian：本篇保存后重建链接图，让**别人指向本篇**的
        # 悬挂引用（目标先前不存在）立刻变成可查的反向链接。
        from app.services.index_service import get_index_service

        get_index_service().refresh_links()


_notes: NotesService | None = None


def get_notes_service() -> NotesService:
    global _notes
    if _notes is None:
        _notes = NotesService()
    return _notes
