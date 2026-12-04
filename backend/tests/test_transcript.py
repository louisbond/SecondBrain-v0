"""移植自 VideoToNo 的转录质量守卫与字幕解析测试。

RED 阶段：这些用例描述"搬过来后应该具备的能力"，
此时 app/core/transcript.py 尚不存在，测试必然失败。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.transcript import (  # noqa: E402
    TranscriptSegment as Seg,
    chunk_segments,
    format_srt_timestamp,
    format_timestamp,
    parse_subtitle_payload,
    segments_to_srt,
    transcript_quality,
)


def test_format_timestamp():
    assert format_timestamp(0) == "00:00"
    assert format_timestamp(65.5) == "01:05"
    assert format_timestamp(3661) == "01:01:01"


def test_format_srt_timestamp_uses_comma():
    assert format_srt_timestamp(1.5) == "00:00:01,500"
    assert format_srt_timestamp(3661.25) == "01:01:01,250"


def test_segments_to_srt():
    segs = [Seg(0, 1.5, "你好"), Seg(61, 62.25, "世界")]
    srt = segments_to_srt(segs)
    assert "00:00:00,000 --> 00:00:01,500" in srt
    assert "00:01:01,000 --> 00:01:02,250" in srt
    assert srt.startswith("1\n")
    assert "2\n" in srt


def test_parse_srt():
    payload = "1\n00:00:01,000 --> 00:00:02,500\n第一行\n第二行\n\n2\n00:01:00,000 --> 00:01:01,000\n下一句\n"
    segs = parse_subtitle_payload(payload, "srt")
    assert len(segs) == 2
    assert segs[0].start == 1.0
    assert segs[0].end == 2.5
    assert segs[0].text == "第一行 第二行"


def test_parse_vtt_strips_tags_and_entities():
    payload = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<c>你好</c> &amp; 世界\n"
    segs = parse_subtitle_payload(payload, "vtt")
    assert len(segs) == 1
    assert "你好" in segs[0].text
    assert "&" in segs[0].text
    assert "<c>" not in segs[0].text


def test_parse_bilibili_json():
    payload = '{"body":[{"from":1.2,"to":3.4,"content":"测试字幕"}]}'
    segs = parse_subtitle_payload(payload, "json")
    assert len(segs) == 1
    assert segs[0].start == 1.2
    assert segs[0].text == "测试字幕"


def test_parse_whisper_json():
    payload = '{"events":[{"tStartMs":1000,"dDurationMs":2000,"segs":[{"utf8":"hello"}]}]}'
    segs = parse_subtitle_payload(payload, "json")
    assert len(segs) == 1
    assert segs[0].start == 1.0
    assert segs[0].end == 3.0
    assert segs[0].text == "hello"


def test_parse_normalizes_empty_and_negative():
    payload = "1\n00:00:05,000 --> 00:00:03,000\n   <b>  </b>  \n\n2\n00:00:06,000 --> 00:00:07,000\n有效\n"
    segs = parse_subtitle_payload(payload, "srt")
    assert len(segs) == 1
    assert segs[0].start == 6.0
    # end < start 被夹到 start
    assert segs[0].end >= segs[0].start


def test_unsupported_format_raises():
    import pytest

    with pytest.raises(ValueError):
        parse_subtitle_payload("x", "doc")


def test_quality_guard_detects_whisper_loop():
    # 典型 Whisper 循环乱码：几乎没有中文 + 大量单字母/X
    segs = [Seg(i * 2, i * 2 + 1.5, "X, C, A, X, X. X.X, XC, XK") for i in range(12)]
    result = transcript_quality(segs, duration=30.0)
    assert result["suspicious"] is True
    assert result["suspicion"] and "连续" in str(result["suspicion"])


def test_quality_guard_does_not_flag_normal_chinese():
    segs = [Seg(i * 5, i * 5 + 4, "今天我们讨论知识管理的方法与实践") for i in range(12)]
    result = transcript_quality(segs, duration=60.0)
    assert result["suspicious"] is False
    assert result["characters"] > 0
    assert result["insufficient"] is False


def test_quality_guard_does_not_flag_english():
    # 英文视频里的英文段是正常内容，不能按"没有中文"判噪
    segs = [Seg(i * 5, i * 5 + 4, "This is a normal English sentence about design") for i in range(12)]
    result = transcript_quality(segs, duration=60.0)
    assert result["suspicious"] is False


def test_quality_guard_flags_insufficient_coverage():
    # 120 秒里只有 1 段 2 秒 → 覆盖率低 + 字符率低
    segs = [Seg(0, 2, "你好")]
    result = transcript_quality(segs, duration=120.0)
    assert result["insufficient"] is True
    assert result["speech_coverage"] < 0.25


def test_quality_guard_zero_duration():
    result = transcript_quality([Seg(0, 1, "测试")], duration=0)
    assert result["speech_coverage"] == 0.0
    assert result["insufficient"] is False


def test_chunk_segments_respects_budget():
    segs = [Seg(i, i + 1, "字" * 100) for i in range(20)]
    chunks = chunk_segments(segs, max_characters=1000)
    assert len(chunks) >= 2
    # 每块净字数不超预算（含时间戳开销）
    for chunk in chunks:
        assert sum(len(s.text) + 32 for s in chunk) <= 1000


def test_chunk_segments_rejects_tiny_budget():
    import pytest

    with pytest.raises(ValueError):
        chunk_segments([], max_characters=100)
