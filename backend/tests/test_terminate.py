"""终止任务（任务栏 ✕ → 转入失败队列）测试。

用户点任务栏某组的 ✕，期望：
  ① 这条素材的 pending/running job 被取消
  ② 条目落到失败组（extract_failed / ai_failed），能在失败队列里看到它
  ③ 已经结束的条目（reviewed/archived）不能终止，返回 ok=False
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.routes.jobs import router as jobs_router  # noqa: E402
from app.core.termination import terminate_target  # noqa: E402

# ---------------- 纯函数：状态映射 ----------------

@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("queued", "extract_failed"),
        ("extracting", "extract_failed"),
        ("extracted", "extract_failed"),
        ("raw_ready", "ai_failed"),
        ("ready_to_parse", "ai_failed"),
        ("ai_processing", "ai_failed"),
        ("pending_review", "ai_failed"),
        # 终态不可终止
        ("reviewed", None),
        ("archived", None),
        ("extract_failed", None),
        ("ai_failed", None),
        ("cancelled", None),
        ("unknown", None),
    ],
)
def test_terminate_target(status: str, expected: str | None):
    assert terminate_target(status) == expected


# ---------------- 路由：编排 ----------------

class FakeQueue:
    def __init__(self) -> None:
        self.cancelled_for: list[int] = []

    def cancel_for_item(self, item_id: int) -> int:
        self.cancelled_for.append(item_id)
        return 1


class FakeIngest:
    def __init__(self, status: str) -> None:
        self.status = status
        self.calls: list[tuple[int, str]] = []

    def transition(self, item_id: int, to_status: str, **kwargs: object) -> bool:
        self.calls.append((item_id, to_status))
        self.status = to_status
        return True


def _client(status: str, fake_queue: FakeQueue, fake_ingest: FakeIngest, monkeypatch) -> TestClient:
    """构造一个只含 jobs 路由的 app，依赖用替身（不碰真实库）。"""
    import app.api.routes.jobs as jobs_mod

    class FakeRow(dict):
        pass

    class FakeDb:
        def query_one(self, sql: str, params: tuple = ()) -> FakeRow | None:
            return FakeRow(status=status) if params and params[0] == 7 else None

    # monkeypatch 会在整个用例期间保持替身，请求打进来时仍然有效
    monkeypatch.setattr(jobs_mod, "get_queue", lambda: fake_queue)
    monkeypatch.setattr(jobs_mod, "get_db", lambda: FakeDb())
    monkeypatch.setattr(jobs_mod, "get_ingest_service", lambda: fake_ingest)

    app = FastAPI()
    app.include_router(jobs_router)
    return TestClient(app, base_url="http://127.0.0.1")


def test_terminate_running_item_moves_to_failed_group(monkeypatch):
    fake_queue = FakeQueue()
    fake_ingest = FakeIngest("extracting")
    client = _client("extracting", fake_queue, fake_ingest, monkeypatch)

    resp = client.post("/api/jobs/terminate/7")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["from"] == "extracting"
    assert data["to"] == "extract_failed"
    assert fake_queue.cancelled_for == [7]
    assert fake_ingest.calls == [(7, "extract_failed")]


def test_terminate_ai_item_moves_to_ai_failed(monkeypatch):
    fake_queue = FakeQueue()
    fake_ingest = FakeIngest("ai_processing")
    client = _client("ai_processing", fake_queue, fake_ingest, monkeypatch)

    resp = client.post("/api/jobs/terminate/7")
    assert resp.status_code == 200
    assert resp.json()["to"] == "ai_failed"


def test_terminate_finished_item_returns_ok_false(monkeypatch):
    fake_queue = FakeQueue()
    fake_ingest = FakeIngest("reviewed")
    client = _client("reviewed", fake_queue, fake_ingest, monkeypatch)

    resp = client.post("/api/jobs/terminate/7")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert "message" in data
    assert fake_queue.cancelled_for == []
    assert fake_ingest.calls == []


def test_terminate_missing_item_returns_404(monkeypatch):
    fake_ingest = FakeIngest("queued")
    client = _client("queued", FakeQueue(), fake_ingest, monkeypatch)
    # 用 id=8，FakeDb 只认 7
    resp = client.post("/api/jobs/terminate/8")
    assert resp.status_code == 404
