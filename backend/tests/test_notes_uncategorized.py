"""未归类笔记：统计与列表。

**为什么要有这个**：知识库里有些笔记从没被归到任何分类（分区）下，
用户自己都忘了它们还躺��。任务栏右侧要给一个「未归类 · N 条」的入口，
点开就能看到这些笔记并进去归类。

口径：**notes 表里没有 note_partitions 关联行、且没被归档**的笔记。
（归档的已经处理完了，不该再出现在待整理清单里。）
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


def test_uncategorized_returns_count_and_items():
    client = make_client()
    resp = client.get("/api/notes/uncategorized")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert isinstance(data["count"], int)
    assert isinstance(data["items"], list)
    # count 必须等于 items 的长度（前端直接用这个数显示「库中 N 条」）
    assert data["count"] == len(data["items"])


def test_uncategorized_items_have_no_partition():
    client = make_client()
    data = client.get("/api/notes/uncategorized").json()
    for it in data["items"]:
        assert "note_path" in it
        assert "title" in it
        # 未归类清单里不该出现「已有分区」的笔记
        assert not it.get("partitions")


def test_uncategorized_respects_limit():
    client = make_client()
    data = client.get("/api/notes/uncategorized?limit=1").json()
    assert len(data["items"]) <= 1
    # count 仍然是真实总数（不是被 limit 截断后的长度）
    assert data["count"] >= len(data["items"])


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
