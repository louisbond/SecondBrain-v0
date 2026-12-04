"""v71k：分区要真的落到磁盘目录。

## 为什么有这个文件

用户对「分区到底有没有起作用」的判断标准是**换一个 Markdown 工具打开还看不看得见结构**：

> 「分区有没有起到实际作用，也即是本地的 md 集合在其他软件，例如 obsidian
>   打开，仍具有对应结构」

2026-11-29 之前的实现：`partitions` 表有数据、`note_partitions` 有关联、
frontmatter 里写着 `partitions: [速度]`，但 vault 磁盘上所有 md
**全部平铺**在 `02_Processed/` `03_Notes/` 根下，一个分区子目录都没有。
Obsidian 不读数据库，它只看目录树 —— 所以分区对用户等于不存在。

本文件锁住新契约：
- B 层（`review.confirm`）→ `02_Processed/<分区路径>/<文件名>.md`
- C 层（`notes.create_note`）→ `03_Notes/<分区路径>/<文件名>.md`
- 改分区（`notes.update_note`）→ 文件跟着搬到新目录，且
  `notes` / `notes_fts` / `embeddings` 的路径一起改（漏一个就会出现
  「搜索搜得到但打不开」或「向量还在旧路径上、智能检索召不回」）
- 无分区 → 保持平铺（不把未分类文件硬塞进某个目录）
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from app.core import config as config_mod
from app.core.db import get_db, reset_db

_ENV_KEYS = ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB")

_SINGLETONS = (
    ("app.services.embedding_service", "_embedding"),
    ("app.services.index_service", "_index"),
    ("app.services.ingest_service", "_ingest"),
    ("app.services.notes_service", "_notes"),
    ("app.services.partition_service", "_service"),
    ("app.services.review_service", "_review"),
    ("app.services.search_service", "_search"),
)


def _reset_singletons() -> None:
    import importlib

    reset_db()
    for module_name, attr in _SINGLETONS:
        module = importlib.import_module(module_name)
        setattr(module, attr, None)
    config_mod.store.reload()


@pytest.fixture()
def env():
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    # v58：必须 .resolve() —— %TEMP% 在用户名带空格的机器上是 8.3 短名
    #（C:\Users\LOUISB~1\...），而 Path.resolve() 展开成长名。
    # 两者不一致时，产品代码 resolve 后的路径与这里的断言路径对不上，
    # 测试假红（产品其实已经把文件搬对了）。
    home = Path(tempfile.mkdtemp(prefix="sb-v71k-")).resolve()
    vault = (home / "vault").resolve()
    for sub in ("01_Inbox", "02_Processed", "03_Notes", "99_Archive", "_reports"):
        (vault / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset_singletons()
    try:
        yield home, vault
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset_singletons()


# ---------------------------------------------------------------- 纯函数


def test_partition_segments_splits_multilevel():
    from app.core.partition_paths import partition_segments

    assert partition_segments("知识管理/方法论") == ["知识管理", "方法论"]
    assert partition_segments("成长树") == ["成长树"]
    assert partition_segments("") == []


def test_partition_segments_drops_reserved_names():
    """与层目录同名的分区段要被丢掉。

    否则会算出 `02_Processed/02_Processed/xxx.md`，而索引层把
    `02_Processed` 当工具目录排除 —— 文件在树上看得见、搜不到。
    """
    from app.core.partition_paths import partition_segments

    assert partition_segments("02_Processed/真实分区") == ["真实分区"]
    assert partition_segments("assets") == []


def test_sanitize_segment_rejects_traversal():
    from app.core.partition_paths import sanitize_segment

    assert sanitize_segment("..") == ""
    assert sanitize_segment(".") == ""
    assert sanitize_segment("  ") == ""
    # 分隔符必须被剔除，否则分区名能越出层目录
    assert "/" not in sanitize_segment("a/b")
    assert "\\" not in sanitize_segment("a\\b")


def test_sanitize_segment_long_names_stay_unique():
    """超长分区名截断后必须仍可区分。

    不加哈希时，两个前 60 字相同的分区会算成同一个目录 ——
    两个不同的分区被静默合并，用户看到的是"分区丢了一个"。
    """
    from app.core.partition_paths import sanitize_segment

    a = sanitize_segment("长" * 80 + "甲")
    b = sanitize_segment("长" * 80 + "乙")
    assert a != b
    assert a and b


def test_pick_primary_prefers_deepest():
    from app.core.partition_paths import pick_primary

    assert pick_primary(["成长树", "成长树/思维逻辑"]) == "成长树/思维逻辑"
    assert pick_primary([]) == ""
    assert pick_primary(["速度"]) == "速度"


def test_dir_for_without_partition_keeps_layer_root():
    from app.core.partition_paths import dir_for

    base = Path("D:/v/02_Processed")
    assert dir_for(base, []) == base
    assert dir_for(base, None) == base


def test_dir_for_expands_multilevel():
    from app.core.partition_paths import dir_for

    base = Path("D:/v/02_Processed")
    assert dir_for(base, ["知识管理/方法论"]) == base / "知识管理" / "方法论"


# ---------------------------------------------------------------- C 层落盘


def test_create_note_writes_into_partition_dir(env):
    home, vault = env
    from app.services.notes_service import get_notes_service

    res = get_notes_service().create_note(
        title="测试方法论", body="正文", partitions=["知识管理/方法论"]
    )
    path = Path(res["note_path"])
    assert path.exists()
    assert path.parent == vault / "03_Notes" / "知识管理" / "方法论"


def test_create_note_without_partition_stays_flat(env):
    home, vault = env
    from app.services.notes_service import get_notes_service

    res = get_notes_service().create_note(title="未分类", body="正文")
    path = Path(res["note_path"])
    assert path.exists()
    assert path.parent == vault / "03_Notes"


def test_update_note_moves_file_when_partition_changes(env):
    """改分区 → 文件跟着搬，三张表的路径都要同步。

    漏改 `embeddings.note_path` 的后果：向量留在旧路径上，
    智能检索再也召不回这篇笔记，而且**看不出任何报错**。
    """
    home, vault = env
    from app.services.notes_service import get_notes_service

    svc = get_notes_service()
    created = svc.create_note(title="搬家测试", body="正文", partitions=["旧分区"])
    old_path = Path(created["note_path"])
    assert old_path.exists()
    assert old_path.parent == vault / "03_Notes" / "旧分区"

    # 伪造一条向量行，验证搬家时一起改
    db = get_db()
    db.write(
        lambda conn: conn.execute(
            "INSERT OR REPLACE INTO embeddings(note_path, vector, model, updated_at) "
            "VALUES(?,?,?,?)",
            (old_path.as_posix(), b"\x00" * 8, "test", "2026-11-29T00:00:00"),
        )
    )

    updated = svc.update_note(old_path.as_posix(), partitions=["新分区"])
    new_path = Path(updated["note_path"])

    assert new_path.exists(), "文件没搬过去"
    assert not old_path.exists(), "旧位置还留着文件 —— 同一篇笔记两份"
    assert new_path.parent == vault / "03_Notes" / "新分区"

    rows = db.query("SELECT note_path FROM notes WHERE title = ?", ("搬家测试",))
    assert [str(r["note_path"]) for r in rows] == [new_path.as_posix()]

    fts = db.query(
        "SELECT note_path FROM notes_fts WHERE note_path LIKE ?",
        (f"%{new_path.name}%",),
    )
    assert [str(r["note_path"]) for r in fts] == [new_path.as_posix()]

    vec = db.query("SELECT note_path FROM embeddings WHERE note_path = ?", (new_path.as_posix(),))
    assert len(vec) == 1, "向量没跟着搬到新路径"
    old_vec = db.query("SELECT note_path FROM embeddings WHERE note_path = ?", (old_path.as_posix(),))
    assert old_vec == [], "旧路径的向量没清掉"


def test_update_note_does_not_overwrite_existing_file(env):
    """目标目录已有同名文件时生成新名字，绝不覆盖（会丢用户内容）。"""
    home, vault = env
    from app.services.notes_service import get_notes_service

    svc = get_notes_service()
    a = svc.create_note(title="同名", body="第一篇", partitions=["甲"])
    # 手工在目标分区造一个同名文件
    target_dir = vault / "03_Notes" / "乙"
    target_dir.mkdir(parents=True, exist_ok=True)
    occupied = target_dir / Path(a["note_path"]).name
    occupied.write_text("别人的内容", encoding="utf-8")

    updated = svc.update_note(a["note_path"], partitions=["乙"])
    new_path = Path(updated["note_path"])
    assert new_path != occupied
    assert occupied.read_text(encoding="utf-8") == "别人的内容"
    assert new_path.exists()


# ---------------------------------------------------------------- B 层落盘


_SEQ = {"n": 0}


def _make_reviewable() -> int:
    """造一条可核准的素材（status=pending_review）。

    走 `submit()` 而不是直接 INSERT：`confirm()` 会调
    `ensure_inbox_archived` / `rename_inbox`，那些依赖 submit 建好的 A 层占位。
    直接塞 DB 会得到一条"没有 inbox 文件"的条目，测出来的是别的分支。
    """
    from app.core.db import get_db
    from app.services.ingest_service import get_ingest_service

    _SEQ["n"] += 1
    seq = _SEQ["n"]
    svc = get_ingest_service()
    result = svc.submit(
        [
            {
                "url": f"https://www.bilibili.com/video/BV1V71k{seq:04d}",
                "platform": "bilibili",
                "title": f"分区落盘测试{seq}",
            }
        ]
    )
    assert result.accepted, f"提交失败：{result.to_dict()}"
    item_id = int(result.accepted[0]["id"])
    text = "第一性原理：回到基本事实再重新推导。" * 5
    db = get_db()
    db.write(
        lambda conn: conn.execute(
            "UPDATE items SET status='pending_review', raw_text=?, ai_summary=?, "
            "ai_summary_type='bullets', ai_model='test-model' WHERE id=?",
            (text, "- 要点一：拆解到基本事实\n- 要点二：重新推导", item_id),
        )
    )
    return item_id


def test_confirm_writes_processed_md_into_partition_dir(env):
    home, vault = env
    from app.services.review_service import get_review_service

    item_id = _make_reviewable()
    result = get_review_service().confirm(
        item_id,
        title="什么是第一性原理",
        personal_summary="我的理解：先回到基本事实。",
        tags=["思维模型"],
        partitions=["知识管理/方法论"],
    )
    path = Path(result["path"])
    assert path.exists()
    assert path.parent == vault / "02_Processed" / "知识管理" / "方法论"


def test_confirm_without_partition_stays_at_layer_root(env):
    home, vault = env
    from app.services.review_service import get_review_service

    item_id = _make_reviewable()
    result = get_review_service().confirm(
        item_id,
        title="无分区的素材",
        personal_summary="手稿",
        tags=[],
        partitions=[],
    )
    path = Path(result["path"])
    assert path.exists()
    assert path.parent == vault / "02_Processed"


def test_confirm_links_partition_by_path_not_name(env):
    """同名不同父的分区必须按 path 关联，不能按 name 随机命中。

    真实库里 `方法论` 可能同时存在于 `知识管理/方法论` 与 `写作/方法论` 下；
    按 name 查会命中先插入的那个，把笔记挂到错的分区 ——
    表现是「按分区搜索」搜出一堆不相干的笔记，而且完全看不出原因。
    """
    home, vault = env
    from app.services.partition_service import get_partition_service
    from app.services.review_service import get_review_service

    psvc = get_partition_service()
    root_a = psvc.ensure("知识管理")
    root_b = psvc.ensure("写作")
    leaf_a = psvc.ensure_by_name("方法论", int(root_a["id"]))
    leaf_b = psvc.ensure_by_name("方法论", int(root_b["id"]))
    assert leaf_a["id"] != leaf_b["id"]

    item_id = _make_reviewable()
    get_review_service().confirm(
        item_id,
        title="路径关联测试",
        personal_summary="手稿",
        tags=[],
        partitions=["写作/方法论"],
    )

    db = get_db()
    rows = db.query(
        "SELECT p.path FROM note_partitions np "
        "JOIN notes n ON n.id = np.note_id "
        "JOIN partitions p ON p.id = np.partition_id "
        "WHERE n.title = ?",
        ("路径关联测试",),
    )
    assert [str(r["path"]) for r in rows] == ["写作/方法论"]
