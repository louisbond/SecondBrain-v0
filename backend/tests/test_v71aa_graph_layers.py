"""v71aa 回归：三棵树的分区/标签/附件必须按层隔离。

## 用户原话（2026-12-01）

「分区/文件/标签/附件应该改为 A/B/C 层共有的能力，尤其是分区相当于
分类的文件夹」。

## 「共有能力」的正确理解

**每棵树都有这四类节点，但各自只显示本层自己的**。

错误的两种极端：
  · 只给 B 层画分区 → A 层看不到分类，不叫"共有"
  · 全表画，三棵树一模一样 → 那不叫"三棵树"，是同一张图换个标题

## 这条测试在防什么

上一版 `prows` / `trows` / `_attach_rows` 都查全表（不带 level 条件），
于是 A 层树里挂着只有 B/C 层才用的分区和标签。用户点进 A 层看到
"这些分类我压根没在原素材上用过"——看起来像共用，其实是串层污染。

## 能失败吗

把 `graph_service.build` 里 `_filter_by_layer` 那几个判断去掉，
`test_trees_isolate_partitions` 就红。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from test_isolation import make_isolated_home  # noqa: E402


def _reset():
    import app.core.config as cfg_mod
    import app.core.db as db_mod
    import app.services.ingest_service as ingest_mod
    import app.services.notes_service as notes_mod

    db_mod.reset_db()
    ingest_mod._ingest = None
    notes_mod._notes = None
    cfg_mod.store._config = None


@pytest.fixture()
def env(monkeypatch):
    _reset()
    home = make_isolated_home("sb_v71aa_graph_")
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config.toml"))

    from app.core.config import get_config

    cfg = get_config()
    cfg.vault.ensure()
    vault = Path(cfg.vault.path)

    # A 层一篇、B 层一篇，各自打不同的标签、挂不同的分区
    a_md = vault / cfg.vault.inbox_dir / "2026-12-01-A层素材.md"
    b_md = vault / cfg.vault.processed_dir / "2026-12-01-B层成品.md"
    a_md.parent.mkdir(parents=True, exist_ok=True)
    b_md.parent.mkdir(parents=True, exist_ok=True)
    a_md.write_text("---\ntitle: A层素材\n---\n\nA 层正文\n", encoding="utf-8")
    b_md.write_text("---\ntitle: B层成品\n---\n\nB 层正文\n", encoding="utf-8")

    from app.core.db import get_db

    db = get_db()

    def _seed(conn):
        # notes：两篇笔记，分别属于 inbox / processed
        conn.execute(
            "INSERT INTO notes(note_path, title, level, archived, digested) "
            "VALUES(?,?,?,0,0)",
            (a_md.as_posix(), "A层素材", "inbox"),
        )
        conn.execute(
            "INSERT INTO notes(note_path, title, level, archived, digested) "
            "VALUES(?,?,?,0,0)",
            (b_md.as_posix(), "B层成品", "processed"),
        )
        a_id = conn.execute(
            "SELECT id FROM notes WHERE note_path = ?", (a_md.as_posix(),)
        ).fetchone()[0]
        b_id = conn.execute(
            "SELECT id FROM notes WHERE note_path = ?", (b_md.as_posix(),)
        ).fetchone()[0]

        # 分区：两个，一个只给 A 层用，一个只给 B 层用
        conn.execute("INSERT INTO partitions(name, path) VALUES('A专属分区','A专属分区')")
        conn.execute("INSERT INTO partitions(name, path) VALUES('B专属分区','B专属分区')")
        pa = conn.execute("SELECT id FROM partitions WHERE name='A专属分区'").fetchone()[0]
        pb = conn.execute("SELECT id FROM partitions WHERE name='B专属分区'").fetchone()[0]
        conn.execute(
            "INSERT INTO note_partitions(note_id, partition_id) VALUES(?,?)", (a_id, pa)
        )
        conn.execute(
            "INSERT INTO note_partitions(note_id, partition_id) VALUES(?,?)", (b_id, pb)
        )

        # 标签：同理
        conn.execute("INSERT INTO tags(name) VALUES('A专属标签')")
        conn.execute("INSERT INTO tags(name) VALUES('B专属标签')")
        ta = conn.execute("SELECT id FROM tags WHERE name='A专属标签'").fetchone()[0]
        tb = conn.execute("SELECT id FROM tags WHERE name='B专属标签'").fetchone()[0]
        conn.execute("INSERT INTO note_tags(note_id, tag_id) VALUES(?,?)", (a_id, ta))
        conn.execute("INSERT INTO note_tags(note_id, tag_id) VALUES(?,?)", (b_id, tb))

    db.write(_seed)
    return {"db": db, "cfg": cfg, "a_md": a_md, "b_md": b_md}


def _labels(nodes, kind):
    return {str(n.get("label") or "") for n in nodes if n.get("kind") == kind}


def test_trees_isolate_partitions(env):
    """A 层树不能出现只在 B 层用过的分区。"""
    from app.services.graph_service import GraphService

    trees = GraphService().build_three_trees(limit=400)["trees"]

    a_parts = _labels(trees["inbox"]["nodes"], "partition")
    b_parts = _labels(trees["processed"]["nodes"], "partition")

    assert "A专属分区" in a_parts, f"A 层树缺自己的分区：{a_parts}"
    assert "B专属分区" not in a_parts, (
        f"A 层树里混进了 B 层的分区 {a_parts} —— 用户点 A 层却看到 B 层的分类"
    )
    assert "B专属分区" in b_parts, f"B 层树缺自己的分区：{b_parts}"
    assert "A专属分区" not in b_parts, f"B 层树里混进了 A 层的分区：{b_parts}"


def test_trees_isolate_tags(env):
    """标签同理。"""
    from app.services.graph_service import GraphService

    trees = GraphService().build_three_trees(limit=400)["trees"]

    a_tags = _labels(trees["inbox"]["nodes"], "tag")
    b_tags = _labels(trees["processed"]["nodes"], "tag")

    assert "A专属标签" in a_tags, f"A 层树缺自己的标签：{a_tags}"
    assert "B专属标签" not in a_tags, f"A 层树混进了 B 层的标签：{a_tags}"
    assert "B专属标签" in b_tags, f"B 层树缺自己的标签：{b_tags}"


def test_no_dangling_edges(env):
    """边两端必须都存在于本树节点里。

    悬空边会让力导向引擎把"不存在的那一端"当原点，整张图被拽偏 ——
    这种问题在画面上表现为"图整体偏到一边"，很难联想到是边的问题。

    **必须造一条真跨层的链接**，否则节点过滤之后本来就没有悬空边，
    这条断言恒真（我自己就写错过一版：夹具没有跨层链接，
    去掉守卫照样绿）。
    """
    from app.core.db import get_db
    from app.services.graph_service import GraphService

    # 造一条 A 层 → B 层的链接（现实里很常见：原素材引用了提炼稿）
    db = get_db()

    def _link(conn):
        a_id = conn.execute(
            "SELECT id FROM notes WHERE level='inbox' LIMIT 1"
        ).fetchone()[0]
        b_id = conn.execute(
            "SELECT id FROM notes WHERE level='processed' LIMIT 1"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO links(src_note_id, dst_note_id, kind) VALUES(?,?,?)",
            (a_id, b_id, "citation"),
        )

    db.write(_link)

    trees = GraphService().build_three_trees(limit=400)["trees"]

    # 先证明夹具确实起作用了：A 层树里不该有 B 层的笔记节点
    a_node_ids = {str(n["id"]) for n in trees["inbox"]["nodes"]}
    b_node_ids = {str(n["id"]) for n in trees["processed"]["nodes"]}
    assert not (a_node_ids & b_node_ids) or all(
        str(n["kind"]) != "note" or str(n["level"]) == "inbox"
        for n in trees["inbox"]["nodes"]
    ), "A 层树里混进了 B 层笔记节点，夹具前提不成立"

    for key, tree in trees.items():
        ids = {str(n["id"]) for n in tree["nodes"]}
        for e in tree["edges"]:
            assert str(e["source"]) in ids, (
                f"{key} 树的边 source 不在本树节点里：{e['source']}（悬空边）"
            )
            assert str(e["target"]) in ids, (
                f"{key} 树的边 target 不在本树节点里：{e['target']}（悬空边）"
            )


def test_level_all_still_mixes(env):
    """level='all' 保持旧的混合视图（整合区那张大图要用）。"""
    from app.services.graph_service import GraphService

    data = GraphService().build(limit=400, level="all")
    parts = _labels(data["nodes"], "partition")
    assert "A专属分区" in parts and "B专属分区" in parts, (
        f"level=all 应该同时含两层的分区，实际 {parts}"
    )
