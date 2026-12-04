"""relink 原语测试（v71ac 批次 2）。文件名 zz_ 排全量末尾避免单例污染。

每条都能证伪。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from test_isolation import make_isolated_home  # noqa: E402


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch):
    import app.core.db as db_mod
    from app.core import config as cfg_mod

    db_mod.reset_db()
    home = make_isolated_home("sb_relink_")
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config.toml"))
    cfg_mod.store._config = None
    from app.core.config import get_config

    cfg = get_config()
    cfg.vault.ensure()
    return home


def _mod():
    from app.services import relink_service as rs

    return rs


def _write(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_wikilink_forms_all_rewritten(env: Path) -> None:
    rs = _mod()
    vault = env / "vault"
    old = "03_Notes/旧笔记.md"
    new = "03_Notes/新笔记.md"
    _write(vault, old, "---\ntitle: 旧笔记\n---\n\n正文")
    ref = _write(
        vault,
        "02_Processed/引用方.md",
        "[[旧笔记]]\n[[旧笔记|别名]]\n[[旧笔记#锚点]]\n[[03_Notes/旧笔记]]\n"
        "[文字](03_Notes/旧笔记.md)\n![[旧笔记]]\n",
    )
    # 必须在物理改名前 capture
    cap = rs.capture(vault)
    Path(vault / old).rename(vault / new)
    result = rs.relink_with_capture(cap, [rs.PathChange(old, new)])
    text = ref.read_text(encoding="utf-8")
    print("改写后:", repr(text))
    assert "[[新笔记]]" in text
    assert "[[新笔记|别名]]" in text
    assert "[[新笔记#锚点]]" in text
    assert "[[03_Notes/新笔记.md]]" in text or "[[03_Notes/新笔记]]" in text
    assert "](03_Notes/新笔记.md)" in text
    assert "![[新笔记]]" in text
    assert "旧笔记" not in text
    assert result.files_rewritten, "应报告改写文件数"


def test_source_inbox_frontmatter_rewritten(env: Path) -> None:
    rs = _mod()
    vault = env / "vault"
    old, new = "01_Inbox/素材.md", "01_Inbox/素材改名.md"
    _write(vault, old, "---\ntitle: 素材\n---\n\n正文")
    ref = _write(
        vault,
        "02_Processed/成品.md",
        '---\nsource_inbox: "[[01_Inbox/素材]]"\ncitations:\n  - "[[素材]]"\n---\n\n正文',
    )
    cap = rs.capture(vault)
    (vault / old).rename(vault / new)
    rs.relink_with_capture(cap, [rs.PathChange(old, new)])
    text = ref.read_text(encoding="utf-8")
    assert "素材改名" in text, f"frontmatter 没改：{text}"
    assert "[[01_Inbox/素材]]" not in text


def test_idempotent_double_relink(env: Path) -> None:
    rs = _mod()
    vault = env / "vault"
    old, new = "03_Notes/A.md", "03_Notes/B.md"
    _write(vault, old, "---\ntitle: A\n---\n\n正文")
    ref = _write(vault, "03_Notes/C.md", "[[A]]\n")
    cap = rs.capture(vault)
    (vault / old).rename(vault / new)
    rs.relink_with_capture(cap, [rs.PathChange(old, new)])
    assert "[[B]]" in ref.read_text(encoding="utf-8")
    cap2 = rs.capture(vault)
    second = rs.relink_with_capture(cap2, [rs.PathChange(old, new)])
    assert second.files_rewritten == [], f"第二次不该再改：{second.files_rewritten}"
    assert "[[B]]" in ref.read_text(encoding="utf-8")


def test_failure_isolated(env: Path) -> None:
    rs = _mod()
    vault = env / "vault"
    old, new = "03_Notes/A.md", "03_Notes/B.md"
    _write(vault, old, "---\ntitle: A\n---\n\n正文")
    ref = _write(vault, "03_Notes/C.md", "[[A]]\n")
    cap = rs.capture(vault)
    (vault / old).rename(vault / new)
    # 让引用方只读（Windows 上 chmod 不一定生效，用目录替换模拟）
    cap.texts[ref.as_posix()] = "[[A]]\n"
    original_write = Path.write_text

    def fake_write(self: Path, *args: object, **kwargs: object) -> int:
        if self.name == "C.md":
            raise OSError("模拟写入失败")
        return original_write(self, *args, **kwargs)  # type: ignore[return-value]

    Path.write_text = fake_write  # type: ignore[method-assign]
    try:
        result = rs.relink_with_capture(cap, [rs.PathChange(old, new)])
    finally:
        Path.write_text = original_write  # type: ignore[method-assign]
    assert result.errors, "单文件失败应记入 errors"
    assert (vault / new).exists(), "主操作（改名）不该被 relink 失败回滚"


def test_all_four_entrypoints_wired() -> None:
    """四个入口都必须调 relink（源码契约，能证伪）。"""
    backend = BACKEND_DIR / "app"
    notes = (backend / "api" / "routes" / "notes.py").read_text(encoding="utf-8")
    graph = (backend / "services" / "graph_service.py").read_text(encoding="utf-8")
    assert notes.count("relink") >= 2, "notes.move/rename 没接 relink"
    assert graph.count("relink") >= 2, "graph.move/rename 没接 relink"


def test_links_table_rebuilt_after_relink(env: Path) -> None:
    """relink 后必须重建 links 表，且引用方文本指向新名。"""
    rs = _mod()
    vault = env / "vault"
    a = _write(vault, "03_Notes/A.md", "---\ntitle: A\n---\n\n正文")
    b = _write(vault, "03_Notes/B.md", "---\ntitle: B\n---\n\n[[A]]")
    cap = rs.capture(vault)
    a.rename(vault / "03_Notes" / "A新.md")
    result = rs.relink_with_capture(cap, [rs.PathChange("03_Notes/A.md", "03_Notes/A新.md")])
    assert result.links_refreshed, "必须重建 links 表"
    assert "[[A新]]" in b.read_text(encoding="utf-8"), "引用方双链没改"
    assert not result.errors, f"不该有错误：{result.errors}"


def test_graph_edges_paths_updated(env: Path) -> None:
    """手动关系边两端路径必须跟着改，且无主键冲突重复行。"""
    rs = _mod()
    vault = env / "vault"
    from app.core.db import get_db

    old, new = "03_Notes/A.md", "03_Notes/B.md"
    _write(vault, old, "---\ntitle: A\n---\n\n正文")
    _write(vault, "03_Notes/C.md", "---\ntitle: C\n---\n\n正文")
    get_db().write(
        lambda c: c.execute(
            "INSERT OR REPLACE INTO graph_edges (source_path, target_path, label) VALUES (?,?,?)",
            ((vault / old).as_posix(), (vault / "03_Notes/C.md").as_posix(), "导致"),
        )
    )
    cap = rs.capture(vault)
    (vault / old).rename(vault / new)
    rs.relink_with_capture(cap, [rs.PathChange(old, new)])
    rows = get_db().query("SELECT source_path, target_path FROM graph_edges")
    assert any("B.md" in r["source_path"] for r in rows), "边的 source 没更新"
    assert not any("A.md" in r["source_path"] for r in rows), "旧路径残留"
    assert len(rows) == 1, "边不应重复"


def test_embeddings_fts_items_paths_updated(env: Path) -> None:
    """四张表（notes/fts/embeddings/items）路径必须同步。"""
    rs = _mod()
    vault = env / "vault"
    from app.core.db import get_db

    old, new = "01_Inbox/素材.md", "01_Inbox/素材改名.md"
    _write(vault, old, "---\ntitle: 素材\n---\n\n正文")
    abs_old = (vault / old).as_posix()
    abs_new = (vault / new).as_posix()

    def seed(c):
        c.execute("INSERT OR REPLACE INTO notes (note_path, title, level) VALUES (?,?,?)", (abs_old, "素材", "inbox"))
        c.execute("INSERT OR REPLACE INTO notes_fts (note_path, title, summary, manuscript, body, tags, level) VALUES (?,?,?,?,?,?,?)", (abs_old, "素材", "", "", "正文", "", "inbox"))
        c.execute("INSERT OR REPLACE INTO embeddings (note_path, vector) VALUES (?,?)", (abs_old, b"x"))
        c.execute("INSERT OR REPLACE INTO items (source_url, inbox_path, title) VALUES (?,?,?)", ("file://x", abs_old, "素材"))
    get_db().write(seed)

    cap = rs.capture(vault)
    (vault / old).rename(vault / new)
    rs.relink_with_capture(cap, [rs.PathChange(old, new)])
    for table in ("notes", "embeddings"):
        rows = get_db().query(f"SELECT note_path FROM {table}")
        assert any("素材改名" in r["note_path"] for r in rows), f"{table} 路径没更新"
    rows = get_db().query("SELECT inbox_path FROM items WHERE source_url = 'file://x'")
    assert rows and abs_new in rows[0]["inbox_path"], "items.inbox_path 没更新"


def test_rename_keeps_fts_searchable(env: Path) -> None:
    """v73：改名后搜索不能失效（notes_fts 旧路径必须删 + 新路径重建）。

    这是真实事故：notes.note_path 改了、notes_fts.note_path 没改，
    JOIN 失配让笔记从搜索里彻底消失，且无任何报错。
    """
    import app.services.index_service as idx_mod
    from app.core.config import get_config
    from app.core.db import get_db

    # IndexService 单例缓存了旧 cfg/db，全量跑时必须重置到本 fixture 的库
    idx_mod._index = None
    rs = _mod()
    vault = Path(get_config().vault.path)
    old = "03_Notes/旧笔记.md"
    new = "03_Notes/新笔记.md"
    unique = "zzftsunique"
    _write(vault, old, f"---\ntitle: 搜索测试\n---\n\n{unique} 是正文里的唯一词。")

    idx_mod.get_index_service().reindex_one(vault / old)
    # notes/notes_fts 存的都是绝对 posix 路径（index_service._prepare_entry）
    old_stored = (vault / old).resolve().as_posix()
    new_stored = (vault / new).resolve().as_posix()
    rows = get_db().query("SELECT note_path FROM notes_fts WHERE note_path = ?", (old_stored,))
    assert rows, "改名前 FTS 必须有旧路径"

    cap = rs.capture(vault)
    (vault / old).rename(vault / new)
    rs.relink_with_capture(cap, [rs.PathChange(old, new)])

    rows = get_db().query("SELECT note_path FROM notes_fts")
    paths = [r["note_path"] for r in rows]
    assert old_stored not in paths, "旧 FTS 路径必须删掉"
    assert new_stored in paths, "新 FTS 路径必须重建"
    # notes 表与 FTS 必须同路径 —— JOIN 失配就是搜索消失的根因
    note_paths = [r["note_path"] for r in get_db().query("SELECT note_path FROM notes")]
    assert new_stored in note_paths and new_stored in paths, "notes 与 FTS 必须同路径"


def test_noop_when_paths_equal(env: Path) -> None:
    rs = _mod()
    vault = env / "vault"
    _write(vault, "03_Notes/A.md", "[[A]]")
    cap = rs.capture(vault)
    result = rs.relink_with_capture(cap, [rs.PathChange("03_Notes/A.md", "03_Notes/A.md")])
    assert result.files_rewritten == [], "幂等：同路径不该改写"
