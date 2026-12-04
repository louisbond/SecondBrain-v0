"""脏数据不许打挂接口（v71n，2026-11-30）。

## 事故现场

2026-11-27 两次：

    GET /api/workbench/review-queue → 500
    sqlite3.OperationalError: Could not decode to UTF-8
        column 'raw_text' with text '...'

一条脏数据（某平台返回了 GBK 编码的正文），整个待审列表打不开。
**一条数据毁一个页面。**

## 修法

连接层设 `text_factory = _safe_text_factory`，坏字节变 U+FFFD 而不是抛。

## 本文件钉住三件事

1. 遇到坏字节**不抛异常**，能读出内容（这是修的本质）
2. **正常 UTF-8 数据一字不变**（别修一个坏一个）
3. `BLOB` 列仍然返回 `bytes`（`embeddings.vector` 靠它，绝不能变成 str）

第 3 条特别重要：`text_factory` 是连接级全局，一旦把 BLOB 也转成 str，
向量检索会静默失效 —— 那种 bug 比原问题更难查。
"""

from __future__ import annotations

import importlib
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


@pytest.fixture()
def fresh_db():  # noqa: ANN201
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71n-"))
    for sub in ("data", "vault", "data/cache/review"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        for mod_name, attr in (
            ("app.core.db", "_db"),
            ("app.workers.queue", "_queue"),
            ("app.services.ingest_service", "_ingest"),
        ):
            try:
                mod = importlib.import_module(mod_name)
                if hasattr(mod, attr):
                    setattr(mod, attr, None)
            except Exception:  # noqa: BLE001
                pass
        config_mod.store.reload()

        from app.core.db import get_db

        yield get_db()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ---------------------------------------------------------------- 纯函数层


def test_safe_text_factory_decodes_normal_text():
    """正常 UTF-8 必须一字不变（不能修一个坏一个）。"""
    from app.core.db import _safe_text_factory

    original = "正常中文 English 123 表情🎉"
    assert _safe_text_factory(original.encode("utf-8")) == original


def test_safe_text_factory_replaces_bad_bytes():
    """非法字节变 U+FFFD，不抛异常。"""
    from app.core.db import _safe_text_factory

    raw = b"GBK\xd6\xd0\xce\xc4"  # 后 4 字节不是合法 UTF-8
    out = _safe_text_factory(raw)
    assert isinstance(out, str)
    assert out.startswith("GBK")
    assert "\ufffd" in out, "坏字节应该变成替换符，而不是被静默吃掉"


def test_safe_text_factory_does_not_raise_on_pure_garbage():
    """纯垃圾字节也不能抛 —— 这是原故障的直接触发条件。"""
    from app.core.db import _safe_text_factory

    out = _safe_text_factory(b"\xff\xfe\x00\x80\x81")
    assert isinstance(out, str)


# ---------------------------------------------------------------- 连接层


def _write_bad_text(db) -> int:  # noqa: ANN001
    """往 items.raw_text 里塞一条**非法 UTF-8 的 TEXT**。

    关键是用 `CAST(? AS TEXT)`：直接把 bytes 传给 sqlite3 会存成 BLOB
    （那种情况 `text_factory` 根本不参与，天然不会出错）。只有被强制存成
    TEXT 类型的非法字节，才会触发 "Could not decode to UTF-8"。
    """

    def _run(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('extracted','脏数据','u1','web',"
            "CAST(? AS TEXT),'x','2026-11-30T15:00:00')",
            (b"\xd6\xd0\xce\xc4\xff\xfe",),  # GBK 的「中文」+ 两个非法字节
        )
        return int(cur.lastrowid or 0)

    return db.write(_run)


def test_bad_text_does_not_break_query(fresh_db) -> None:  # noqa: ANN001
    """**核心断言**：库里有一条脏数据，查询其它条目仍然正常。

    这条就是 11-27 那次 500 的直接复现。修之前它会抛
    `OperationalError: Could not decode to UTF-8`。

    破坏性验证：把 `_connect` 里 `conn.text_factory = _safe_text_factory`
    那行删掉 → 本用例红。
    """
    db = fresh_db
    bad_id = _write_bad_text(db)
    # 再放一条正常数据，证明"一条坏的不会连累好的"
    db.write(
        lambda conn: conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('extracted','好数据','u2','web',"
            "'正常正文内容','x','2026-11-30T15:01:00')"
        )
    )

    # 修前：这一句整页 500
    rows = db.query("SELECT id, raw_text FROM items ORDER BY id")
    assert len(rows) == 2, f"应有 2 条，实际 {len(rows)}"

    good = next(r for r in rows if r["id"] != bad_id)
    assert good["raw_text"] == "正常正文内容", "正常数据被改坏了"

    bad = next(r for r in rows if r["id"] == bad_id)
    assert isinstance(bad["raw_text"], str), "坏数据应解码成 str（含替换符）"


def test_bad_text_readable_via_review_queue_shape(fresh_db) -> None:  # noqa: ANN001
    """模拟审阅区那条查询的形状：坏数据也读得出来、能进列表。

    审阅区 500 的直接原因是 `SELECT ... FROM items WHERE status IN (...)`
    带上坏行。这里用真实表结构跑一遍。
    """
    db = fresh_db
    _write_bad_text(db)

    rows = db.query(
        "SELECT id, title, raw_text, status FROM items "
        "WHERE status IN ('extracted','pending_review','ai_failed','extract_failed')"
    )
    assert len(rows) == 1, "脏数据把待审列表整行吞了"
    assert rows[0]["title"] == "脏数据"
    assert isinstance(rows[0]["raw_text"], str)


def test_blob_column_still_returns_bytes(fresh_db) -> None:  # noqa: ANN001
    """**关键回归**：`embeddings.vector` 是 BLOB，必须仍返回 bytes。

    `text_factory` 是连接级全局。一旦它把 BLOB 也转成 str，
    向量检索会静默失效（struct.unpack 拿到 str 会直接报错或算出垃圾），
    而这种 bug 比原来的 500 更难查。

    实测结论：sqlite3 的 `text_factory` **只作用于 TEXT 类型**，
    BLOB 返回 bytes 不受影响。本用例把这个前提钉住 ——
    将来若有人换成别的写法（比如在 query() 里手动 decode 所有值），
    这里会立刻红。
    """
    db = fresh_db
    payload = b"\x00\x01\x02\x80\x81\xff"

    def _run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO embeddings(note_path, vector, model, updated_at) "
            "VALUES('x.md', ?, 'test', '2026-11-30T15:00:00')",
            (payload,),
        )

    db.write(_run)

    row = db.query_one("SELECT vector FROM embeddings WHERE note_path='x.md'")
    assert row is not None
    got = row["vector"]
    assert isinstance(got, bytes), (
        f"BLOB 列返回了 {type(got).__name__}，不是 bytes —— "
        f"text_factory 把二进制也转了，向量检索会失效"
    )
    assert got == payload, "BLOB 内容被改动了"


def test_numbers_unaffected(fresh_db) -> None:  # noqa: ANN001
    """INTEGER / REAL 不经过 text_factory。"""
    db = fresh_db
    db.write(
        lambda conn: conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at,audio_ms,collect_audio) "
            "VALUES('extracted','数字','u3','web','x','v','2026-11-30T15:00:00',123456,1)"
        )
    )
    row = db.query_one("SELECT audio_ms, collect_audio FROM items WHERE title='数字'")
    assert row is not None
    assert isinstance(row["audio_ms"], int), "INTEGER 被转了"
    assert int(row["audio_ms"]) == 123456
    assert int(row["collect_audio"]) == 1


def test_normal_rows_byte_identical(fresh_db) -> None:  # noqa: ANN001
    """**防止"修一个坏一个"**：正常中文写进去读出来必须完全一致。

    特别注意 emoji 和生僻字 —— 它们在 UTF-8 里是 4 字节，
    如果哪天有人换成 utf-16 或加 BOM 处理，这里会红。
    """
    db = fresh_db
    tricky = "中文🎉生僻字龘 emoji😀 混排 English"
    db.write(
        lambda conn: conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('extracted','编码','u4','web',?,'v',"
            "'2026-11-30T15:00:00')",
            (tricky,),
        )
    )
    row = db.query_one("SELECT raw_text FROM items WHERE title='编码'")
    assert row is not None
    assert row["raw_text"] == tricky, "正常文本被改动了 —— 修脏数据不能误伤好数据"
