"""v71aa 回归：删除要级联，去重要看文件还在不在。

## 用户 2026-12-01 报的四个现象，根子是两处

| 现象 | 根因 |
|---|---|
| 「删除怎么就失败了」 | 从知识库树删 A 层文件，只删了 md，items 记录仍是 `reviewed` → 任务栏显示「文件已被删除」 |
| 「a 删除完了，关联的 b/c 没变化」 | `delete_note` 从不碰 items，也不删 B 层成品与引用它的 C 层 |
| 「删除了的文件再导入还是显示已存在」 | 上传去重只看 `source_url` 在不在，不校验文件是否还存在 |

## 每条断言都要能失败

把 `notes_service.delete_note` 的 `cascade` 分支去掉、
或把 `items.py` 里 `record_alive` 那个判断删掉，
下面的用例就红（下面每个 test 都对应一条具体分支）。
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
def env(monkeypatch):
    """隔离运行时 + 一个 A/B/C 三层的样本。

    单例必须逐个重置 —— 漏一个就会连到上一个用例的库，
    表现为 `UNIQUE constraint failed: items.source_url`
    （前一个用例的记录还在，插入同一条就打回来了）。
    """
    # 先重置：上一个用例可能已经建了单例
    import app.core.db as db_mod

    db_mod.reset_db()
    import app.services.ingest_service as ingest_mod
    import app.services.notes_service as notes_mod

    ingest_mod._ingest = None
    notes_mod._notes = None

    home = make_isolated_home("sb_v71aa_")
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config.toml"))

    # 配置也是单例（`config.store._config`），不重置会继续用上一个用例的
    # vault 路径 —— 那样断言会在错误的目录上看文件，全部假红/假绿。
    import app.core.config as cfg_mod

    cfg_mod.store._config = None

    from app.core.config import get_config

    cfg = get_config()
    cfg.vault.ensure()
    vault = Path(cfg.vault.path)

    # 造 A 层 / B 层 / C 层三个文件
    a = vault / cfg.vault.inbox_dir / "2026-12-01-测试素材.md"
    b = vault / cfg.vault.processed_dir / "2026-12-01-测试素材.md"
    c = vault / cfg.vault.notes_dir / "2026-12-01-引用它的笔记.md"
    a.parent.mkdir(parents=True, exist_ok=True)
    b.parent.mkdir(parents=True, exist_ok=True)
    c.parent.mkdir(parents=True, exist_ok=True)
    a.write_text("---\ntitle: 测试素材\n---\n\nA 层原文\n", encoding="utf-8")
    b.write_text("---\ntitle: 测试素材\n---\n\nB 层提炼\n", encoding="utf-8")
    # C 层用 [[双链]] 指向 B 层，模拟真实引用关系
    c.write_text(
        "---\ntitle: 引用它的笔记\n---\n\n参见 [[2026-12-01-测试素材]]\n",
        encoding="utf-8",
    )

    # 建 items 记录（A 层 reviewed = 已入 B 层）
    from app.core.db import get_db

    db = get_db()
    db.write(
        lambda conn: conn.execute(
            "INSERT INTO items(source_url, platform, title, status, "
            "inbox_path, processed_path, raw_text, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                "file://deadbeef",
                "local",
                "测试素材",
                "reviewed",
                a.as_posix(),
                b.as_posix(),
                "A 层原文",
                "2026-12-01T00:00:00",
            ),
        )
    )
    item_id = int(db.query_one("SELECT id FROM items ORDER BY id DESC LIMIT 1")["id"])

    return {
        "home": home,
        "vault": vault,
        "a": a,
        "b": b,
        "c": c,
        "db": db,
        "item_id": item_id,
        "cfg": cfg,
    }


def test_delete_inbox_removes_item_record(env):
    """删 A 层 md → items 记录必须一起消失。

    不然任务栏永远挂着一条「文件已被删除」的任务，用户以为删除失败。
    """
    from app.services.notes_service import get_notes_service

    svc = get_notes_service()
    assert svc.delete_note(env["a"].as_posix()) is True

    assert not env["a"].exists(), "A 层文件应该被删掉"
    row = env["db"].query_one(
        "SELECT id FROM items WHERE id = ?", (env["item_id"],)
    )
    assert row is None, (
        "删了 A 层文件却留着 items 记录 → 任务栏显示「文件已被删除」，"
        "新采集还会被判「已存在」。这条断言就是为了钉住这个。"
    )


def test_delete_inbox_cascades_to_processed(env):
    """删 A 层 → B 层成品也要删（用户：a 删除完了，关联的 b/c 没变化）。"""
    from app.services.notes_service import get_notes_service

    get_notes_service().delete_note(env["a"].as_posix())

    assert not env["b"].exists(), (
        "B 层成品还在。A→B 是 1:1 从属关系，删 A 就必须带走 B，"
        "否则 02_Processed 里全是孤儿。"
    )


def test_delete_processed_keeps_inbox_but_clears_pointer(env):
    """删 B 层 → A 层原素材保留，items 退回 raw_ready。"""
    from app.services.notes_service import get_notes_service

    get_notes_service().delete_note(env["b"].as_posix())

    assert not env["b"].exists(), "B 层文件该删掉"
    assert env["a"].exists(), "删 B 层不该动 A 层原素材（用户 2026-11-20 定的语义）"
    row = env["db"].query_one(
        "SELECT status, processed_path FROM items WHERE id = ?", (env["item_id"],)
    )
    assert row is not None, "删 B 层不该把整条素材删掉"
    assert row["processed_path"] in (None, ""), (
        f"processed_path 还指着已删除的 B 层：{row['processed_path']!r} → "
        "加工区会显示一个点不开的成品"
    )
    assert row["status"] == "raw_ready", (
        f"状态应退回 raw_ready（可重新加工），实际 {row['status']!r}"
    )


def test_delete_cascade_can_be_disabled(env):
    """`cascade=False` 只删文件，不动 items —— 给"只想删这个文件"留后门。"""
    from app.services.notes_service import get_notes_service

    get_notes_service().delete_note(env["a"].as_posix(), cascade=False)

    assert not env["a"].exists()
    row = env["db"].query_one("SELECT id FROM items WHERE id = ?", (env["item_id"],))
    assert row is not None, "cascade=False 时不该动 items 记录"


def test_dead_record_detected_by_record_alive(env):
    """文件删了、记录还在 → `record_alive` 必须判定为死记录。

    这条是「再导入还说已存在」的核心判据。
    """
    from app.services.ingest.url_parser import record_alive

    row = env["db"].query_one("SELECT * FROM items WHERE id = ?", (env["item_id"],))
    assert record_alive(dict(row)) is True, "文件还在时应该是活记录"

    env["a"].unlink()
    assert record_alive(dict(row)) is False, (
        "A 层文件已删，却还判成活记录 → 重新导入永远被「已存在，跳过」挡住"
    )


def test_existing_map_skips_dead_records(env):
    """采集预览的「已存在」标记不能包含死记录。"""
    from app.services.ingest.url_parser import existing_map

    assert existing_map(env["db"]), "文件还在时应在已存在列表里"

    env["a"].unlink()
    m = existing_map(env["db"])
    assert not m, (
        f"文件已删，预览还说「已存在」：{m} → 用户看到的正是"
        "「删除了的文件再导入还是显示已存在」"
    )


def test_delete_note_clears_graph_edges(env) -> None:
    """v73：删笔记必须清手动关系边，否则同名新笔记会继承旧关系。

    graph_edges 的路径可能是绝对或相对 vault，两种形态都要清。
    """
    from app.services.notes_service import get_notes_service

    db = env["db"]
    a, b, c = env["a"], env["b"], env["c"]
    abs_a = a.as_posix()
    rel_a = a.relative_to(env["vault"]).as_posix()

    def seed(conn) -> None:
        conn.execute(
            "INSERT INTO graph_edges(source_path, target_path, label) VALUES(?,?,?)",
            (abs_a, b.as_posix(), "导致"),
        )
        conn.execute(
            "INSERT INTO graph_edges(source_path, target_path, label) VALUES(?,?,?)",
            (c.as_posix(), rel_a, "反驳"),
        )

    db.write(seed)
    assert len(db.query("SELECT * FROM graph_edges")) == 2

    get_notes_service().delete_note(abs_a)
    assert db.query("SELECT * FROM graph_edges") == [], "删笔记后仍有悬空关系边"
