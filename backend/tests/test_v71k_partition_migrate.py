"""v71k：历史 md 按分区迁移到子目录（`scripts/migrate_partition_dirs.py`）。

## 为什么这个脚本必须有测试

它会**移动用户的真实文件**。写错一条路径拼接，用户几年的笔记就错位了；
写错一条 UPDATE，界面上看到的路径和磁盘上的文件就对不上
（而这类问题**不会报错** —— 用户只会发现"搜索搜得到、双击打不开"）。

所以这里用一个完整的小 vault 跑全流程，逐条验证：
- 有分区的搬、无分区的不动；
- 搬完 4 张表的路径都改了（漏一张就会出现上面那种"不报错的错位"）；
- wiki 链接跟着改（不改就是死链）；
- dry-run 真的一个文件都不动。
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import pytest

from app.core import vault as vault_mod

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate_partition_dirs.py"


_MODULE_NAME = "sb_migrate_partition_dirs"


def _load_script_module():
    """把脚本按模块加载（它不在包内，不能直接 import）。

    **必须先把模块塞进 `sys.modules` 再 exec**：脚本里用了 `@dataclass`，
    而 dataclasses 解析 `from __future__ import annotations` 留下的字符串
    注解时要回查 `sys.modules[cls.__module__]`。不注册就拿到 None →
    `AttributeError: 'NoneType' object has no attribute '__dict__'`。
    这是加载独立脚本时最常见的坑，报错信息完全看不出根因。
    """
    import importlib.util
    import sys

    if _MODULE_NAME in sys.modules:
        return sys.modules[_MODULE_NAME]
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    for sub in ("01_Inbox", "02_Processed", "03_Notes", "99_Archive", "_reports"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _write_note(root: Path, rel: str, partitions: list[str], body: str = "正文") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    vault_mod.write_note(
        path,
        {
            "title": path.stem,
            "type": "note" if "03_Notes" in rel else "processed",
            "partitions": partitions,
        },
        body,
    )
    return path


def _make_db(tmp_path: Path, notes: list[tuple[str, str]]) -> Path:
    """建一个只含本项目相关表的最小库（不用跑全量迁移）。"""
    db_path = tmp_path / "secondbrain.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE notes (id INTEGER PRIMARY KEY, note_path TEXT UNIQUE, title TEXT, level TEXT);
        CREATE TABLE notes_fts (note_path TEXT, title TEXT);
        CREATE TABLE embeddings (note_path TEXT PRIMARY KEY, vector BLOB, model TEXT, updated_at TEXT);
        CREATE TABLE items (id INTEGER PRIMARY KEY, inbox_path TEXT, processed_path TEXT);
        """
    )
    for i, (note_path, title) in enumerate(notes, start=1):
        conn.execute(
            "INSERT INTO notes(id, note_path, title, level) VALUES(?,?,'note','note')",
            (i, note_path),
        )
        conn.execute("INSERT INTO notes_fts(note_path, title) VALUES(?,?)", (note_path, title))
        conn.execute(
            "INSERT INTO embeddings(note_path, vector, model, updated_at) VALUES(?,?,?,?)",
            (note_path, b"\x00" * 4, "test", "2026-11-29T00:00:00"),
        )
    conn.commit()
    conn.close()
    return db_path


def test_plan_only_picks_files_with_partition(vault: Path):
    mod = _load_script_module()
    with_p = _write_note(vault, "02_Processed/a.md", ["知识管理/方法论"])
    without_p = _write_note(vault, "02_Processed/b.md", [])

    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    assert [m.src for m in plan.moves] == [with_p]
    assert plan.moves[0].dst == vault / "02_Processed" / "知识管理" / "方法论" / "a.md"
    assert without_p in plan.skipped_no_partition


def test_plan_skips_files_already_in_place(vault: Path):
    """已经在正确目录里的文件不能被重复搬（会无限套娃 `速度/速度/`）。"""
    mod = _load_script_module()
    _write_note(vault, "03_Notes/速度/a.md", ["速度"])
    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    assert plan.moves == []


def test_plan_does_not_touch_inbox_or_reports(vault: Path):
    """A 层原文与 _reports 不在迁移范围。

    A 层是"采集原文、还没分类"的地方，那时还没有分区；
    把它按分区搬走会让"回查原文"的相对引用全断。
    """
    mod = _load_script_module()
    _write_note(vault, "01_Inbox/x.md", ["速度"])
    _write_note(vault, "_reports/y.md", ["速度"])
    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    assert plan.moves == []


