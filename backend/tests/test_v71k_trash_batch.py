"""v71k：回收站批量彻底删除 `DELETE /api/trash/batch`。

## 为什么加这个端点

界面上多选后点「彻底删除」很正常，但后端只有单条 `DELETE /api/trash/{id}`。
用户库里有 114 条回收站记录时，逐条删 = 114 次 HTTP 往返。

## 三条必须守住的行为（缺一条就会被用户当成"删除功能坏了"）

1. **单条失败不中断整批** —— 一条的文件被外部删掉/权限被拒，
   不该让后面 100 条都删不掉。
2. **幂等** —— 同一 id 删两次，第二次进 `failed` 而不是 500。
   前端连点、网络超时重发都会造成重复 id。抛 500 会让用户
   以为"坏了"，而实际什么都没坏。
3. **空数组回 0**，不报 400 —— 多选后取消全选再点删除，发过来就是空数组。

## 为什么必须复用 `trash_service.purge`

另写一套删除逻辑 = 两套实现迟早漂移（一处清了 vectors、另一处没清）。
这类漂移只能靠"删了之后还能搜到"才发现。所以端点内部只做循环 + 收集失败。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import config as config_mod
from app.core.db import reset_db

_ENV_KEYS = ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB")


def _reset_singletons() -> None:
    import importlib

    reset_db()
    for module_name, attr in (
        ("app.services.embedding_service", "_embedding"),
        ("app.services.index_service", "_index"),
        ("app.services.ingest_service", "_ingest"),
        ("app.services.notes_service", "_notes"),
        ("app.services.partition_service", "_service"),
        ("app.services.review_service", "_review"),
        ("app.services.search_service", "_search"),
    ):
        module = importlib.import_module(module_name)
        setattr(module, attr, None)
    config_mod.store.reload()


@pytest.fixture()
def client():
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    home = Path(tempfile.mkdtemp(prefix="sb-v71k-batch-"))
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset_singletons()
    from app.main import app

    try:
        with TestClient(app, base_url="http://127.0.0.1") as c:
            yield c, home
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset_singletons()


def _make_trash_entry(home: Path, index: int) -> str:
    """在回收站里造一条真实记录（含一个被搬进来的文件）。"""
    from app.core import trash as trash_mod
    from app.core.config import get_config

    get_config().vault.ensure()
    target = home / "vault" / "02_Processed" / f"note-{index}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"内容 {index}", encoding="utf-8")
    meta = trash_mod.create(
        kind="note",
        title=f"条目 {index}",
        payload={"notes": [{"note_path": f"02_Processed/note-{index}.md"}]},
        files=[target],
    )
    return str(meta["trash_id"])


def _trash_root(home: Path) -> Path:
    return home / "data" / "trash"


def test_batch_purge_deletes_all(client):
    c, home = client
    ids = [_make_trash_entry(home, i) for i in range(3)]

    r = c.request("DELETE", "/api/trash/batch", json={"ids": ids})
    assert r.status_code == 200
    body = r.json()
    assert body == {"ok": True, "deleted": 3, "failed": []}
    assert list(_trash_root(home).iterdir()) == []


def test_batch_purge_partial_failure_does_not_abort(client):
    """中间一条不存在时，后面的仍然必须被删掉。

    这是最容易写错的点：一旦用 `raise` 或把异常抛出去，
    用户勾了 20 条、其中 1 条已过期，结果只删了前 10 条就 500，
    剩下 9 条还在 —— 而且界面不知道发生了什么。
    """
    c, home = client
    first = _make_trash_entry(home, 1)
    ghost = "20200101-000000-deadbeef"
    last = _make_trash_entry(home, 2)

    r = c.request("DELETE", "/api/trash/batch", json={"ids": [first, ghost, last]})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["deleted"] == 2
    assert [f["id"] for f in body["failed"]] == [ghost]
    assert body["failed"][0]["reason"]
    # 两条真实记录确实被删了
    assert list(_trash_root(home).iterdir()) == []


def test_batch_purge_is_idempotent(client):
    """同一 id 删两次 → 第二次进 failed，不是 500。"""
    c, home = client
    tid = _make_trash_entry(home, 1)

    first = c.request("DELETE", "/api/trash/batch", json={"ids": [tid]}).json()
    assert first["deleted"] == 1 and first["failed"] == []

    second = c.request("DELETE", "/api/trash/batch", json={"ids": [tid]})
    assert second.status_code == 200
    body = second.json()
    assert body["deleted"] == 0
    assert [f["id"] for f in body["failed"]] == [tid]


def test_batch_purge_empty_list_is_ok(client):
    """空数组是正常操作（取消全选后点了删除），不能 400。"""
    c, _home = client
    r = c.request("DELETE", "/api/trash/batch", json={"ids": []})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "deleted": 0, "failed": []}


def test_batch_purge_missing_ids_field_is_ok(client):
    """body 里没有 ids 字段（前端漏传）也按空数组处理。"""
    c, _home = client
    r = c.request("DELETE", "/api/trash/batch", json={})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "deleted": 0, "failed": []}


def test_batch_purge_duplicate_ids_in_one_batch(client):
    """同一批里重复的 id 只尝试删一次，第二条进 failed。

    重复尝试没有意义（第一次已经把目录删了，第二次必然 False），
    但**必须出现在 failed 里** —— 否则前端"已删 N 项"的计数会多算。
    """
    c, home = client
    tid = _make_trash_entry(home, 1)
    r = c.request("DELETE", "/api/trash/batch", json={"ids": [tid, tid]})
    assert r.status_code == 200
    body = r.json()
    assert body["deleted"] == 1
    assert len(body["failed"]) == 1
    assert body["failed"][0]["id"] == tid


def test_batch_purge_accepts_numeric_ids(client):
    """`[1,2,3]` 这种数字 id 不该 422。

    真实 trash_id 是 `20261127-002457-65bb53d8`，但外部调用方照着
    "第 1 项"写数字很常见。宽松收进来 → 归一化成字符串 → 落进 failed
    拿一句人话，比 422（pydantic 的字段路径）对用户友好得多。
    """
    c, _home = client
    r = c.request("DELETE", "/api/trash/batch", json={"ids": [1, 2]})
    assert r.status_code == 200
    body = r.json()
    assert body["deleted"] == 0
    assert [f["id"] for f in body["failed"]] == ["1", "2"]


def test_batch_purge_single_endpoint_still_works(client):
    """加批量端点不能把单条端点弄坏（`/batch` 与 `/{trash_id}` 的路由顺序）。"""
    c, home = client
    tid = _make_trash_entry(home, 1)
    r = c.request("DELETE", f"/api/trash/{tid}")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "trash_id": tid}
    # 再删同一条 → 404（单条端点的旧语义保持不变）
    r2 = c.request("DELETE", f"/api/trash/{tid}")
    assert r2.status_code == 404


def test_batch_route_not_shadowed_by_id_route(client):
    """`DELETE /api/trash/batch` 必须命中批量端点，不能被 `/{trash_id}` 吃掉。

    路由顺序写反时，`batch` 会被当成 trash_id → 走单条端点 →
    返回 404「回收站里没有这一条」。前端看到的就是"批量删除永远失败"。
    """
    c, _home = client
    r = c.request("DELETE", "/api/trash/batch", json={"ids": []})
    assert r.status_code == 200
    assert "deleted" in r.json()
