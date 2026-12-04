"""v71al：分区树显示口径 = 磁盘 md 数（与知识库文件树一致）。"""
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
    import app.core.db as db_mod
    import app.services.partition_service as ps_mod
    from app.core import config as cfg_mod

    db_mod.reset_db()
    home = make_isolated_home("sb_disk_count_")
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config.toml"))
    # 用 monkeypatch 设单例，退出自动还原；直接赋值会让后面的测试连到临时库
    monkeypatch.setattr(cfg_mod.store, "_config", None)
    monkeypatch.setattr(ps_mod, "_service", None)
    from app.core.config import get_config

    get_config().vault.ensure()
    yield home
    # 退出时把 DB 单例也清掉，否则后面的测试会连到这个临时库
    db_mod.reset_db()


def test_disk_count_matches_vault_tree(env) -> None:
    from app.core.config import get_config
    from app.services.partition_service import get_partition_service

    root = Path(get_config().vault.path)
    svc = get_partition_service()
    svc.ensure("成长树")
    svc.ensure("成长树/思维逻辑")

    (root / "03_Notes" / "成长树").mkdir(parents=True, exist_ok=True)
    child = root / "03_Notes" / "成长树" / "思维逻辑"
    child.mkdir(parents=True, exist_ok=True)
    (root / "03_Notes" / "成长树" / "a.md").write_text("---\ntitle: A\n---\n正文", encoding="utf-8")
    (child / "b.md").write_text("---\ntitle: B\n---\n正文", encoding="utf-8")

    view = svc.view()
    by_path = {p["path"]: p for p in view["partitions"]}
    assert by_path["成长树"]["disk_count"] == 2, "父分区要含子孙 md"
    assert by_path["成长树/思维逻辑"]["disk_count"] == 1, "子分区只算自己目录"
    assert by_path["成长树"]["count"] == 0, "关联的 note_partitions 计数不能被改掉"
    assert set(view) == {"partitions", "tree"}, "接口形状不能变"


def test_flat_and_tree_share_one_scan(env) -> None:
    """partitions 与 tree 必须由同一份 disk_count 生成，不能两次扫盘各算各的。"""
    from app.services.partition_service import get_partition_service

    svc = get_partition_service()
    svc.ensure("共享口径")
    view = svc.view()
    flat = {p["path"]: p["disk_count"] for p in view["partitions"]}

    def walk(nodes):
        for n in nodes:
            assert flat[n["path"]] == n["disk_count"]
            walk(n["children"])

    walk(view["tree"])
