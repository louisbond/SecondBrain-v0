"""批次 6 第 1 步：解析层（`services/ingest/url_parser.py`）。

这层全是**只读判断**，所以边界用例比"通不通"更重要：

1. 短链展开失败时不能抛（抛了整批提交都会失败）；
2. 死记录判定要真的看文件，不能只看 DB 里有没有 raw_text
   （2026-11-23 用户的真实故障：md 删了但 raw_text 还在 → 重新采集被跳过）；
3. `canonical_url` 大小写不敏感（BV 号被改成大写也要判成同一条）；
4. 预览要带 `existing` / `existing_id`（前端靠它把重复项标灰）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.ingest import url_parser  # noqa: E402


# ---------------------------------------------------------------- 纯函数
def test_parse_delegates_to_core_parser() -> None:
    """解析本体在 `core.parser`（那边已有测试），这里只验转发没走丢。"""
    links = url_parser.parse("看这个 https://www.bilibili.com/video/BV1xx411c7mD")
    assert len(links) == 1
    assert links[0].platform == "bilibili"


def test_parse_empty_text() -> None:
    assert url_parser.parse("") == []
    assert url_parser.parse("   \n\n  ") == []


# ---------------------------------------------------------------- 死记录
class _FakeRow(dict):
    """`record_alive` 接受映射；用 dict 子类模拟 sqlite3.Row 的 get 用法。"""


def test_record_alive_queued_is_alive_even_without_file() -> None:
    """还没落盘的状态不能用文件判定 —— 否则排队的条目会被判死。"""
    assert url_parser.record_alive(
        _FakeRow(status="queued", inbox_path="", raw_text="")
    )
    assert url_parser.record_alive(
        _FakeRow(status="extracting", inbox_path="", raw_text="")
    )


def test_record_alive_dead_when_file_missing(tmp_path, monkeypatch) -> None:
    """**核心用例**：inbox_path 有值但文件不在 → 死记录，哪怕 raw_text 还在。

    这正是 2026-11-23 用户的故障：他删了 md 文件，DB 里 raw_text 还在，
    旧逻辑判活 → 重新采集被"已存在，跳过"挡住，永远进不来。
    """
    missing = tmp_path / "gone.md"
    row = _FakeRow(
        status="pending_review",
        inbox_path=str(missing),
        raw_text="正文还在库里",
    )
    assert url_parser.record_alive(row) is False

    missing.write_text("# x\n", encoding="utf-8")
    assert url_parser.record_alive(row) is True


def test_record_alive_no_path_falls_back_to_text() -> None:
    """没有路径的手工条目：看正文有没有内容。"""
    assert url_parser.record_alive(
        _FakeRow(status="extracted", inbox_path="", raw_text="有正文")
    ) is True
    assert url_parser.record_alive(
        _FakeRow(status="extracted", inbox_path="", raw_text="   ")
    ) is False


# ---------------------------------------------------------------- 预览
class _FakeDB:
    def __init__(self, rows):
        self._rows = rows

    def query(self, _sql, _params=()):
        return self._rows


def test_existing_map_lowercases_keys() -> None:
    """`canonical_url` 大小写不敏感：BV 号被改成大写也要判成同一条。

    ## v71aa（2026-12-01）：造数据必须带 `raw_text`

    `existing_map` 现在会过 `record_alive`（用户报「删除了的文件再导入
    还是显示已存在」，根因就是这里不过滤）。而 `record_alive` 对
    "没路径也没正文"的记录判死 —— 所以样本必须是一条**正常形态**的
    记录（有正文）。不加 `raw_text` 的话它会被判死后过滤掉，
    这条测试测的就不是"键小写"而是"死记录过滤"了。
    """
    db = _FakeDB(
        [
            {
                "id": 1,
                "source_url": "https://www.bilibili.com/video/BV1AB",
                "title": "a",
                "status": "extracted",
                "platform": "bilibili",
                "inbox_path": "",
                "raw_text": "有正文的活记录",
            },
            {
                "id": 2,
                "source_url": "",
                "title": "空 url 要丢掉",
                "status": "queued",
                "platform": "web",
                "inbox_path": "",
                "raw_text": "",
            },
        ]
    )
    m = url_parser.existing_map(db)
    assert "https://www.bilibili.com/video/bv1ab" in m
    assert len(m) == 1, "空 source_url 不该进映射"


def test_existing_map_drops_dead_records() -> None:
    """文件已被删除的记录不能算「已存在」（v71aa，用户 2026-12-01）。

    用户原话：「删除了的文件再导入还是显示已存在」。
    以前 `existing_map` 全量不过滤，死记录会被标成已存在，
    而提交时 `record_alive` 又放行 —— 两条路径结论相反，
    用户看到的是"删干净了还说已存在"。
    """
    dead = _FakeRow(
        id=1,
        source_url="https://example.com/dead",
        title="已删的",
        status="reviewed",
        platform="web",
        inbox_path="D:/nowhere/gone.md",  # 文件不存在
        raw_text="正文还在库里",
    )
    m = url_parser.existing_map(_FakeDB([dead]))
    assert not m, f"死记录不该出现在已存在列表里：{m}"


def test_preview_marks_existing() -> None:
    """预览要给 `existing` / `existing_id` —— 前端靠它把重复项标灰。

    样本必须是一条**活记录**（v71aa：`existing_map` 现在过 `record_alive`）。
    以前的样本没有 `inbox_path` 也没有 `raw_text`，按新规则属于死记录 ——
    那种记录本来就该被过滤掉，不该拿来验"标灰"。
    """
    url = "https://www.bilibili.com/video/BV1xx411c7mD"
    db = _FakeDB(
        [
            {
                "id": 42,
                "source_url": url,
                "title": "已存在的那条",
                "status": "extracted",
                "platform": "bilibili",
                "inbox_path": "",
                "raw_text": "这条有正文，是真活记录",
            }
        ]
    )
    out = url_parser.preview(f"看看 {url}", db, batch_limit=100)
    assert out["count"] == 1
    item = out["items"][0]
    assert item["existing_id"] == 42
    assert item["existing"]["title"] == "已存在的那条"
    assert item["canonical_url"]


def test_preview_not_existing_is_none() -> None:
    db = _FakeDB([])
    out = url_parser.preview("https://www.bilibili.com/video/BV1newnewnew", db, 100)
    assert out["items"][0]["existing"] is None
    assert out["items"][0]["existing_id"] is None


def test_preview_over_limit_flag() -> None:
    """超过 batch_limit 要标出来（前端据此提示"一次别粘这么多"）。"""
    text = " ".join(
        f"https://www.bilibili.com/video/BV1xx411c7m{i}" for i in range(5)
    )
    out = url_parser.preview(text, _FakeDB([]), batch_limit=3)
    assert out["count"] >= 4
    assert out["over_limit"] is True


def test_preview_empty_text() -> None:
    out = url_parser.preview("", _FakeDB([]), 100)
    assert out["items"] == []
    assert out["count"] == 0
    assert out["over_limit"] is False


# ---------------------------------------------------------------- 短链
def test_expand_returns_url_for_normal_link() -> None:
    """非短链原样返回，**不碰网络**（这条如果上网了会很慢）。"""
    url = "https://www.bilibili.com/video/BV1xx411c7mD"
    assert url_parser.expand_if_needed(url, "bilibili", 5) == url


def test_expand_failure_keeps_original(monkeypatch) -> None:
    """展开失败必须返回原链接，不能抛 —— 抛了整批提交都会废。

    真实场景：网络断、平台改版、adapter 内部报错。
    """
    monkeypatch.setattr("app.core.parser.is_short_link", lambda _u: True)

    def _boom(*_a, **_k):
        raise RuntimeError("模拟 adapter 炸了")

    monkeypatch.setattr("app.adapters.get_adapter", _boom)
    url = "https://b23.tv/abc123"
    assert url_parser.expand_if_needed(url, "bilibili", 5) == url


def test_expand_uses_adapter_when_available(monkeypatch) -> None:
    monkeypatch.setattr("app.core.parser.is_short_link", lambda _u: True)

    class _Adapter:
        def expand(self, url):
            return "https://www.bilibili.com/video/BV1expanded"

    monkeypatch.setattr("app.adapters.get_adapter", lambda *a, **k: _Adapter())
    out = url_parser.expand_if_needed("https://b23.tv/x", "bilibili", 5)
    assert out.endswith("BV1expanded")


def test_expand_no_adapter_keeps_original(monkeypatch) -> None:
    monkeypatch.setattr("app.core.parser.is_short_link", lambda _u: True)
    monkeypatch.setattr("app.adapters.get_adapter", lambda *a, **k: None)
    assert url_parser.expand_if_needed("https://b23.tv/x", "bilibili", 5) == "https://b23.tv/x"
