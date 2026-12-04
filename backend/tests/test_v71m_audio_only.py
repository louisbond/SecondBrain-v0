"""「保留音频」= 只归档 MP3，不强制转写（v71m，2026-11-30）。

## 用户的真实诉求 vs 旧实现

界面勾选框的字面是**「保留音频」**，用户勾它只想把 mp3 存下来。
但 `recognition.should_transcribe` 里有一支：

    if collect_audio and media_available:
        return True

把它当成了"必须转写"。于是 B 站已经返回 3813 字字幕（日志实证），
程序仍然把字幕扔掉、跑本地 CPU 转写整条视频 ——
8.8 分钟音频在无独显的机器上要啃十几分钟，只为留一个 mp3。

现在拆成两件事：
  · 正文：照用字幕
  · 音频：独立的 `audio` 任务后台下载归档

## 本文件钉住什么

1. `should_transcribe` 不再因 `collect_audio` 返回 True（纯函数层）
2. `audio` 任务失败**不改条目状态**（这是最容易写错的地方：
   一旦落到 extract_failed，用户点「重新采集」会重跑抓取+转写，
   正好回到我们要消除的那个行为）
3. `audio` 任务不会触发 ASR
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
    home = Path(tempfile.mkdtemp(prefix="sb-v71m-audio-"))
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


def _mk_item(db, *, status: str = "extracted", collect_audio: int = 1) -> int:  # noqa: ANN001
    def _run(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at,collect_audio) "
            "VALUES(?,'测试','https://www.bilibili.com/video/BV1xx','bilibili',"
            "'正文'*300,'bilibili_api','2026-11-30T15:00:00',?)",
            (status, collect_audio),
        )
        return int(cur.lastrowid or 0)

    return db.write(_run)


# ---------------------------------------------------------------- 纯函数层


def test_collect_audio_no_longer_forces_transcribe():
    """`should_transcribe` 收到 collect_audio=True 也不该返回 True。

    这是本轮的**核心语义变更**。旧断言是反的，已同步改掉
    （见 `test_recognition.py::test_collect_audio_does_not_force_transcribe`）。
    """
    from app.core.recognition import SUBTITLE_FIRST, should_transcribe

    # 有字幕（thin_text=False）、正文够长 → 不该转写
    assert (
        should_transcribe(
            policy=SUBTITLE_FIRST,
            collect_audio=True,
            needs_asr=False,
            media_available=True,
            thin_text=False,
            short_video=False,
        )
        is False
    )


def test_collect_audio_still_respects_other_rules():
    """去掉那一支之后，其它规则不能被误伤。"""
    from app.core.recognition import ASR_ONLY, SUBTITLE_FIRST, should_transcribe

    # 强制转写策略仍然强制
    assert should_transcribe(
        policy=ASR_ONLY,
        collect_audio=True,
        needs_asr=False,
        media_available=True,
        thin_text=False,
        short_video=False,
    ) is True
    # 平台没给正文（抖音）仍然必须转写
    assert should_transcribe(
        policy=SUBTITLE_FIRST,
        collect_audio=False,
        needs_asr=True,
        media_available=True,
        thin_text=False,
        short_video=True,
    ) is True
    # 短视频 + 正文太薄 仍然转写
    assert should_transcribe(
        policy=SUBTITLE_FIRST,
        collect_audio=False,
        needs_asr=False,
        media_available=True,
        thin_text=True,
        short_video=True,
    ) is True


# ---------------------------------------------------------------- 任务层


def test_audio_job_registered():
    """`audio` 必须真的注册到队列 —— 没注册的话 enqueue 会立刻 failed。"""
    from app.workers.pipeline import register_workers
    from app.workers.queue import get_queue

    q = get_queue()
    register_workers(q)
    assert "audio" in q._handlers, "audio 任务没注册，排进去也跑不了"


def test_audio_kind_in_job_kinds():
    """`JOB_KINDS` 必须含 audio —— 它和 register_jobs 交叉校验。"""
    from app.services.ingest.dispatch import JOB_KINDS

    assert "audio" in JOB_KINDS


def test_audio_failure_does_not_touch_item_status(fresh_db) -> None:  # noqa: ANN001
    """**核心断言**：音频任务重试用尽，条目状态必须原样不动。

    ## 为什么这条最重要

    如果 audio 落到 `extract_failed`：
      · 一条正文已经用字幕拿到的素材，界面变红说"采集失败"
      · 用户点「重新采集」会重跑抓取 + 转写 —— 正好回到我们要消除的行为

    破坏性验证：把 `_fail_item_after_exhaustion` 里 `if kind == "audio": return`
    那段删掉 → 本用例红。
    """
    db = fresh_db
    iid = _mk_item(db, status="extracted")

    from app.workers.queue import get_queue

    q = get_queue()

    def _run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO jobs(item_id,kind,state,priority,attempts,created_at,updated_at) "
            "VALUES(?,?,'failed',6,3,'2026-11-30T15:00:00','2026-11-30T15:00:00')",
            (iid, "audio"),
        )

    db.write(_run)

    def _fail(conn: sqlite3.Connection) -> None:
        q._fail_item_after_exhaustion(conn, iid, "audio", 3)

    db.write(_fail)

    row = db.query_one("SELECT status, error_reason FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "extracted", (
        f"音频归档失败把条目改成了 {row['status']} —— 正文本来是好的，不该被打成失败"
    )
    assert not row["error_reason"], "音频失败不该写 error_reason"


def test_asr_failure_still_marks_failed(fresh_db) -> None:  # noqa: ANN001
    """对照组：asr 失败**仍然**要落 extract_failed（别把 audio 的特例写过头）。"""
    db = fresh_db
    iid = _mk_item(db, status="extracting")

    from app.workers.queue import get_queue

    q = get_queue()

    def _fail(conn: sqlite3.Connection) -> None:
        q._fail_item_after_exhaustion(conn, iid, "asr", 3)

    db.write(_fail)

    row = db.query_one("SELECT status, error_reason FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "extract_failed"
    assert row["error_reason"] == "extract_failed"


def test_handle_audio_skips_when_already_archived(fresh_db, tmp_path) -> None:  # noqa: ANN001
    """已有归档音频 → 直接返回，不重复下载。"""
    db = fresh_db
    iid = _mk_item(db, status="extracted")
    existing = tmp_path / "already.mp3"
    existing.write_bytes(b"x" * 2048)
    db.write(
        lambda conn: conn.execute(
            "UPDATE items SET audio_path=? WHERE id=?", (str(existing), iid)
        )
    )

    from app.workers.pipeline import handle_audio

    calls: list[str] = []

    class _Boom:
        def archive_ref(self, *a, **k):  # noqa: ANN002, ANN003
            calls.append("archive_ref")
            raise AssertionError("已有音频却仍去下载了")

    import app.services.media_service as ms_mod

    orig = ms_mod.get_media_service
    ms_mod.get_media_service = lambda: _Boom()  # type: ignore[assignment]
    try:
        handle_audio(iid)
    finally:
        ms_mod.get_media_service = orig  # type: ignore[assignment]

    assert not calls, "已有归档音频时不该再调 archive_ref"


def test_handle_audio_does_not_enqueue_asr(fresh_db, tmp_path) -> None:  # noqa: ANN001
    """音频归档成功也**绝不能**顺手排一条 asr —— 那正是要消除的行为。"""
    db = fresh_db
    iid = _mk_item(db, status="extracted")
    fake_mp3 = tmp_path / "fake.mp3"
    fake_mp3.write_bytes(b"y" * 4096)

    import app.services.media_service as ms_mod
    from app.workers import pipeline

    class _FakeArchive:
        ok = True
        audio_path = str(fake_mp3)
        audio_hash = "deadbeef"
        duration_ms = 123000
        error = ""

    class _FakeMedia:
        def archive_ref(self, *a, **k):  # noqa: ANN002, ANN003
            return _FakeArchive()

        def rename_audio(self, path, title):  # noqa: ANN001
            return path

    orig = ms_mod.get_media_service
    ms_mod.get_media_service = lambda: _FakeMedia()  # type: ignore[assignment]
    enqueued: list[str] = []
    orig_enqueue = pipeline._enqueue

    def _spy(item_id: int, kind: str, priority: int = 5) -> None:
        enqueued.append(kind)

    pipeline._enqueue = _spy  # type: ignore[assignment]
    try:
        pipeline.handle_audio(iid)
    finally:
        pipeline._enqueue = orig_enqueue  # type: ignore[assignment]
        ms_mod.get_media_service = orig  # type: ignore[assignment]

    assert "asr" not in enqueued, "音频归档任务排了 asr —— 又回到转写了"


def test_handle_audio_records_metadata(fresh_db, tmp_path) -> None:  # noqa: ANN001
    """归档成功后要落库 audio_path / audio_hash / audio_ms。"""
    db = fresh_db
    iid = _mk_item(db, status="extracted")
    fake_mp3 = tmp_path / "fake.mp3"
    fake_mp3.write_bytes(b"z" * 4096)

    import app.services.media_service as ms_mod
    from app.workers import pipeline

    class _FakeArchive:
        ok = True
        audio_path = str(fake_mp3)
        audio_hash = "cafebabe"
        duration_ms = 65000
        error = ""

    class _FakeMedia:
        def archive_ref(self, *a, **k):  # noqa: ANN002, ANN003
            return _FakeArchive()

        def rename_audio(self, path, title):  # noqa: ANN001
            return path

    orig = ms_mod.get_media_service
    ms_mod.get_media_service = lambda: _FakeMedia()  # type: ignore[assignment]
    try:
        pipeline.handle_audio(iid)
    finally:
        ms_mod.get_media_service = orig  # type: ignore[assignment]

    row = db.query_one(
        "SELECT audio_path, audio_hash, audio_ms FROM items WHERE id=?", (iid,)
    )
    assert row is not None
    assert row["audio_path"] == str(fake_mp3)
    assert row["audio_hash"] == "cafebabe"
    assert int(row["audio_ms"]) == 65000


def test_handle_audio_swallows_download_failure(fresh_db) -> None:  # noqa: ANN001
    """下载失败必须被吞掉：只 warning，不抛异常、不改状态。

    抛异常的话队列会把 job 判 failed，重试 3 次后落到
    `_fail_item_after_exhaustion` —— 那条路径已单独测过不动状态，
    但这里要确保 handler 本身也不炸。
    """
    db = fresh_db
    iid = _mk_item(db, status="extracted")

    import app.services.media_service as ms_mod
    from app.workers import pipeline

    class _FakeArchive:
        ok = False
        audio_path = None
        audio_hash = None
        duration_ms = None
        error = "HTTP 403"

    class _FakeMedia:
        def archive_ref(self, *a, **k):  # noqa: ANN002, ANN003
            return _FakeArchive()

        def rename_audio(self, path, title):  # noqa: ANN001
            return path

    orig = ms_mod.get_media_service
    ms_mod.get_media_service = lambda: _FakeMedia()  # type: ignore[assignment]
    try:
        pipeline.handle_audio(iid)  # 不该抛
    finally:
        ms_mod.get_media_service = orig  # type: ignore[assignment]

    row = db.query_one("SELECT status, audio_path FROM items WHERE id=?", (iid,))
    assert row is not None
    assert row["status"] == "extracted", "下载失败不该改条目状态"
    assert not row["audio_path"], "失败不该写 audio_path"


def test_exhaustion_skips_terminal_item(fresh_db) -> None:  # noqa: ANN001
    """v73：已 reviewed/archived 的条目不能被判死打回失败态。

    真实场景：笔记已核准入库（B 层），后来补传视频重跑 ASR 失败，
    重试耗尽后条目被打成 extract_failed —— 用户对已入库内容
    看到"采集失败"完全无从理解。
    """
    db = fresh_db
    from app.workers.queue import get_queue

    q = get_queue()
    for i, terminal in enumerate(("reviewed", "archived")):
        iid = _mk_item(db, status=terminal)

        def _set_url(conn: sqlite3.Connection, _i=i, _id=iid) -> None:
            conn.execute("UPDATE items SET source_url = ? WHERE id = ?",
                         (f"https://example.com/terminal/{_i}", _id))

        db.write(_set_url)

        def _fail(conn: sqlite3.Connection, _id=iid) -> None:
            q._fail_item_after_exhaustion(conn, _id, "asr", 3)

        db.write(_fail)
        row = db.query_one("SELECT status, error_reason FROM items WHERE id=?", (iid,))
        assert row is not None
        assert row["status"] == terminal, f"{terminal} 被判死改成了 {row['status']}"
        assert not row["error_reason"], f"{terminal} 被写入了 error_reason"
