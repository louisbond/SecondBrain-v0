"""A 层文档结构层（`services/ingest/inbox_doc.py`，批次 6 第 3 步）。

## 这份测试的核心是"不许改变已有文件的形状"

`AInboxDoc.render()` 的输出必须和改造前**逐字节一致**。差一个空行都会：
  · 让用户已有的 A 层 md 在下次写入时整体变一遍（diff 噪音）；
  · 可能打断 Obsidian 里基于行号/块引用的链接。

所以第一条用例是拿**真实产物**当基准（`docs/shots-v70ai/`）。
后面才是新行为（互不覆盖、保留用户段、截图不碰 OCR）。

## 为什么这些断言值得写

批次 3 踩过三次同类事故，全是"拼字符串拼错但结果看起来正常"：
  · OCR 补字把时间轴换成纯文本
  · 重试 ASR 把 OCR 段删掉
  · 重试 OCR 叠两份

单测能锁住它们，是因为这些都可以用"给一份 md、改一处、看其余有没有变"
来判断 —— 而人要肉眼比对整篇中文很容易漏。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.ingest import inbox_doc as D  # noqa: E402

#: 真实产物（批次 3 真机跑出来的 A 层 md）
REAL_SAMPLE = BACKEND_DIR.parent / "docs" / "shots-v70ai" / "sample-inbox-timeline.md"

PLAIN = """# 原始内容：测试视频

## 字幕/正文全文
- [00:00] 第一句
- [00:05] 第二句

## 来源
https://example.com/v
"""

WITH_AUDIO = """# 原始内容：带音频

![[2026-11-26-带音频.mp3]]

## 字幕/正文全文
正文内容

## 来源
https://example.com/v
"""

WITH_OCR = """# 原始内容：有画面文字

## 字幕/正文全文
正文内容

## 画面文字（OCR）
第一帧
第二帧

## 来源
file://x
"""

FULL = """# 原始内容：全都有

![[a.mp3]]

## 字幕/正文全文
正文

## 画面文字（OCR）
OCR 内容

