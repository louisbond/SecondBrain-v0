"""v58：删除父分区时，被上移子分区下的笔记不能丢分区标签。

原 bug（Explore 排查发现，测试此前零覆盖）：
  · 子分区 reparent 时 new_path = `parent.path/current.name` —— 恰好是
    被删节点自己的 path，所以子分区 path 不变（仍含已删节点名）；
  · 随后 `_sync_notes_partitions(old_prefix, None)` 把整棵子树的笔记标签
    全摘掉 —— 与 delete() 文档承诺的「子分区上移到父级（不丢内容）」矛盾。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(BACKEND))

_ENV_KEYS = ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB")


@pytest.fixture()
def env(monkeypatch):
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    # v58：必须 resolve —— %TEMP% 是 8.3 短名，产品代码用长名，
    # 不 resolve 会产生假红（同 test_v71k_partition_dirs 的坑）
    home = Path(tempfile.mkdtemp(prefix="sb-del-parent-")).resolve()
    vault = (home / "vault").resolve()
    for sub in ("01_Inbox", "02_Processed", "03_Notes", "99_Archive", "_reports"):
        (vault / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    for k in _ENV_KEYS[1:]:
        monkeypatch.delenv(k, raising=False)
    from app.core import config as cfg

    cfg.store._config = None
    from app.core.db import reset_db

    reset_db()
    yield home, vault
    reset_db()
    cfg.store._config = None
    for k, v in saved.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


def test_delete_parent_keeps_child_partition_tags(env):
    home, vault = env
    from app.core import vault as vault_mod
    from app.services.partition_service import get_partition_service

    svc = get_partition_service()
    parent = svc.ensure("成长/思维逻辑")
    child = svc.ensure("成长/思维逻辑/子分区")

    # 造两篇笔记：一篇直接挂被删分区，一篇挂子分区
    # _sync_notes_partitions 只扫 notes 表（level='note'），所以必须入表
    p1 = vault / "03_Notes" / "直接.md"
    p2 = vault / "03_Notes" / "子.md"
    vault_mod.write_note(p1, {"title": "直接", "partitions": ["成长/思维逻辑"]}, "正文1")
    vault_mod.write_note(p2, {"title": "子", "partitions": ["成长/思维逻辑/子分区"]}, "正文2")
    from app.core.db import get_db

    db = get_db()
    for p, pid in ((p1, int(parent["id"])), (p2, int(child["id"]))):
        db.write(
            lambda conn, p=p, pid=pid: (
                conn.execute(
                    "INSERT OR REPLACE INTO notes(note_path, level, title, created_at) "
                    "VALUES(?, 'note', ?, '2026-12-04T00:00:00')",
                    (p.as_posix(), p.stem),
                ),
                conn.execute(
                    "INSERT OR IGNORE INTO note_partitions(note_id, partition_id) "
                    "VALUES((SELECT id FROM notes WHERE note_path=?), ?)",
                    (p.as_posix(), pid),
                ),
            )
        )

    result = svc.delete(int(parent["id"]))

    assert result["moved_up"] == 1
    # 子分区 path 必须上移到祖父下，不能仍含被删节点名
    updated = svc.get(int(child["id"]))
    assert updated is not None
    assert updated["path"] == "成长/子分区", updated["path"]

    # 直接挂被删分区的标签被清掉
    n1 = vault_mod.read_note(p1)
    assert "成长/思维逻辑" not in (n1.frontmatter.get("partitions") or [])
    # 子分区笔记的标签改写成新路径，不能丢
    n2 = vault_mod.read_note(p2)
    parts2 = n2.frontmatter.get("partitions") or []
    assert parts2 == ["成长/子分区"], f"子分区笔记标签丢了：{parts2}"
