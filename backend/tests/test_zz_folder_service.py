"""文件夹（= 分区）操作测试（v71ac，2026-12-02）。

每条都能证伪：改回旧行为（只建磁盘 / 不强制 C 层 / 不级联 / 不校验 digest）
对应断言会变红。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from test_isolation import make_isolated_home  # noqa: E402


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Path:
    """隔离运行时。

    文件名故意用 `test_zz_` 排在全量末尾：本 fixture 会重置全局 db/config 单例，
    排在前面会污染 test_secondbrain 的 session 级数据（表现是全量 6 条假红、
    单跑全绿）。放在最后跑完即结束，不再需要恢复。
    """
    import app.core.config as cfg_mod
    import app.core.db as db_mod
    import app.services.graph_service as graph_mod
    import app.services.index_service as index_mod
    import app.services.notes_service as notes_mod
    import app.services.partition_service as part_mod

    db_mod.reset_db()
    home = make_isolated_home("sb_folder_test_")
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config.toml"))
    cfg_mod.store._config = None
    for mod in (graph_mod, index_mod, notes_mod, part_mod):
        if hasattr(mod, "_service"):
            mod._service = None

    from app.core.config import get_config

    cfg = get_config()
    cfg.vault.ensure()
    return home


def _svc():
    from app.services import folder_service as fs

    return fs


def _query(sql: str, params: tuple = ()) -> list:
    """走项目自己的 db 连接 —— 独立 sqlite3 连接看不到 WAL 里未 checkpoint 的数据。"""
    from app.core.db import get_db

    return get_db().query(sql, params)


def _scalar(sql: str, params: tuple = ()) -> int:
    from app.core.db import get_db

    return int(get_db().scalar(sql, params) or 0)


def test_create_makes_dir_and_partition(env: Path) -> None:
    r = _svc().create("方法论", "03_Notes")
    assert (env / "vault" / "03_Notes" / "方法论").is_dir(), "只建分区没建磁盘目录"
    rows = _query("SELECT id,path FROM partitions WHERE id=?", (r["partition_id"],))
    assert rows and rows[0]["path"] == "方法论", "磁盘建了但分区表没建"


def test_import_forces_c_layer(env: Path) -> None:
    r = _svc().create("导入的文件夹", "01_Inbox", source="import")
    assert r["dir"].startswith("03_Notes/"), f"导入落到了 {r['dir']}，不是 C 层"
    assert (env / "vault" / "03_Notes" / "导入的文件夹").is_dir()


def test_rename_cascades_partition_path_and_frontmatter(env: Path) -> None:
    r = _svc().create("成长树", "03_Notes")
    md = env / "vault" / "03_Notes" / "成长树" / "2026-12-02-笔记一.md"
    md.write_text(
        "---\ntitle: 笔记一\npartitions:\n  - 成长树\n---\n\n正文\n", encoding="utf-8"
    )
    from app.core.db import get_db

    old_abs = md.as_posix()
    get_db().write(
        lambda c: c.execute(
            "INSERT OR REPLACE INTO notes (note_path, title, level) VALUES (?,?,?)",
            (old_abs, "笔记一", "note"),
        )
    )
    assert _query("SELECT note_path FROM notes"), "前置条件：notes 表应有这条"
    _svc().rename(r["dir"], "知识树")
    assert (env / "vault" / "03_Notes" / "知识树").is_dir()
    rows = _query("SELECT path FROM partitions WHERE id=?", (r["partition_id"],))
    assert rows and rows[0]["path"] == "知识树", "分区表 path 没跟着改"
    assert _query("SELECT note_path FROM notes WHERE note_path LIKE '%知识树%'"), "notes 索引里的路径没跟着改"
    assert "知识树" in (env / "vault" / "03_Notes" / "知识树" / md.name).read_text(encoding="utf-8"), "frontmatter 的 partitions 没同步"


def test_delete_manifest_digest_guard(env: Path) -> None:
    r = _svc().create("待删", "03_Notes")
    before = _svc().manifest(r["dir"])
    # 清单算完后往目录里塞新文件 —— digest 必须失效
    (env / "vault" / "03_Notes" / "待删" / "后来加的.md").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="内容已变化"):
        _svc().delete(r["dir"], before.digest)
    assert (env / "vault" / "03_Notes" / "待删").is_dir(), "内容变了还删了"


def test_delete_cascades_all_tables(env: Path) -> None:
    r = _svc().create("级联", "03_Notes")
    md = env / "vault" / "03_Notes" / "级联" / "2026-12-02-待删.md"
    md.write_text("---\ntitle: 待删\n---\n\n正文\n", encoding="utf-8")
    from app.core.db import get_db

    get_db().write(
        lambda c: c.execute(
            "INSERT OR REPLACE INTO notes (note_path, title, level) VALUES (?,?,?)",
            (md.as_posix(), "待删", "note"),
        )
    )
    assert len(_query("SELECT rowid FROM notes")) >= 1, "前置条件：notes 表应有这条"
    m = _svc().manifest(r["dir"])
    assert len(m.files) == 1, "清单没算到文件"
    _svc().delete(r["dir"], m.digest)
    assert not (env / "vault" / "03_Notes" / "级联").exists()
    assert _scalar("SELECT COUNT(*) FROM partitions WHERE id=?", (r["partition_id"],)) == 0
    assert _scalar("SELECT COUNT(*) FROM notes WHERE note_path LIKE '%级联%'") == 0
    assert _scalar("SELECT COUNT(*) FROM notes_fts WHERE note_path LIKE '%级联%'") == 0
    assert _scalar("SELECT COUNT(*) FROM note_partitions WHERE partition_id=?", (r["partition_id"],)) == 0


def test_vault_tree_has_partition_id(env: Path) -> None:
    r = _svc().create("带标识", "03_Notes")
    from app.services.graph_service import get_graph_service

    tree = get_graph_service().vault_tree()
    node = next(
        (n for top in tree if top["name"] == "03_Notes" for n in top["children"] if n["name"] == "带标识"),
        None,
    )
    assert node is not None, "树里找不到新目录"
    assert node["partition_id"] == r["partition_id"], "目录节点没带 partition_id"
    assert node["layer"] == "notes" and node["isPartition"] is True
