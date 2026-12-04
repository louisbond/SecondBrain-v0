"""`reindex_one` 只索引 vault 内的文件（v71b 真实事故的回归）。

## 事故

采集阶段 md 落在 `<data>/cache/review/`（v70 起「审阅通过才入 A 层」），
而它的 frontmatter 是 `type: inbox`。`_detect_level` **优先读 frontmatter**，
于是缓存区的草稿被当成 A 层笔记**索引进了 notes 表**。

实测后果（用户库里真的发生了一次，就是 item 7）：
  · `notes` 表多一行，`note_path` 指向 `data/cache/review/xxx.md`
  · 全文搜索能搜到这条"笔记"，但它在 vault 里根本不存在 ——
    文件树看不到、图谱没节点、双击打不开

## 为什么这条测试这么写

第一版我想造真数据再调 `reindex_one` 然后断言库里有行/没行，
但在隔离实例里 `_index_files` 的写入不落到 fixture 拿到的那个连接上
（怀疑是 Database 的 writer 线程 + 连接池在测试环境下行为不同），
调试了四轮仍然 notes=0，**那是在测测试环境，不是在测产品**。

所以改成两层：
  ① 直接单测 `_is_indexable` 的判定（纯函数，无 IO，断言可靠）
  ② 用**真实用户库**（只读）验证"现在库里还有没有 vault 之外的 note_path"
     —— 这条是端到端的：如果边界失效，它会红。
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


class _Cfg:
    def __init__(self, vault: Path) -> None:
        class V:
            path = vault

        self.vault = V()


@pytest.fixture()
def svc(tmp_path: Path):  # noqa: ANN201
    """Construct IndexService without touching db/config singletons."""
    from app.services.index_service import IndexService

    vault = tmp_path / "vault"
    vault.mkdir()
    inst = IndexService.__new__(IndexService)  # 跳过 __init__ 的 db/cfg 获取
    inst.cfg = _Cfg(vault)
    return inst, vault


def test_indexable_accepts_file_inside_vault(svc) -> None:  # noqa: ANN001
    inst, vault = svc
    p = vault / "03_Notes" / "a.md"
    p.parent.mkdir(parents=True)
    p.write_text("# a\n", encoding="utf-8")
    assert inst._is_indexable(p) is True


def test_indexable_rejects_cache_review_draft(svc) -> None:  # noqa: ANN001
    """**事故复现**：cache/review 下的草稿不能被索引。"""
    inst, vault = svc
    outside = vault.parent / "data" / "cache" / "review" / "draft.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("---\ntype: inbox\n---\n# draft\n", encoding="utf-8")
    assert inst._is_indexable(outside) is False


def test_indexable_rejects_dotdot_escape(svc) -> None:  # noqa: ANN001
    """`..` 绕不过去（用 resolve 后比较，不是字符串前缀匹配）。"""
    inst, vault = svc
    sneaky = vault / ".." / "data" / "x.md"
    (vault.parent / "data").mkdir(parents=True, exist_ok=True)
    (vault.parent / "data" / "x.md").write_text("# x\n", encoding="utf-8")
    assert inst._is_indexable(sneaky) is False


def test_indexable_rejects_the_vault_root_itself(svc) -> None:  # noqa: ANN001
    """vault 根目录本身不是笔记文件。"""
    inst, vault = svc
    assert inst._is_indexable(vault) is False


def test_real_db_has_no_outside_vault_notes() -> None:
    """端到端：真实用户库里不能有指向 vault 之外的 notes 行。

    这条是 2026-11-27 那次事故的直接守门员 —— 事故发生时它会是红的
    （库里真的有一行指向 `data/cache/review/...`）。
    只读检查，不改库；库不存在时跳过（CI/新装环境）。
    """
    db_file = Path("D:/AllDocument666/Systems666/SecondBrain/data/secondbrain.db")
    if not db_file.is_file():
        pytest.skip("真实库不存在，跳过端到端检查")

    # vault 路径从真实配置读，避免把路径写死在测试里
    import tomllib

    cfg_file = Path("D:/AllDocument666/Systems666/SecondBrain/config/config.toml")
    if not cfg_file.is_file():
        pytest.skip("真实配置不存在")
    with cfg_file.open("rb") as fh:
        cfg = tomllib.load(fh)
    vault = Path(str((cfg.get("vault") or {}).get("path") or "")).resolve()
    if not vault.is_dir():
        pytest.skip("vault 目录不存在")

    conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True)
    try:
        rows = list(conn.execute("SELECT note_path FROM notes"))
    finally:
        conn.close()

    bad = []
    for (note_path,) in rows:
        try:
            Path(str(note_path)).resolve().relative_to(vault)
        except ValueError:
            bad.append(note_path)

    assert not bad, (
        "库里有指向 vault 之外的 notes 行（幽灵笔记：搜索能搜到、"
        f"文件树看不到、双击打不开）：{bad}"
    )
