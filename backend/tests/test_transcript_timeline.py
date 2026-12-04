"""批次 3：A 层 md 的时间轴正文（渲染 / 剥离 / 分段拼接）。

这组用例防的都是"静默丢失"型回归 —— 时间轴被抹掉之后，搜索照样命中、
字数照样是纯文本的长度，只有打开 md 才看得出少了东西。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.tokenizer import fts_payload  # noqa: E402
from app.core.transcript import (  # noqa: E402
    TranscriptSegment as Seg,
    drop_section,
    has_timeline,
    render_timeline,
    splice_section,
    strip_timestamps,
)

BODY = (
    "# 原始内容：演示\n\n"
    "![[abc.mp3]]\n\n"
    "## 字幕/正文全文\n（等待本地视频转写）\n\n"
    "## 来源\nhttps://example.com/v\n"
)


def test_render_timeline_one_line_per_segment() -> None:
    """每段一行、带列表符号：裸行会被 markdown 渲染成同一段落。"""
    segs = [Seg(0, 1.8, "空气的威力有多大呢?"), Seg(8.4, 12, "他叫赵凯")]
    text = render_timeline(segs)
    assert text.splitlines() == [
        "- [00:00] 空气的威力有多大呢?",
        "- [00:08] 他叫赵凯",
    ]


def test_render_timeline_supports_dict_rows() -> None:
    """pipeline 里的 result.segments 是 dict（不是 TranscriptSegment）。"""
    text = render_timeline([{"start": 75, "end": 80, "text": "第二分钟"}])
    assert text == "- [01:15] 第二分钟"


def test_render_timeline_hour_scale() -> None:
    """超过 1 小时用 h:mm:ss，且剥离正则必须认得这种格式。"""
    text = render_timeline([Seg(3725, 3730, "末尾")])
    assert text == "- [01:02:05] 末尾"
    assert strip_timestamps(text) == "末尾"


def test_render_timeline_flattens_inner_newlines() -> None:
    """段内换行要压平：否则会拆出第二条没有时间码的行。"""
    text = render_timeline([{"start": 3, "end": 5, "text": "第一句\n第二句"}])
    assert text == "- [00:03] 第一句 第二句"


def test_render_timeline_falls_back_to_plain() -> None:
    """字幕直落 / 平台文案没有分段 → 原样用纯文本，调用方不用分支。"""
    assert render_timeline(None, "平台给的一段文案") == "平台给的一段文案"
    assert render_timeline([], "平台给的一段文案") == "平台给的一段文案"
    # 有分段但全是空文本时也不能返回空串
    assert render_timeline([{"start": 0, "text": "   "}], "兜底") == "兜底"


def test_strip_timestamps_keeps_body_text() -> None:
    raw = "- [00:00] 空气的威力有多大呢?\n- [01:02:05] 末尾"
    assert strip_timestamps(raw) == "空气的威力有多大呢?\n末尾"


def test_strip_timestamps_ignores_inline_reference() -> None:
    """正文中间提到的 `[00:00]`（用户自己写的）不能被当成时间码删掉。"""
    note = "这里引用了 [00:00] 这个时间点，值得回看"
    assert strip_timestamps(note) == note


def test_strip_timestamps_keeps_plain_list() -> None:
    """普通列表项（没有时间码）不受影响 —— 别把用户的列表删了。"""
    note = "- 第一条\n- 第二条"
    assert strip_timestamps(note) == note


def test_fts_payload_drops_time_tokens() -> None:
    """`[00:00]` 会分词成 `00`/`35`，让「搜 00」命中所有视频笔记。"""
    payload = fts_payload("- [00:00] 神经员\n- [12:35] 提到神经员")
    tokens = payload.split()
    assert "00" not in tokens
    assert "12" not in tokens
    assert "35" not in tokens
    assert "神经" in tokens


def test_splice_section_replaces_only_its_own_block() -> None:
    """ASR 写时间轴、OCR 写画面文字，两次重写正文互不覆盖。"""
    body = splice_section(BODY, "字幕/正文全文", "- [00:00] 第一句")
    body = splice_section(body, "画面文字（OCR）", "画面一行")
    assert "- [00:00] 第一句" in body
    assert "画面一行" in body
    # 来源段必须在最后，且只有一个
    assert body.index("## 画面文字（OCR）") < body.index("## 来源")
    assert body.count("## 来源") == 1


def test_splice_section_is_idempotent() -> None:
    """OCR 重试不能叠两份画面文字。"""
    once = splice_section(BODY, "画面文字（OCR）", "画面一行")
    twice = splice_section(once, "画面文字（OCR）", "画面一行")
    assert once == twice
    assert twice.count("## 画面文字（OCR）") == 1


def test_splice_section_preserves_timeline_after_ocr() -> None:
    """这条是批次 3 的核心回归：OCR 曾经用 raw_text 重建整个正文段，
    时间轴被无提示地换成纯文本。"""
    body = splice_section(BODY, "字幕/正文全文", "- [00:00] 第一句\n- [00:08] 第二句")
    body = splice_section(body, "画面文字（OCR）", "工具栏 图层面板")
    assert "[00:00]" in body and "[00:08]" in body
    assert "工具栏 图层面板" in body


def test_splice_section_keeps_ocr_when_asr_retries() -> None:
    """重试 ASR 不能把 OCR 段删掉（旧实现用 partition('## 来源') 整体重建）。"""
    body = splice_section(BODY, "字幕/正文全文", "- [00:00] 旧")
    body = splice_section(body, "画面文字（OCR）", "画面一行")
    body = splice_section(body, "字幕/正文全文", "- [00:00] 新")
    assert "- [00:00] 新" in body
    assert "画面一行" in body


def test_splice_section_inserts_before_source() -> None:
    """段不存在时插到 `## 来源` 之前，不能追加到 URL 后面。"""
    body = splice_section(BODY, "画面文字（OCR）", "画面一行")
    assert body.index("## 画面文字（OCR）") < body.index("## 来源")


def test_drop_section_removes_whole_block() -> None:
    body = splice_section(BODY, "画面文字（OCR）", "画面一行")
    cleaned = drop_section(body, "画面文字（OCR）")
    assert "画面一行" not in cleaned
    assert "## 字幕/正文全文" in cleaned
    assert cleaned.count("## 来源") == 1


def test_drop_section_noop_when_missing() -> None:
    assert drop_section(BODY, "画面文字（OCR）") == BODY


def test_has_timeline() -> None:
    assert has_timeline("- [00:00] 一句")
    assert not has_timeline("（等待本地视频转写）")
    # 只有正文中间的引用不算时间轴正文
    assert not has_timeline("前文 [00:00] 后文")


def test_asr_config_default_is_on() -> None:
    """默认必须开 —— 视频笔记的价值就是能定位到秒。

    关掉只影响新采集的正文渲染；raw_text / FTS / 向量都是纯文本，
    所以随时可以关，不用回滚数据（见 ASRConfig.timestamp_body 注释）。
    """
    from app.core.config import ASRConfig

    assert ASRConfig().timestamp_body is True
