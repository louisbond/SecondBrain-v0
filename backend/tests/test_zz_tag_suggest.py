"""编辑器「添加标签」候选（v71ad 批次 3）。zz_ 排末尾避免单例污染。

每条都能证伪：去掉 suggest / 去掉转义 / 忽略 limit 都会红。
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
    home = make_isolated_home("sb_tag_suggest_")
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config.toml"))
    cfg_mod.store._config = None
    from app.core.config import get_config

    get_config().vault.ensure()
    return home


def _seed(names: list[str]) -> None:
    import app.core.db as db_mod

    db = db_mod.get_db()

    def _insert(conn) -> None:
        for name in names:
            conn.execute("INSERT OR IGNORE INTO tags(name, source) VALUES(?, 'manual')", (name,))

    db.write(_insert)


def test_suggest_prefix_first_and_contains_second(env: Path) -> None:
    """前缀命中必须排在包含命中前面；空 query 也要有候选。"""
    from app.services.tag_service import TagService

    _seed(["高效能", "效率", "减法", "效能"])
    svc = TagService()
    items = svc.suggest("效")["items"]
    names = [i["name"] for i in items]
    assert names[:2] == ["效率", "效能"], f"前缀应优先，实际 {names}"
    assert set(names[2:]) == {"高效能"}, f"包含命中也要有，实际 {names}"
    assert [i["name"] for i in svc.suggest()["items"]], "空 query 应给高频/全部候选"


def test_suggest_escapes_like_wildcards(env: Path) -> None:
    """`%` / `_` 必须按字面量查，否则会把整个词表捞出来。"""
    from app.services.tag_service import TagService

    _seed(["100%完成", "1000完成", "a_b", "axb"])
    svc = TagService()
    pct = [i["name"] for i in svc.suggest("100%")["items"]]
    assert pct == ["100%完成"], f"字面 % 不应命中 1000完成，实际 {pct}"
    under = [i["name"] for i in svc.suggest("a_b")["items"]]
    assert under == ["a_b"], f"字面 _ 不应命中 axb，实际 {under}"


def test_suggest_respects_limit_and_unknown_query(env: Path) -> None:
    from app.services.tag_service import TagService

    _seed(["甲", "乙", "丙", "丁"])
    svc = TagService()
    assert len(svc.suggest(limit=2)["items"]) == 2, "limit 必须生效"
    assert svc.suggest("不存在的标签")["items"] == [], "无命中要返回空数组"
