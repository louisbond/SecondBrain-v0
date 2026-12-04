"""v65：A 层素材删除的级联语义 + 音频按标题命名。

用户 2026-11-20 定下的规则：
  · A→B/C 是 **1:1 单向**关系：删 A 素材 → A 层原文、归档音频、B 层成品、
    引用了该成品的 C 层笔记一起删；反过来删 B/C **不动** A。
  · 删除前必须能预览「会连带删掉什么」（GET /api/items/{id}/related）。
  · A 层音频按条目标题命名（与 A 层 md 同名），hash 继续留在 frontmatter
    里做去重锚点。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import config as config_mod
from app.core.db import get_db, reset_db

_ENV_KEYS = ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB")

# 这些模块把 cfg / db 缓存在构造时，单例不重置就会出现「上一个用例的库」。
_SINGLETONS = (
    ("app.services.asr_service", "_asr"),
    ("app.services.backfill_service", "_backfill"),
    ("app.services.embedding_service", "_embedding"),
    ("app.services.graph_service", "_service"),
    ("app.services.index_service", "_index"),
    ("app.services.ingest_service", "_ingest"),
    ("app.services.layout_service", "_service"),
    ("app.services.media_service", "_media"),
    ("app.services.note_template_service", "_service"),
    ("app.services.notes_service", "_notes"),
    ("app.services.ocr_service", "_ocr"),
    ("app.services.partition_service", "_service"),
    ("app.services.recap_service", "_recap"),
    ("app.services.review_service", "_review"),
    ("app.services.search_service", "_search"),
    ("app.services.stats_service", "_stats"),
    ("app.services.tag_service", "_tags"),
    ("app.services.template_service", "_service"),
    ("app.services.workbench_service", "_service"),
)


def _reset_singletons() -> None:
    """把进程级单例全部清空，让下一个用例按它自己的配置重建。"""
    import importlib

    reset_db()
    for module_name, attr in _SINGLETONS:
        module = importlib.import_module(module_name)
        setattr(module, attr, None)
    config_mod.store.reload()


@pytest.fixture()
def client():
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    home = tempfile.mkdtemp(prefix="sb-v65-")
    vault = Path(home) / "vault"
    for sub in ("01_Inbox", "02_Processed", "03_Notes", "99_Archive", "_reports"):
        (vault / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = home
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset_singletons()
    from app.main import app

    try:
        with TestClient(app, base_url="http://127.0.0.1") as c:
            yield c, Path(home), vault
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset_singletons()


def _mk_item(home: Path, vault: Path, *, title: str) -> tuple[int, Path, Path]:
    """造一条已入库素材：A 层 md + B 层 md + notes 记录，返回 (item_id, a_path, b_path)。"""
    a_dir = vault / "01_Inbox"
    b_dir = vault / "02_Processed"
    a_path = a_dir / f"2026-11-20-{title}.md"
    b_path = b_dir / f"2026-11-20-{title}.md"
    a_path.write_text(f"---\ntitle: {title}\n---\n\n# 原始内容：{title}\n\n正文\n", encoding="utf-8")
    b_path.write_text(
        f"---\ntitle: {title}\ntype: processed\n---\n\n回查原文：[[01_Inbox/2026-11-20-{title}]]\n",
        encoding="utf-8",
    )

    db = get_db()

    def _run(conn):
        cur = conn.execute(
            "INSERT INTO items (source_url, title, status, inbox_path, processed_path, raw_text)"
            " VALUES (?, ?, 'reviewed', ?, ?, ?)",
            (f"file:{title}", title, str(a_path), str(b_path), "正文"),
        )
        item_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO notes (note_path, level, title, digested) VALUES (?, 'processed', ?, 1)",
            (str(b_path), title),
        )
        return item_id

    item_id = db.write(_run)
    return item_id, a_path, b_path


def test_related_lists_derivatives(client):
    """预览接口要把 A 原文 / B 成品都摊开，前端才能提醒用户。"""
    c, home, vault = client
    item_id, a_path, b_path = _mk_item(home, vault, title="预览测试")

    r = c.get(f"/api/items/{item_id}/related")
    assert r.status_code == 200
    rel = r.json()["related"]
    assert rel["inbox"]["path"] == str(a_path)
    assert rel["inbox"]["exists"] is True
    assert [Path(p["path"]).name for p in rel["processed"]] == [b_path.name]


def test_delete_item_cascades_to_processed_layer(client):
    """删 A 素材 → B 层 md 与 notes 记录一起没；A 层原文也没。"""
    c, home, vault = client
    item_id, a_path, b_path = _mk_item(home, vault, title="级联删除")

    r = c.delete(f"/api/items/{item_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["deleted_notes"], "应当报告连带删掉的文件"
    assert not a_path.exists()
    assert not b_path.exists()
    assert c.get(f"/api/items/{item_id}").status_code == 404

    db = get_db()
    row = db.query_one(
        "SELECT COUNT(*) AS n FROM notes WHERE note_path = ?",
        (b_path.as_posix(),),
    )
    assert row["n"] == 0


def test_delete_processed_note_keeps_item(client):
    """反向不级联：删 B 层笔记不该动 A 素材。"""
    c, home, vault = client
    item_id, a_path, b_path = _mk_item(home, vault, title="反向不级联")

    r = c.delete(f"/api/notes/02_Processed/{b_path.name}")
    assert r.status_code == 200, r.text
    assert not b_path.exists()
    assert a_path.exists()
    assert c.get(f"/api/items/{item_id}").status_code == 200


def test_rename_audio_uses_title_and_keeps_content(tmp_path, monkeypatch):
    """音频按标题改名；同名同大小视为同一份内容，复用并删掉源文件。"""
    from app.services import media_service as ms

    svc = ms.get_media_service()
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    monkeypatch.setattr(svc, "audio_dir", lambda: audio_dir)

    src = audio_dir / "abc123hash.mp3"
    src.write_bytes(b"fake-mp3" * 100)

    new_path = svc.rename_audio(str(src), "我的测试素材")
    assert Path(new_path).name == "我的测试素材.mp3"
    assert Path(new_path).is_file()
    assert not src.exists()

    # 同名不同内容 → 不覆盖，加序号
    other = audio_dir / "anotherhash.mp3"
    other.write_bytes(b"different" * 100)
    second = svc.rename_audio(str(other), "我的测试素材")
    assert Path(second).name == "我的测试素材-2.mp3"

    # 同名同大小 → 视为重复内容，复用已有文件、删掉这一份
    dup = audio_dir / "duphash.mp3"
    dup.write_bytes(b"fake-mp3" * 100)
    reused = svc.rename_audio(str(dup), "我的测试素材")
    assert Path(reused).name == "我的测试素材.mp3"
    assert not dup.exists()


def test_safe_audio_stem_strips_illegal_chars():
    from app.services.media_service import get_media_service

    svc = get_media_service()
    assert svc.safe_audio_stem('a/b:c*?"<>|d') == "a-b-c-d"
    assert svc.safe_audio_stem("   ") == "未命名音频"
    assert len(svc.safe_audio_stem("长" * 200)) <= 80