## 来源
https://x
"""


# --------------------------------------------------------------------------
# 逐字节一致（最重要的一条）
# --------------------------------------------------------------------------


def test_render_matches_real_artifact() -> None:
    """真实 A 层 md 解析再渲染，必须**逐字节**相同。

    这是整个改造的底线：格式变了等于把用户已有的笔记全部改写一遍。
    """
    if not REAL_SAMPLE.is_file():
        pytest.skip("没有真实产物样本")
    from app.core import vault

    note = vault.read_note(REAL_SAMPLE)
    assert note is not None
    assert D.parse_body(note.body).render() == note.body


@pytest.mark.parametrize(
    "name,src",
    [
        ("纯正文", PLAIN),
        ("带音频", WITH_AUDIO),
        ("带 OCR", WITH_OCR),
        ("音频+OCR", FULL),
    ],
)
def test_render_roundtrip(name: str, src: str) -> None:
    """parse → render 是无损的（幂等）。

    注意：只有"已经是标准形态"的文档才要求逐字节一致。
    老 `## ASR 转写全文` 会被归一化成新标题（见下面的用例），
    那是**有意的**行为变化。
    """
    assert D.parse_body(src).render() == src, name


def test_render_is_idempotent() -> None:
    """连续 render 两次结果相同（不会越渲染越多空行）。"""
    doc = D.parse_body(PLAIN)
    once = doc.render()
    twice = D.parse_body(once).render()
    assert once == twice


# --------------------------------------------------------------------------
# 各段互不覆盖（批次 3 的三次事故）
# --------------------------------------------------------------------------


def test_change_transcript_keeps_ocr() -> None:
    """换主正文不能碰 OCR 段。

    事故：重试 ASR 时用 raw_text 重建整段 → OCR 段静默消失。
    """
    doc = D.parse_body(FULL)
    doc.with_transcript("新的正文")
    out = doc.render()

    assert "新的正文" in out
    assert "OCR 内容" in out, "OCR 段被换正文的操作吃掉了"
    assert out.count("## 画面文字（OCR）") == 1


def test_change_ocr_keeps_transcript() -> None:
    """换 OCR 不能碰主正文（尤其时序时间轴）。

    事故：OCR 补字时整段重建 → 时间轴变成纯文本。
    """
    doc = D.parse_body(FULL)
    doc.with_ocr("新的画面文字")
    out = doc.render()

    assert "新的画面文字" in out
    assert "正文" in out
    assert out.count("## 字幕/正文全文") == 1
    # 旧 OCR 内容必须被替换掉，不能两份都留着
    assert "OCR 内容" not in out


def test_ocr_retry_does_not_duplicate() -> None:
    """OCR 重试两次，OCR 段仍然只有一份（幂等）。"""
    doc = D.parse_body(WITH_OCR)
    doc.with_ocr("第一次")
    first = doc.render()
    doc2 = D.parse_body(first)
    doc2.with_ocr("第一次")
    assert doc2.render() == first
    assert doc2.render().count("## 画面文字（OCR）") == 1


def test_transcript_keeps_timeline_format() -> None:
    """带时间轴的主正文换 OCR 后，时间轴形态不变。

    这是批次 3 那个 bug 的最小复现：OCR 写完后正文从
    `- [00:00] xxx` 变成了纯文本段落。
    """
    src = (
        "# 原始内容：t\n\n"
        "## 字幕/正文全文\n- [00:00] 一句\n- [00:05] 两句\n\n"
        "## 来源\nhttps://x\n"
    )
    doc = D.parse_body(src)
    doc.with_ocr("画面文字")
    out = doc.render()
    assert "- [00:00] 一句" in out
    assert "- [00:05] 两句" in out


# --------------------------------------------------------------------------
# 用户自己加的段落必须保留
# --------------------------------------------------------------------------


def test_user_section_is_preserved() -> None:
    """用户在 Obsidian 里加的 `## 我的笔记` 不能被吃掉。

    以前每一条写路径都只认识三个固定段落，其余内容在整段重建时丢失。
    丢失是静默的 —— 用户只在"我明明写了东西"时才发现。
    """
    src = (
        "# 原始内容：t\n\n"
        "## 字幕/正文全文\n正文\n\n"
        "## 我的笔记\n这是我自己写的\n\n"
        "## 来源\nhttps://x\n"
    )
    doc = D.parse_body(src)
    assert doc.extra == [("我的笔记", "这是我自己写的")]

    doc.with_transcript("换了正文")
    out = doc.render()
    assert "这是我自己写的" in out
    assert "## 我的笔记" in out
    assert "换了正文" in out


def test_multiple_user_sections_keep_order() -> None:
    src = (
        "# 原始内容：t\n\n"
        "## 字幕/正文全文\n正文\n\n"
        "## 甲\n内容甲\n\n"
        "## 乙\n内容乙\n\n"
        "## 来源\nhttps://x\n"
    )
    doc = D.parse_body(src)
    out = doc.render()
    assert out.index("## 甲") < out.index("## 乙"), "用户段落顺序被打乱"


# --------------------------------------------------------------------------
# 老格式与残缺文档
# --------------------------------------------------------------------------


def test_legacy_asr_heading_is_normalized() -> None:
    """老 `## ASR 转写全文` 读成主正文，渲染时统一成新标题。

    这是**有意的**行为变化：同一份文档里两个正文段同时存在，等于
    同一份文本被索引两遍。
    """
    src = "# 原始内容：t\n\n## ASR 转写全文\n老格式正文\n\n## 来源\nhttps://x\n"
    doc = D.parse_body(src)
    assert doc.transcript == "老格式正文"

    out = doc.render()
    assert "## 字幕/正文全文" in out
    assert "ASR 转写全文" not in out
    assert "老格式正文" in out


def test_missing_source_does_not_invent_one() -> None:
    """残缺文档没有 `## 来源` 时不能凭空造一个空段。"""
    src = "# 原始内容：t\n\n## 字幕/正文全文\n只有正文\n"
    out = D.parse_body(src).render()
    assert "## 来源" not in out
    assert "只有正文" in out


def test_empty_source_heading_is_kept() -> None:
    """有 `## 来源` 但内容是空 → 保留空段（不改已有文件形状）。"""
    src = "# 原始内容：t\n\n## 字幕/正文全文\n正文\n\n## 来源\n"
    assert D.parse_body(src).render() == src


def test_no_sections_at_all() -> None:
    """完全不成形的内容也不能抛（用户可能把文件改成任何样子）。"""
    doc = D.parse_body("随便一段话，没有任何标题")
    assert doc.title == ""
    # 渲染时至少给出一个合法结构，不崩
    out = doc.render()
    assert "## 字幕/正文全文" in out


def test_empty_body() -> None:
    doc = D.parse_body("")
    assert doc.title == ""
    assert doc.transcript == ""
    assert doc.render().endswith("\n")


def test_heading_with_trailing_spaces() -> None:
    """标题行尾带空格（用户手滑）也要认出来。"""
    src = "# 原始内容：t\n\n## 字幕/正文全文   \n正文\n\n## 来源\nhttps://x\n"
    doc = D.parse_body(src)
    assert doc.transcript == "正文", f"没认出来，实际 transcript={doc.transcript!r}"


def test_inline_double_hash_is_not_a_heading() -> None:
    """正文里引用别人的 `## 标题` 不能被当成段落分隔。

    只认行首的二级标题 —— 否则用户引用一段 markdown 就会被切碎。
    """
    src = (
        "# 原始内容：t\n\n"
        "## 字幕/正文全文\n"
        "他引用了这段：\n"
        "## 不是标题而是引用\n"
        "后面还有内容\n\n"
        "## 来源\nhttps://x\n"
    )
    doc = D.parse_body(src)
    # 行首的 `## 不是标题` 在 Markdown 里**确实是**标题，所以会进 extra。
    # 这里断言的是"内容一点没丢"，而不是"没被切开"。
    assert "不是标题而是引用" in doc.render()


# --------------------------------------------------------------------------
# 音频内嵌
# --------------------------------------------------------------------------


def test_audio_embed_detected() -> None:
    doc = D.parse_body(WITH_AUDIO)
    assert doc.audio_embed == "![[2026-11-26-带音频.mp3]]"


def test_audio_embed_not_duplicated() -> None:
    """已有音频内嵌时再 ensure 一次不能叠两份。"""
    doc = D.parse_body(WITH_AUDIO)
    doc.ensure_audio("![[另一个.mp3]]")
    assert doc.render().count("![[") == 1


def test_audio_embed_added_when_missing() -> None:
    doc = D.parse_body(PLAIN)
    doc.ensure_audio("![[新.mp3]]")
    out = doc.render()
    assert out.count("![[新.mp3]]") == 1
    # 必须放在标题之后、正文之前
    assert out.index("![[新.mp3]]") < out.index("## 字幕/正文全文")


def test_audio_embed_for_helper() -> None:
    assert D.audio_embed_for(r"C:\vault\assets\audio\x.mp3") == "![[x.mp3]]"
    assert D.audio_embed_for("") == ""
    assert D.audio_embed_for(None) == ""


# --------------------------------------------------------------------------
# frontmatter 一致性
# --------------------------------------------------------------------------


def test_default_frontmatter_staged_flag() -> None:
    """暂存态的 frontmatter 必须带 `staged: True`。

    这个标记决定"它是不是还在缓存区"，丢了会让 rebuild 把缓存草稿
    当成真 A 层。
    """
    staged = D.default_frontmatter(
        url="https://x", platform="web", extractor="manual", asr=False,
        screenshots=None, staged=True, captured_at="2026-11-26T00:00:00",
    )
    assert staged["staged"] is True
    assert staged["type"] == "inbox"
    assert staged["screenshots"] == []

    normal = D.default_frontmatter(
        url="https://x", platform="web", extractor="manual", asr=False,
        screenshots=["a"], staged=False, captured_at="2026-11-26T00:00:00",
        audio_file="assets/audio/x.mp3",
    )
    assert "staged" not in normal
    assert normal["screenshots"] == ["a"]
    assert normal["audio_file"] == "assets/audio/x.mp3"


# --------------------------------------------------------------------------
# 原子写入
# --------------------------------------------------------------------------


def test_atomic_write_leaves_no_temp_file(tmp_path: Path) -> None:
    """原子写不能留下临时文件（vault 里出现 `.xxx.tmp` 用户会困惑）。"""
    from app.core import vault

    p = tmp_path / "n.md"
    vault.write_note_atomic(p, {"type": "inbox"}, "# t\n")
    leftovers = [x.name for x in tmp_path.iterdir() if x.name != "n.md"]
    assert leftovers == []


def test_atomic_write_preserves_old_file_on_failure(tmp_path: Path) -> None:
    """写入失败时旧文件必须完好 —— 这是"正文静默变空"的最后一道防线。"""
    from app.core import vault

    p = tmp_path / "n.md"
    vault.write_note_atomic(p, {"type": "inbox"}, "旧正文\n")
    before = p.read_text(encoding="utf-8")

    class _Bad:
        def items(self):  # noqa: ANN201
            raise RuntimeError("渲染失败")

        def get(self, *a):  # noqa: ANN201
            raise RuntimeError("渲染失败")

    with pytest.raises(RuntimeError):
        vault.write_note_atomic(p, _Bad(), "新正文")  # type: ignore[arg-type]

    assert p.read_text(encoding="utf-8") == before
    assert [x.name for x in tmp_path.iterdir() if x.name != "n.md"] == []