def test_apply_moves_file_and_updates_all_tables(vault: Path, tmp_path: Path):
    mod = _load_script_module()
    src = _write_note(vault, "03_Notes/a.md", ["速度"])
    old_abs = src.as_posix()
    db_path = _make_db(tmp_path, [(old_abs, "a")])

    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    stats = mod.apply_plan(plan, vault, db_path)

    new_abs = (vault / "03_Notes" / "速度" / "a.md").as_posix()
    assert stats["moved"] == 1
    assert not src.exists()
    assert Path(new_abs).exists()

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT note_path FROM notes").fetchall() == [(new_abs,)]
        assert conn.execute("SELECT note_path FROM notes_fts").fetchall() == [(new_abs,)]
        assert conn.execute("SELECT note_path FROM embeddings").fetchall() == [(new_abs,)]
    finally:
        conn.close()


def test_apply_updates_items_processed_path(vault: Path, tmp_path: Path):
    """`items.processed_path` 也要改。

    漏改这条的后果：详情页「打开产物」按钮指向一个不存在的文件，
    而搜索结果（读 notes 表）是好的 —— 用户看到的是"有时能打开有时不能"。
    """
    mod = _load_script_module()
    src = _write_note(vault, "02_Processed/b.md", ["速度"])
    old_abs = src.as_posix()
    db_path = _make_db(tmp_path, [(old_abs, "b")])
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO items(id, inbox_path, processed_path) VALUES(1,'',?)", (old_abs,))
    conn.commit()
    conn.close()

    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    mod.apply_plan(plan, vault, db_path)

    new_abs = (vault / "02_Processed" / "速度" / "b.md").as_posix()
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT processed_path FROM items WHERE id=1").fetchone()
        assert row[0] == new_abs
    finally:
        conn.close()


def test_apply_rewrites_wikilinks(vault: Path, tmp_path: Path):
    """搬完不能留下死链。

    Obsidian 的 `[[03_Notes/xxx]]` 是**按路径**解析的，文件搬走而链接不改，
    用户点开就是空文档（而且新建出一个同名空文件）。
    """
    mod = _load_script_module()
    target = _write_note(vault, "03_Notes/target.md", ["速度"])
    referrer = _write_note(
        vault,
        "03_Notes/referrer.md",
        [],
        body="参见 [[03_Notes/target]] 这篇。",
    )
    db_path = _make_db(tmp_path, [(target.as_posix(), "target")])

    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    stats = mod.apply_plan(plan, vault, db_path)

    assert stats["link_fixes"] >= 1
    text = referrer.read_text(encoding="utf-8")
    assert "[[03_Notes/速度/target]]" in text
    assert "[[03_Notes/target]]" not in text


def test_apply_never_overwrites_existing_file(vault: Path, tmp_path: Path):
    """目标已有同名文件时生成新名，绝不覆盖（覆盖 = 直接丢用户内容）。"""
    mod = _load_script_module()
    src = _write_note(vault, "03_Notes/a.md", ["速度"], body="要搬的")
    occupied = vault / "03_Notes" / "速度" / "a.md"
    occupied.parent.mkdir(parents=True, exist_ok=True)
    occupied.write_text("已存在的", encoding="utf-8")
    db_path = _make_db(tmp_path, [(src.as_posix(), "a")])

    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    assert plan.conflicts, "同名冲突没被识别出来"
    mod.apply_plan(plan, vault, db_path)

    assert occupied.read_text(encoding="utf-8") == "已存在的"
    siblings = sorted(p.name for p in (vault / "03_Notes" / "速度").iterdir())
    assert len(siblings) == 2, f"搬过来的文件没改名，现在是 {siblings}"


def test_dry_run_does_not_touch_disk(vault: Path, tmp_path: Path):
    """dry-run 必须一个字节都不改 —— 用户会先试跑再决定。"""
    mod = _load_script_module()
    src = _write_note(vault, "03_Notes/a.md", ["速度"])
    before = src.read_text(encoding="utf-8")

    plan = mod.build_plan(vault, "02_Processed", "03_Notes")
    assert len(plan.moves) == 1
    # dry-run 就是"只调 build_plan + print_plan"，不调 apply_plan
    assert src.exists()
    assert src.read_text(encoding="utf-8") == before
    assert not (vault / "03_Notes" / "速度").exists()


def test_backup_db_uses_vacuum_into(tmp_path: Path):
    """备份数据库必须用 `VACUUM INTO`。

    直接 `shutil.copy2` 在 WAL 模式下会漏掉 `-wal` 里还没 checkpoint 的
    已提交事务 —— 备份出来的"旧版本"看起来正常，但丢了最新的数据，
    而恢复的时候才发现。这是 SQLite 官方文档明确警告的做法。
    """
    mod = _load_script_module()
    db_path = tmp_path / "src.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t(x INTEGER)")
    conn.execute("INSERT INTO t VALUES (42)")
    conn.commit()
    conn.close()

    target = tmp_path / "backup" / "copy.db"
    assert mod.backup_db(db_path, target) is True

    check = sqlite3.connect(target)
    try:
        assert check.execute("SELECT x FROM t").fetchall() == [(42,)]
    finally:
        check.close()
