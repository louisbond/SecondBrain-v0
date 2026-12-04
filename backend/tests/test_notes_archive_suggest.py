"""原创区「归档建议」：对一段粘贴/手写的正文直接出标签 + 分区建议。

**为什么要有这个**：V62 定下的口径是「归档建议只在**加工区/原创区**入库流程前
起作用」——加工区有「✦ 生成建议」按钮（`POST /api/review/{id}/suggest`），
但原创区写的是全新正文，没有 item_id，压根调不了那个端点，于是这条口径
只在加工区落地了。用户在原创区写完只能自己想标签和分区。

所以这里补一个**不依赖素材 id** 的端点：直接把正文和标题扔进去，
返回标签候选 + 分区建议（都从现有词表里选，词表外的单独给）。
纯计算、不写库、不建笔记 —— 采纳与否由前端的 chip 勾选决定。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.routes.notes import router as notes_router  # noqa: E402


def make_client() -> TestClient:
    app = FastAPI()
    app.include_router(notes_router)
    return TestClient(app, base_url="http://127.0.0.1")


def test_archive_suggest_requires_body():
    """空正文直接 400：没有内容就没什么可建议的，别让本地模型空转。"""
    client = make_client()
    resp = client.post("/api/notes/archive-suggest", json={"title": "标题", "body": ""})
    assert resp.status_code == 400


def test_archive_suggest_returns_tags_and_partitions():
    client = make_client()
    resp = client.post(
        "/api/notes/archive-suggest",
        json={
            "title": "注意力的成本",
            "body": "集中注意力是一种稀缺资源。每次切换上下文都要付出重新进入的代价，"
            "所以一天里真正能深度工作的时间其实很短。",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    # 契约：前端按这四个字段渲染（chips + 引擎说明 + 提示语）
    assert isinstance(data["tags"], list)
    assert isinstance(data["partitions"], list)
    assert isinstance(data["new_partitions"], list)
    assert data["engine"]  # ai / keyword —— 前端要显示建议是怎么来的


def test_archive_suggest_never_returns_empty_tags():
    """模型挂了也要有兜底：关键词提取至少给几个候选。

    否则用户点了按钮屏幕上什么都不动，会以为按钮坏了。
    """
    client = make_client()
    data = client.post(
        "/api/notes/archive-suggest",
        json={"title": "周回顾", "body": "这周读完了两本书，写完了三篇笔记，跑步四次。"},
    ).json()
    assert len(data["tags"]) >= 1


def test_archive_suggest_is_pure_read():
    """只是建议，不能顺手建出笔记来。"""
    client = make_client()
    before = len(client.get("/api/notes?limit=1000").json()["notes"])
    client.post(
        "/api/notes/archive-suggest",
        json={"title": "不该被保存", "body": "这段文字只用来生成建议，不该变成一篇笔记。"},
    )
    after = len(client.get("/api/notes?limit=1000").json()["notes"])
    assert after == before


def test_archive_suggest_rejects_whitespace_only():
    client = make_client()
    resp = client.post(
        "/api/notes/archive-suggest", json={"title": "x", "body": "   \n\t  "}
    )
    assert resp.status_code == 400


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
