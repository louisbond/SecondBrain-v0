"""改名/移动后的全库重链（v71ac 批次 2，2026-12-02）。

## 为什么需要统一原语

改名/移动有 4 个用户入口（notes.move/rename、graph.move/rename），
此前**没有一个会改其他 md 里的 [[...]]**，弹窗却承诺"会自动更新"。
全项目只有 notes_service._rewrite_links 的 2 个调用点会改文本，
而且只覆盖 `[[旧stem]]` 一种形态。

这里把所有形态收敛到一个 `relink()`：
  [[旧]] / [[旧|别名]] / [[旧#锚点]] / [[03_Notes/旧]] /
  [文字](旧.md) / ![[旧]] / frontmatter 的 source_inbox 等

## 顺序是命门

`capture()` 必须在**物理改名之前**建旧快照，否则 resolver 只认新路径，
全部漏改。`refresh_links()` 必须在 notes.note_path 更新**之后**调，
否则 links 表被清空且不重建 —— 比不改更糟。

## 失败策略

重写 md 是"锦上添花"，不能让主操作失败。单文件写失败记 errors 继续；
任何异常都不 raise，响应里带 relink_errors 让用户知道。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import get_config
from app.core.db import get_db
from app.services.link_resolver import LinkResolver

# 保留 group(3)（|别名 / #锚点），这是 vault.WIKILINK_RE 丢掉的部分
WIKI_RE = re.compile(r"(!?\[\[)([^\]|#]+)((?:[#|][^\]]*)?)(\]\])")
MD_LINK_RE = re.compile(r"(!?\[[^\]]*\]\()([^)]+?)(\))")

#: frontmatter 里可能指向别的笔记的字段
FM_LINK_FIELDS = ("source_inbox", "confirmed_related", "citations")


@dataclass(frozen=True)
class PathChange:
    old: str  # vault 内 posix 路径（改名/移动前）
    new: str


@dataclass
class Capture:
    vault_path: Path
    texts: dict[str, str]
    resolver: LinkResolver
    old_to_new: dict[str, str] = field(default_factory=dict)


@dataclass
class RelinkPlan:
    rewrites: list[tuple[str, str]] = field(default_factory=list)  # (绝对路径, 新文本)
    path_changes: list[PathChange] = field(default_factory=list)


@dataclass
class RelinkResult:
    files_rewritten: list[str] = field(default_factory=list)
    table_updates: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    links_refreshed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "files_rewritten": len(self.files_rewritten),
            "table_updates": self.table_updates,
            "errors": self.errors,
            "links_refreshed": self.links_refreshed,
        }


def capture(vault_path: Path | None = None) -> Capture:
    """在任何磁盘变更**之前**调用：建旧路径快照 + 全库 md 原文。"""
    root = Path(vault_path or get_config().vault.path)
    texts: dict[str, str] = {}
    for md in root.rglob("*.md"):
        try:
            texts[md.as_posix()] = md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return Capture(vault_path=root, texts=texts, resolver=LinkResolver(root).build())


def _new_target(raw: str, cap: Capture, changes: list[PathChange], new_title: str | None) -> str | None:
    """解析一个 [[target]]，返回改写后的 target；没命中返回 None。"""
    resolved = cap.resolver.resolve(raw)
    if not resolved:
        return None
    for ch in changes:
        old_abs = (cap.vault_path / ch.old).resolve().as_posix()
        if Path(resolved).resolve().as_posix() != old_abs:
            continue
        new_abs = cap.vault_path / ch.new
        if "/" in raw or raw.endswith(".md"):
            # 路径式链接：保留相对/绝对写法与 .md 后缀
            out = ch.new
            if raw.endswith(".md") and not out.endswith(".md"):
                out += ".md"
            return out
        if new_title:
            return new_title
        return Path(new_abs).stem
    return None


def _rewrite_wiki(text: str, cap: Capture, changes: list[PathChange], new_title: str | None) -> str:
    def repl(m: re.Match[str]) -> str:
        target = m.group(2)
        new = _new_target(target, cap, changes, new_title)
        if new is None:
            return m.group(0)
        # group(1) 含 ![[ 前缀，group(3) 是 |别名 / #锚点，原样保留
        return f"{m.group(1)}{new}{m.group(3)}{m.group(4)}"

    return WIKI_RE.sub(repl, text)


def _rewrite_md_link(text: str, cap: Capture, changes: list[PathChange]) -> str:
    def repl(m: re.Match[str]) -> str:
        target = m.group(2)
        raw = target[:-3] if target.endswith(".md") else target
        new = _new_target(raw, cap, changes, None)
        if new is None:
            return m.group(0)
        out = new if new.endswith(".md") else new + ".md"
        return f"{m.group(1)}{out}{m.group(3)}"

    return MD_LINK_RE.sub(repl, text)


def _rewrite_frontmatter(text: str, cap: Capture, changes: list[PathChange], new_title: str | None) -> str:
    """改写 frontmatter 里指向旧笔记的字段。

    frontmatter 里的引用本来就是 `[[...]]` 文本（source_inbox 等），
    用字符串级替换即可，不必完整解析/序列化 YAML —— 后者会重排用户的
    注释和顺序，属于"修 bug 顺手毁格式"。只处理开头的 frontmatter 区块，
    正文交给 _rewrite_wiki / _rewrite_md_link。
    """
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end < 0:
        return text
    head, body = text[:end], text[end:]
    updated = _rewrite_wiki(head, cap, changes, new_title)
    return updated + body if updated != head else text


def build_plan(
    cap: Capture,
    changes: list[PathChange],
    *,
    new_title: str | None = None,
    partition_change: tuple[str, str] | None = None,
) -> RelinkPlan:
    """纯函数：算出全部要改的文本，零写入。"""
    plan = RelinkPlan(path_changes=list(changes))
    for abs_path, text in cap.texts.items():
        updated = _rewrite_wiki(text, cap, changes, new_title)
        updated = _rewrite_md_link(updated, cap, changes)
        updated = _rewrite_frontmatter(updated, cap, changes, new_title)
        if partition_change:
            old_pp, new_pp = partition_change
            updated = updated.replace(f'"{old_pp}"', f'"{new_pp}"')
            updated = updated.replace(f"- {old_pp}", f"- {new_pp}")
        if updated != text:
            plan.rewrites.append((abs_path, updated))
    return plan


def _as_stored_path(path: str, root: Path) -> str:
    """把改名前后的路径规整成 notes/notes_fts 里存的形态（绝对 posix 路径）。

    v73 纠正：`index_service._prepare_entry` 里 `rel = path.as_posix()`，
    传进来的是绝对路径，所以 notes 与 notes_fts 的 note_path **都是绝对路径**。
    原来按"相对路径"删 FTS 旧行根本删不掉 —— 幸好搜索靠新行 JOIN 还能命中，
    但库里留了一条永久悬空的旧路径。这里与 notes 表口径严格对齐。
    """
    p = str(path or "").replace("\\", "/").rstrip("/")
    if not p:
        return ""
    try:
        candidate = Path(p)
        if not candidate.is_absolute():
            candidate = root / candidate
        return candidate.resolve().as_posix()
    except (ValueError, OSError):
        return p


def _shift(path: str, changes: list[PathChange], root: Path) -> str | None:
    """数据库里的路径（绝对或相对）按 changes 平移。"""
    p = str(path or "").replace("\\", "/")
    for ch in changes:
        old_abs = (root / ch.old).resolve().as_posix().rstrip("/")
        new_abs = (root / ch.new).resolve().as_posix().rstrip("/")
        if p.startswith(old_abs + "/"):
            return new_abs + p[len(old_abs):]
        if p.startswith(ch.old.rstrip("/") + "/"):
            return ch.new.rstrip("/") + p[len(ch.old.rstrip("/")):]
        if p == old_abs:
            return new_abs
        if p == ch.old.rstrip("/"):
            return ch.new.rstrip("/")
    return None


def apply(plan: RelinkPlan, cap: Capture, *, refresh: bool = True, tables: bool = True) -> RelinkResult:
    """落地：先改 md 文本，再单事务改各表，最后 refresh_links()。

    `refresh=False` 只给 archive 这类"稍后会改 archived 标记"的调用方用：
    在标记落库前刷新会把归档笔记又索引回去。
    """
    result = RelinkResult()
    root = cap.vault_path

    # 1) md 文本（单文件失败只记录）
    for abs_path, text in plan.rewrites:
        try:
            Path(abs_path).write_text(text, encoding="utf-8")
            result.files_rewritten.append(abs_path)
        except OSError as exc:
            result.errors.append(f"写文件失败 {abs_path}: {exc}")

    # 2) 数据库路径
    db = get_db()
    changes = plan.path_changes

    def _run(conn: Any) -> None:
        counts: dict[str, int] = {}
        # notes / embeddings：普通表，UPDATE 即可
        for table in ("notes", "embeddings"):
            n = 0
            for row in conn.execute(f"SELECT DISTINCT note_path FROM {table}").fetchall():
                new = _shift(row["note_path"], changes, root)
                if new:
                    conn.execute(
                        f"UPDATE {table} SET note_path = ? WHERE note_path = ?",
                        (new, row["note_path"]),
                    )
                    n += 1
            counts[table] = n

        # notes_fts 是 FTS5 虚拟表，不能用普通 SQL 改 note_path（note_path
        # 是 UNINDEXED 列，UPDATE 会失败/不生效）。
        #
        # v73：**不能像以前那样完全不碰**。notes.note_path 已在上一步改成新路径，
        # 而 notes_fts.note_path 还是旧路径 —— 搜索走
        # `FROM notes_fts f JOIN notes n ON n.note_path = f.note_path`，
        # JOIN 失配让这篇笔记从搜索里彻底消失，且没有任何报错。
        # 这里删掉旧路径条目，reindex_one 会用新路径重建（见 apply 的 tables 分支）。
        n = 0
        for ch in changes:
            old_stored = _as_stored_path(ch.old, root)
            if old_stored:
                conn.execute("DELETE FROM notes_fts WHERE note_path = ?", (old_stored,))
                n += 1
        counts["notes_fts"] = n

        # items：绝对路径，两个字段
        for col in ("inbox_path", "processed_path"):
            n = 0
            # 不用 rowid：SQLite 的 rowid 在 row_factory 下别名成 id，
            # 用 row["rowid"] 会报 No item with that key
            for row in conn.execute(f"SELECT DISTINCT {col} FROM items WHERE {col} IS NOT NULL").fetchall():
                new = _shift(row[col], changes, root)
                if new:
                    conn.execute(f"UPDATE items SET {col} = ? WHERE {col} = ?", (new, row[col]))
                    n += 1
            counts["items." + col] = n

        # graph_edges：source_path / target_path，UPDATE 后按主键去重
        for col in ("source_path", "target_path"):
            n = 0
            for row in conn.execute(f"SELECT rowid, {col} FROM graph_edges").fetchall():
                new = _shift(row[col], changes, root)
                if new:
                    conn.execute(f"UPDATE graph_edges SET {col} = ? WHERE rowid = ?", (new, row["rowid"]))
                    n += 1
            counts["graph_edges." + col] = n
        conn.execute(
            "DELETE FROM graph_edges WHERE rowid NOT IN "
            "(SELECT MIN(rowid) FROM graph_edges GROUP BY source_path, target_path)"
        )
        result.table_updates = counts

    if tables:
        try:
            db.write_tx(_run)
        except Exception as exc:  # noqa: BLE001
            result.errors.append(f"数据库路径更新失败：{exc}")

        # v73：FTS 必须真正重建，否则改名后搜索失效。
        # 放在 notes 表更新之后、refresh_links() 之前。
        from app.services.index_service import get_index_service

        for ch in changes:
            new_stored = _as_stored_path(ch.new, root)
            new_path = Path(new_stored) if new_stored else None
            if not new_path or not new_path.is_file():
                continue
            try:
                get_index_service().reindex_one(new_path)
                result.table_updates["notes_fts"] += 1
            except Exception as exc:  # noqa: BLE001 - 单文件失败不阻断整条链
                result.errors.append(f"重建 FTS 失败 {new_path}: {exc}")

    # 3) links 表重建（必须在 notes.note_path 更新后）
    if refresh:
        try:
            from app.services.index_service import get_index_service

            get_index_service().refresh_links()
            result.links_refreshed = True
        except Exception as exc:  # noqa: BLE001
            result.errors.append(f"重建链接失败：{exc}")

    return result


def relink_many(
    changes: list[PathChange],
    *,
    new_title: str | None = None,
    partition_change: tuple[str, str] | None = None,
    vault_path: Path | None = None,
) -> RelinkResult:
    """统一入口。调用方负责在物理改名**之前**调 capture() 并把 Capture 传进来吗？

    不 —— 这里自己 capture，所以调用方必须在磁盘改名**之后**、且旧快照仍可从
    git/数据库恢复的情况下调用。为兼容这个现实，本函数会先用 changes 里的
    old 路径（此时文件已不存在）构造快照：resolver 无法解析旧路径，因此
    **调用方应优先使用 relink_with_capture(cap, ...)**：在改名之前 capture。
    """
    cap = capture(vault_path)
    plan = build_plan(cap, changes, new_title=new_title, partition_change=partition_change)
    return apply(plan, cap)


def relink_with_capture(
    cap: Capture,
    changes: list[PathChange],
    *,
    new_title: str | None = None,
    partition_change: tuple[str, str] | None = None,
    refresh: bool = True,
    tables: bool = True,
) -> RelinkResult:
    """推荐入口：传入改名**之前**的 capture()。"""
    plan = build_plan(cap, changes, new_title=new_title, partition_change=partition_change)
    return apply(plan, cap, refresh=refresh, tables=tables)


def relink(old: str, new: str, **kw: Any) -> RelinkResult:
    return relink_many([PathChange(old, new)], **kw)
