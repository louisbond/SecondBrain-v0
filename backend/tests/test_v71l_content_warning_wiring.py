"""内容完整性提示的**接线**测试（v71l，2026-11-30）。

## 为什么已有测试没抓到

`test_v71e_no_recollect_and_warning.py` 测的是纯函数 `incomplete_reason()`——
它一直是绿的，而且本来就该是绿的。缺陷从来不在判据里，而在**传参**：

    _drop_audio_if_not_requested()   # audio_ms 被清成 NULL
    _mark_content_warning()          # 自己重读 → 永远 NULL
                                     # → incomplete_reason 收到 None → 返回 ""

于是 `items.content_warning` 全库为 NULL，界面永远不提示。
用户拿到「13 分钟视频只有 377 字」的残缺笔记，还以为是自己没看清。

## 本文件测什么

1. 判据收到**清理前的时长**时，必须提示（证明接线是通的）；
2. 时长参数被正确优先使用（调用方传的值 > 库里现读的值）；
3. 时长真的拿不到时，仍不提示（不能为了"有提示"而编结论）。

**能证伪**：把 `_mark_content_warning` 的 `audio_ms` 参数去掉、退回它自己
现读，第 1 条就会红。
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
    home = Path(tempfile.mkdtemp(prefix="sb-v71l-warn-"))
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
            # ingest 也缓存了 db（__init__ 里 self.db = get_db()）。
            # 不重置的话，第二个用例拿到的还是上一个临时库的连接 ——
            # 表现是「单独跑绿、连着一跑红」的诡异样子。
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


def _make_item(db, text: str, audio_ms: int | None) -> int:  # noqa: ANN001
    def _run(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at,audio_ms) VALUES('extracted','测试','u','bilibili',"
            "?,'bilibili_api','2026-11-30T15:00:00',?)",
            (text, audio_ms),
        )
        return int(cur.lastrowid or 0)

    return db.write(_run)


def test_warning_fires_with_precleanup_duration(fresh_db) -> None:  # noqa: ANN001
    """**核心断言**：真实残缺场景必须被标出来。

    原型：13 分钟（780s）视频只拿到 377 字 —— 29 字/分钟，正常口播 250+。
    这就是用户报「内容提取不完整」的那条视频。
    """
    db = fresh_db
    iid = _make_item(db, "正文" * 189, 780_000)  # 378 字

    # 库里先清空 audio_ms，模拟 _drop_audio_if_not_requested 已经跑过。
    # 这是关键：老代码就是在这个状态下自己重读，永远读到 NULL。
    db.write(lambda conn: conn.execute("UPDATE items SET audio_ms=NULL WHERE id=?", (iid,)))

    from app.workers.pipeline import _mark_content_warning

    _mark_content_warning(iid, 780_000)  # 传清理前的真实时长

    row = db.query_one("SELECT content_warning FROM items WHERE id=?", (iid,))
    assert row is not None
    warn = str(row["content_warning"] or "")
    assert warn, "残缺内容没有产生提示 —— 接线又断了（老缺陷复发）"
    assert "不完整" in warn, f"提示文案不对：{warn}"


def test_warning_silent_when_duration_unknown(fresh_db) -> None:  # noqa: ANN001
    """拿不到时长就不判 —— 不能为了"有提示"而编结论。"""
    db = fresh_db
    iid = _make_item(db, "很短的正文", None)

    from app.workers.pipeline import _mark_content_warning

    _mark_content_warning(iid, None)

    row = db.query_one("SELECT content_warning FROM items WHERE id=?", (iid,))
    assert row is not None
    assert not row["content_warning"], "时长未知却给了提示 —— 狼来了"


def test_warning_cleared_when_content_sufficient(fresh_db) -> None:  # noqa: ANN001
    """内容补齐后必须清掉旧提示（否则修好的素材还挂着"不完整"）。"""
    db = fresh_db
    iid = _make_item(db, "正文" * 2000, 600_000)
    db.write(
        lambda conn: conn.execute(
            "UPDATE items SET content_warning='内容可能不完整：旧提示' WHERE id=?", (iid,)
        )
    )

    from app.workers.pipeline import _mark_content_warning

    _mark_content_warning(iid, 600_000)  # 4000 字 / 10 分钟 = 400 字/分钟

    row = db.query_one("SELECT content_warning FROM items WHERE id=?", (iid,))
    assert row is not None
    assert not row["content_warning"], "内容已经够了，旧提示没清掉"


def test_explicit_duration_beats_db_value(fresh_db) -> None:  # noqa: ANN001
    """显式传进来的时长优先于库里现读的值。

    这条钉住修复的**方向**：如果哪天有人又把实现改回"自己读库"，
    库里那个 NULL 会赢，本测试就红。
    """
    db = fresh_db
    iid = _make_item(db, "正文" * 189, None)  # 库里是 NULL

    from app.workers.pipeline import _mark_content_warning

    _mark_content_warning(iid, 780_000)  # 但调用方知道真实时长

    row = db.query_one("SELECT content_warning FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["content_warning"], (
        "显式时长被忽略了 —— 实现可能又退回'自己读库'，而库里是 NULL"
    )
