"""截图插入/删除必须只动主正文段（批次 6 第 3 步修的真 bug）。

## 这个 bug 原来长什么样

旧实现：

```python
head, _, tail = body.partition("## 字幕/正文全文")
content, _, source_part = tail.partition("## 来源")
```

`content` 里**带着整个 `## 画面文字（OCR）` 段**（它在正文与来源之间）。
于是：

1. 配图会被插进 OCR 段里 —— 用户看到图片跑到"画面文字"标题下面；
2. 拼回去时 `"\n\n".join(paragraphs)` 把 OCR 段的**标题行**当成普通段落，
   和上一段之间只有一个换行 → 标题失效，OCR 内容混进正文。

两个后果都静默：文件还是合法 markdown，只是结构错了。
现有测试没抓到，因为它只测了**没有 OCR 段**的文档。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.ingest import inbox_doc as D  # noqa: E402

#: 主正文 + OCR 段 + 来源（截图 bug 的最小复现环境）
WITH_OCR = """# 原始内容：截图测试

## 字幕/正文全文
第一段

第二段

## 画面文字（OCR）
画面第一帧
画面第二帧

## 来源
https://x
"""


def _insert(body: str, position: int, ref: str, caption: str = "") -> str:
    """复刻 `insert_screenshot` 的核心逻辑（不碰 DB/文件系统）。

    直接调 `IngestService.insert_screenshot` 需要 SQLite + vault 一整套，
    而这里要验的是**纯字符串变换**。所以用同一个结构层 API 复刻 ——
    如果 `ingest_service` 里的实现换了写法，这份测试不会同步失效，
    但 `test_secondbrain.py::test_screenshot_*` 会兜住真实路径。
    """
    doc = D.parse_body(body)
    paragraphs = doc.transcript.split("\n\n")
    while paragraphs and not paragraphs[0].strip():
        paragraphs.pop(0)
    while paragraphs and not paragraphs[-1].strip():
        paragraphs.pop()

    cap = (caption or "").strip()
    img_md = f"![{cap}]({ref})" if cap else f"![]({ref})"

    idx = position
    if idx < 0 or idx > len(paragraphs):
        idx = len(paragraphs)
    paragraphs.insert(idx, img_md)
    doc.transcript = "\n\n".join(paragraphs)
    return doc.render()


def test_image_goes_into_transcript_not_ocr() -> None:
    """配图必须插入主正文段，不能落到 OCR 段里。"""
    out = _insert(WITH_OCR, 1, "images/a.png", "示意图")

    transcript_at = out.index("## 字幕/正文全文")
    ocr_at = out.index("## 画面文字（OCR）")
    img_at = out.index("![示意图](images/a.png)")

    assert transcript_at < img_at < ocr_at, (
        f"配图位置不对：transcript={transcript_at} img={img_at} ocr={ocr_at}\n{out}"
    )


def test_ocr_section_intact_after_insert() -> None:
    """插完配图，OCR 段的内容一字不差。"""
    out = _insert(WITH_OCR, 0, "images/a.png")
    assert "画面第一帧" in out
    assert "画面第二帧" in out
    # OCR 标题必须仍然是**独立的一行标题**
    assert "\n## 画面文字（OCR）\n" in out


def test_ocr_heading_stays_a_heading() -> None:
    """OCR 标题不能被挤进上一段（旧实现会把它变成普通文本）。

    判据：`## 画面文字（OCR）` 前面必须是空行 —— markdown 里
    标题前没有空行，很多渲染器会把它当上一段的续行。
    """
    out = _insert(WITH_OCR, 0, "images/a.png")
    idx = out.index("## 画面文字（OCR）")
    assert out[:idx].endswith("\n\n"), f"标题前没有空行：{out[max(0, idx - 30) : idx]!r}"


def test_source_section_untouched() -> None:
    out = _insert(WITH_OCR, 0, "images/a.png")
    assert out.rstrip().endswith("https://x")


@pytest.mark.parametrize("position", [-1, 0, 1, 2, 99])
def test_all_positions_keep_ocr(position: int) -> None:
    """任何落点：配图都在主正文段里，OCR 段完整且标题仍是标题。

    **`-1`（追加到末尾）是最容易出错的那个**：旧实现把 OCR 段当成正文的
    最后一段，于是配图被插到 OCR 段**里面**（`## 画面文字` 之后）。
    只断言"OCR 内容还在"抓不到这个 —— 必须断言相对位置。
    """
    out = _insert(WITH_OCR, position, "images/x.png")

    assert "画面第一帧" in out
    assert out.count("## 画面文字（OCR）") == 1

    img_at = out.index("![](images/x.png)")
    ocr_at = out.index("## 画面文字（OCR）")
    assert img_at < ocr_at, (
        f"position={position}：配图落到了 OCR 段里\n{out}"
    )
    # 标题前必须有空行，否则渲染器会把它当成上一段的续行
    assert out[:ocr_at].endswith("\n\n")


def test_remove_only_affects_transcript() -> None:
    """删除配图不能连带删掉 OCR 段里长得像图片的行。

    OCR 识别出的 `![...]()` 罕见但可能（比如截图里本身就是 markdown 教程）。
    """
    body = (
        "# 原始内容：t\n\n"
        "## 字幕/正文全文\n"
        "正文\n\n"
        "![](images/keep.png)\n\n"
        "## 画面文字（OCR）\n"
        "![](images/also-here.png)\n\n"
        "## 来源\nhttps://x\n"
    )
    doc = D.parse_body(body)
    ref = "images/keep.png"
    kept = [
        p
        for p in doc.transcript.split("\n\n")
        if not (p.strip().startswith("![") and ref in p)
    ]
    doc.transcript = "\n\n".join(kept)
    out = doc.render()

    assert ref not in out, "该删的没删"
    assert "images/also-here.png" in out, "OCR 段里的图片被误删"


# --------------------------------------------------------------------------
# 真实路径：走 IngestService（验接线）
# --------------------------------------------------------------------------


def test_real_service_insert_keeps_ocr(tmp_path: Path, monkeypatch) -> None:
    """真 `IngestService.insert_screenshot` + 真文件，确认接线正确。

    上面几条验的是字符串变换；这一条验 `ingest_service` 真的走到了
    结构层（而不是还在用旧的分段逻辑）。
    """
    import app.core.db as db_mod
    import app.services.ingest_service as ingest_mod
    from app.core import vault as vm
    from app.core.db import Database

    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    (home / "vault" / "01_Inbox").mkdir(parents=True)
    db = Database(home / "data" / "secondbrain.db")
    monkeypatch.setattr(db_mod, "_db", db)
    monkeypatch.setattr(ingest_mod, "_ingest", None)

    md = home / "vault" / "01_Inbox" / "2026-11-26-截图.md"
    vm.write_note(
        md,
        {"type": "inbox", "source_url": "https://x", "screenshots": []},
        WITH_OCR,
    )
    # 造一条 items 记录指向它
    db.write(
        lambda conn: conn.execute(
            "INSERT INTO items(source_url, platform, title, status, raw_text, "
            "inbox_path, extractor, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                "https://x", "web", "截图测试", "extracted", "正文",
                md.as_posix(), "manual", "2026-11-26 10:00:00",
            ),
        )
    )
    svc = ingest_mod.IngestService()
    svc.db = db
    item_id = int(db.query_one("SELECT id FROM items LIMIT 1")["id"])  # type: ignore[index]

    svc.insert_screenshot(item_id, 1, "images/a.png", "示意图")

    body = vm.read_note(md).body  # type: ignore[union-attr]
    transcript_at = body.index("## 字幕/正文全文")
    img_at = body.index("![示意图](images/a.png)")
    ocr_at = body.index("## 画面文字（OCR）")
    assert transcript_at < img_at < ocr_at, f"配图跑到 OCR 段去了\n{body}"
    assert "画面第一帧" in body

    svc.remove_screenshot(item_id, 0)
    body2 = vm.read_note(md).body  # type: ignore[union-attr]
    assert "images/a.png" not in body2
    assert "画面第一帧" in body2, "删配图把 OCR 段也删了"

# --------------------------------------------------------------------------
# 第 10 处：PATCH raw_text 的整段重建（真机验证时抓到的）
# --------------------------------------------------------------------------


def test_patch_raw_text_keeps_ocr_and_source() -> None:
    """`PATCH /api/items/{id}` 改正文时，不能把 OCR 段和来源段吃掉。

    ## 这个 bug 原来长什么样

    实现在 `api/routes/items.py::_sync_inbox_meta`：

    ```python
    head = f"# 原始内容：{head_title}\\n\\n"
    body = head + raw_text.strip() + "\\n"
    ```

    整个文件只剩「标题行 + 这段正文」—— OCR 段、`## 来源`、
    用户手写的 `## 我的笔记` 全部消失，**完全静默**（文件仍是合法
    markdown，只是内容没了）。

    这是第 10 处手工拼接，改造时漏掉了；真机脚本里"先 PATCH 再
    manual-fill"的顺序才把它暴露出来。
    """
    src = (
        "# 原始内容：原标题\n\n"
        "## 字幕/正文全文\n旧正文\n\n"
        "## 画面文字（OCR）\n画面第一帧\n\n"
        "## 我的笔记\n手写内容\n\n"
        "## 来源\nhttps://x\n"
    )
    # 复刻 _sync_inbox_meta 的新实现
    doc = D.parse_body(src)
    doc.title = doc.title or "原标题"
    doc.with_transcript("新的正文")
    out = doc.render()

    assert "新的正文" in out
    assert "旧正文" not in out
    assert "画面第一帧" in out, "OCR 段被吃掉"
    assert "手写内容" in out, "用户自己的段落被吃掉"
    assert "https://x" in out, "来源段被吃掉"
    assert out.startswith("# 原始内容：原标题"), "标题不能变空"


def test_old_sync_impl_would_lose_everything() -> None:
    """确认旧实现确实会丢内容（证明上面的用例不是假绿）。"""
    src = (
        "# 原始内容：原标题\n\n"
        "## 字幕/正文全文\n旧正文\n\n"
        "## 画面文字（OCR）\n画面第一帧\n\n"
        "## 来源\nhttps://x\n"
    )
    # 旧实现
    old_head = "# 原始内容：原标题\n\n"
    old_body = old_head + "新的正文" + "\n"

    assert "画面第一帧" not in old_body, "旧实现居然保住了 OCR？那这个 bug 不存在"
    assert "https://x" not in old_body
    # 新实现保住了
    doc = D.parse_body(src)
    doc.with_transcript("新的正文")
    assert "画面第一帧" in doc.render()
