"""v58 / T1.8：自动备份 + 完整性校验 + 保留策略。

参照 test_v70be_backup_safe.py 的 WAL 场景：直接 copy2 会丢最近事务，
VACUUM INTO 必须把 WAL 里的数据带进副本。
"""
from __future__ import annotations

import sqlite3
import tempfile
import time
from pathlib import Path

import pytest


@pytest.fixture
def isolated_db(monkeypatch):
    """隔离的 config + 真 SQLite 库（WAL 模式）。"""
    home = Path(tempfile.mkdtemp(prefix="sb-backup-")).resolve()
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.delenv("SECOND_BRAIN_CONFIG", raising=False)
    monkeypatch.delenv("SECOND_BRAIN_DB", raising=False)

    from app.core import config as cfg_mod

    cfg_mod.store._config = None
    cfg = cfg_mod.get_config()
    data = home / "data"
    data.mkdir(parents=True, exist_ok=True)
    db_path = data / "secondbrain.db"

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, title TEXT)")
    conn.commit()
    conn.close()

    monkeypatch.setattr(cfg, "db_path", db_path, raising=False)
    monkeypatch.setattr(cfg, "data_dir", data, raising=False)
    yield db_path
    cfg_mod.store._config = None


def _write_wal_only(db_path: Path, title: str) -> None:
    """写一条记录但**不 checkpoint** —— 数据只在 -wal 里。"""
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO items(title) VALUES(?)", (title,))
    conn.commit()
    conn.close()


def test_backup_includes_wal_transactions(isolated_db) -> None:
    """VACUUM INTO 必须把 WAL 里未 checkpoint 的事务带进副本。"""
    from app.services.backup_service import backup_db

    _write_wal_only(isolated_db, "仅在WAL里的记录")
    # 不断言 -wal 文件一定存在：SQLite 可能已自动 checkpoint。
    # 核心是验证副本里有没有这条记录（copy2 会丢、VACUUM INTO 不会）。

    result = backup_db("auto")
    assert result.ok and result.safe, result.note
    assert Path(result.path).exists()

    # 用独立只读连接打开副本，记录必须在 —— 这是 copy2 做不到的
    src = sqlite3.connect(f"file:{result.path}?mode=ro", uri=True)
    try:
        titles = [r[0] for r in src.execute("SELECT title FROM items")]
    finally:
        src.close()
    assert "仅在WAL里的记录" in titles, "备份丢了 WAL 里的事务"


def test_backup_integrity_check_detects_corruption(isolated_db) -> None:
    """verify_backup 必须能识别好库与坏库（全库此前 0 处校验）。"""
    from app.services.backup_service import backup_db, verify_backup

    result = backup_db("auto")
    assert result.ok and result.safe
    assert verify_backup(Path(result.path)).lower() == "ok"

    # 造一份真坏库：把随机字节写进 sqlite 文件头
    broken = isolated_db.parent / "broken.db"
    broken.write_bytes(b"this is definitely not a sqlite database" * 100)
    status = verify_backup(broken)
    assert status.lower() != "ok", f"坏库竟被判为正常：{status}"


def test_prune_keeps_only_recent_auto_backups(isolated_db) -> None:
    """只删 auto-*，保留最近 10 份；pre-*/secondbrain-* 一份不动。"""
    from app.services.backup_service import AUTO_KEEP, prune_auto_backups

    backups = isolated_db.parent / "backups"
    backups.mkdir(exist_ok=True)
    for i in range(15):
        p = backups / f"auto-20261101-{i:02d}.db"
        p.write_bytes(b"x")
        # 用 os.utime 控制 mtime 顺序
        import os
        os.utime(p, (time.time() + i, time.time() + i))
    for name in ("pre-migration-1.db", "secondbrain-manual.db"):
        (backups / name).write_bytes(b"keep")

    removed = prune_auto_backups()
    assert removed == 15 - AUTO_KEEP
    auto_left = sorted(p.name for p in backups.glob("auto-*.db"))
    assert len(auto_left) == AUTO_KEEP
    assert (backups / "pre-migration-1.db").exists()
    assert (backups / "secondbrain-manual.db").exists()


def test_workspace_backup_endpoint_shape(isolated_db, monkeypatch) -> None:
    """手动备份端点响应形状不变（ok/path/size/safe/note）—— 前端已在用。"""
    from fastapi.testclient import TestClient

    from app.core.db import reset_db
    from app.main import app

    reset_db()
    client = TestClient(app, base_url="http://127.0.0.1")
    r = client.post("/api/workbench/backup")
    assert r.status_code == 200
    d = r.json()
    assert set(d.keys()) == {"ok", "path", "size", "safe", "note"}
    assert d["ok"] and d["safe"]
    reset_db()
