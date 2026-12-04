"""转录质量守卫与字幕解析（移植自 VideoToNo 1.4.8 的 transcript.py）。

为什么移植这两个能力：
1. 质量守卫 —— Whisper 系在 CPU 上偶发解码退化，输出「X, C, A, X, X. X.X」
   这类重复乱码。若不检测，用户会静默拿到一份烂稿还以为是视频本身如此。
   这里检测"连续成片"的噪声，避免把中文视频里的英文术语段误判成坏转录。
2. 字幕解析 —— 统一 SRT / VTT / B站 JSON / Whisper JSON 四种格式为分段，
   供 SRT 导入、时间轴导航、分段笔记共用一套数据形态。

与 VideoToNo 原版的差异：
- 类名 TranscriptSegment → Seg 在测试里别名，实际类仍叫 TranscriptSegment；
- 去掉了原版对 it 仓库路径的依赖，改为纯标准库实现；
- 增加严格类型标注，符合 SecondBrain 的 mypy 配置。
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class TranscriptSegment:
    start: float
    end: float
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def format_timestamp(seconds: float) -> str:
    """人类可读的 MM:SS 或 HH:MM:SS（供提示语用）。"""
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_srt_timestamp(seconds: float) -> str:
    """SRT 时间格式 HH:MM:SS,mmm —— 毫秒位用逗号，不是小数点。"""
    total = max(0.0, float(seconds))
    hours = int(total // 3600)
    minutes = int((total % 3600) // 60)
    secs = int(total % 60)
    millis = int(round((total - int(total)) * 1000))
    if millis >= 1000:
        millis = 999
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def segments_to_prompt(segments: Sequence[TranscriptSegment]) -> str:
    """分段转带时间轴的提示文本（供分段笔记用）。"""
    return "\n".join(
        f"[{format_timestamp(s.start)}] {s.text}" for s in segments if s.text.strip()
    )


# -- A 层 md 的时间轴正文（批次 3）---------------------------------------
#
# **为什么单独一小组函数**：md 正文（给人看，每行带 `[mm:ss]`）和检索载荷
# （给 FTS / 向量，必须纯文本）是两套东西。以前它们共用一个字符串，于是
# 任何"重写正文"的地方（ASR 收尾、OCR 补字、手工补齐）都会把时间轴静默
# 抹掉 —— 抹掉之后照样搜得到、看不出区别，属于最难查的一类丢失。
#
# 现在的规则：渲染只走 `render_timeline()`，剥离只走 `strip_timestamps()`，
# 三处重写正文都调 `splice_section()`，各写各的 `## 段`，互不覆盖。

# 行首时间码。同时吃掉列表符号 —— `- [00:00] xxx` 剥离后就是 `xxx`。
# 只匹配行首，正文中间引用的 `[00:00]`（用户自己写的）不受影响。
TS_PREFIX_RE = re.compile(
    r"(?m)^[ \t]*(?:[-*+][ \t]+)?\[\d{1,2}:\d{2}(?::\d{2})?\][ \t]*"
)


def _seg_start(seg: Any) -> float:
    if isinstance(seg, dict):
        return float(seg.get("start") or 0)
    return float(getattr(seg, "start", 0) or 0)


def _seg_text(seg: Any) -> str:
    raw = seg.get("text") if isinstance(seg, dict) else getattr(seg, "text", "")
    # 段内换行必须压平：多行会把一条时间轴拆成两条，第二条没有时间码。
    return " ".join(str(raw or "").split())


def render_timeline(segments: Iterable[Any] | None, plain: str = "") -> str:
    """带时间戳的分段 → md 正文里的时间轴列表。

    **每段一行，不合并**。实测一条 9 分钟视频 318 段 / 3314 字，按 60 字合并
    只剩 55 行，但定位精度从秒掉到十几秒 —— 这个功能的价值就是「能点到秒」，
    宁可碎一点。（`merge_segment_lines` 是给提示语用的，别混用。）

    用 `- ` 列表而不是裸行：markdown 里单个换行会被渲染成空格，
    `[00:00] A\\n[00:08] B` 在预览里会糊成一行；列表项天然换行，
    也不依赖行尾两个空格的硬换行。

    `segments` 为空（字幕直落、平台文案）时退回 `plain`，调用方不用分支。
    """
    lines: list[str] = []
    for seg in segments or []:
        text = _seg_text(seg)
        if not text:
            continue
        lines.append(f"- [{format_timestamp(_seg_start(seg))}] {text}")
    return "\n".join(lines) if lines else (plain or "")


def strip_timestamps(text: str) -> str:
    """去掉行首 `- [mm:ss]`，给 FTS / 向量 / 摘要用。

    必须做这一步：实测 `[00:00]` 经分词会产出 `00`、`08`、`35` 这类纯数字
    token，让「搜 00」命中所有视频笔记。
    """
    if not text:
        return text
    return TS_PREFIX_RE.sub("", text)


def has_timeline(text: str) -> bool:
    """正文里是否已有时间轴行（判断「要不要按行处理」）。"""
    return bool(text) and TS_PREFIX_RE.search(text) is not None


def _heading_re(heading: str) -> re.Pattern[str]:
    return re.compile(rf"(?m)^##[ \t]+{re.escape(heading)}[ \t]*$")


def _next_heading(text: str) -> int:
    """下一个 `## ` 段的起始位置；没有则 -1。"""
    match = re.search(r"(?m)^##[ \t]+\S", text)
    return match.start() if match else -1


def splice_section(body: str, heading: str, content: str) -> str:
    """把 `## {heading}` 段的内容换成 `content`；段不存在时插到 `## 来源` 前。

    A 层 md 的结构固定：`# 原始内容` / `## 字幕/正文全文` /
    `## 画面文字（OCR）`（可选）/ `## 来源`。以前 ASR 与 OCR 各自用
    `partition("## 来源")` 重建整段，谁后写谁覆盖：OCR 补字把时间轴换成
    纯文本，重试 ASR 又把 OCR 段删掉。改成分段替换后互不干扰。

    幂等：同样内容重复调用结果一致（OCR 重试不会叠两份）。
    """
    content = (content or "").strip("\n")
    block = f"## {heading}\n{content}\n"
    match = _heading_re(heading).search(body)
    if match is None:
        index = body.find("## 来源")
        if index >= 0:
            head = body[:index].rstrip("\n")
            return f"{head}\n\n{block}\n{body[index:]}"
        return body.rstrip("\n") + f"\n\n{block}"

    head = body[: match.start()]
    after = body[match.end() :]
    nxt = _next_heading(after)
    tail = after[nxt:] if nxt >= 0 else ""
    if tail:
        return f"{head}{block}\n{tail}"
    return f"{head}{block}"


def drop_section(body: str, heading: str) -> str:
    """删掉整段 `## {heading}`（用于把旧 OCR 段从 raw_text 里清掉再重写）。"""
    match = _heading_re(heading).search(body)
    if match is None:
        return body
    head = body[: match.start()]
    after = body[match.end() :]
    nxt = _next_heading(after)
    tail = after[nxt:] if nxt >= 0 else ""
    joined = f"{head}{tail}"
    return joined.rstrip("\n") + "\n" if joined.strip() else ""


def segments_to_srt(segments: Sequence[TranscriptSegment]) -> str:
    """分段 → SRT 文本，空文本跳过，序号连续。"""
    blocks: list[str] = []
    index = 1
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        blocks.append(
            f"{index}\n{format_srt_timestamp(seg.start)} --> {format_srt_timestamp(seg.end)}\n{text}\n"
        )
        index += 1
    return "\n".join(blocks)


def merge_segment_lines(
    segments: Sequence[TranscriptSegment], max_characters: int = 120
) -> list[TranscriptSegment]:
    """把过短的分段合并到可读长度，避免逐句碎成几十行。"""
    if not segments:
        return []
    merged: list[TranscriptSegment] = []
    group: list[TranscriptSegment] = []
    size = 0
    for seg in segments:
        if group and size + len(seg.text) > max_characters:
            merged.append(_merge_group(group))
            group, size = [], 0
        group.append(seg)
        size += len(seg.text)
    if group:
        merged.append(_merge_group(group))
    return merged


def _merge_group(group: Sequence[TranscriptSegment]) -> TranscriptSegment:
    return TranscriptSegment(
        start=group[0].start,
        end=group[-1].end,
        text="".join(s.text for s in group),
    )


def chunk_segments(
    segments: Sequence[TranscriptSegment],
    max_characters: int = 14_000,
    *,
    include_timestamp_overhead: bool = True,
) -> list[list[TranscriptSegment]]:
    """按字符预算切块，保持段边界不被切断。"""
    if max_characters < 500:
        raise ValueError("max_characters must be at least 500")
    overhead = 32 if include_timestamp_overhead else 0
    chunks: list[list[TranscriptSegment]] = []
    current: list[TranscriptSegment] = []
    current_size = 0
    for seg in segments:
        line_size = len(seg.text) + overhead
        if current and current_size + line_size > max_characters:
            chunks.append(current)
            current, current_size = [], 0
        current.append(seg)
        current_size += line_size
    if current:
        chunks.append(current)
    return chunks


_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_LATIN_LETTER_RE = re.compile(r"[A-Za-z]")
_WORD_RE = re.compile(r"[A-Za-z]+")
_TIMING_RE = re.compile(
    r"(?P<start>\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})\s*-->\s*"
    r"(?P<end>\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})"
)
_TAG_RE = re.compile(r"<[^>]+>")


def _segment_is_strong_noise(text: str) -> bool:
    """强噪声：单字母/X 堆砌，正常英文口播几乎不会长这样。"""
    compact = re.sub(r"\s+", "", text)
    if len(compact) < 6:
        return False
    letters = _LATIN_LETTER_RE.findall(compact)
    if len(letters) / len(compact) < 0.35:
        return False
    x_ratio = sum(1 for ch in letters if ch.lower() == "x") / max(1, len(letters))
    tokens = _WORD_RE.findall(text)
    single_ratio = sum(1 for tok in tokens if len(tok) == 1) / max(1, len(tokens))
    return x_ratio >= 0.15 or (single_ratio >= 0.35 and len(tokens) >= 6)


def _segment_looks_noisy(text: str) -> bool:
    """单段是否像解码退化后的乱码/重复，而不是正常口播。"""
    compact = re.sub(r"\s+", "", text)
    if len(compact) < 6:
        return False
    letters = _LATIN_LETTER_RE.findall(compact)
    cjk = _CJK_RE.findall(compact)
    cjk_ratio = len(cjk) / len(compact)
    latin_ratio = len(letters) / len(compact)
    if cjk_ratio < 0.05 and latin_ratio >= 0.35 and _segment_is_strong_noise(text):
        return True
    unique_ratio = len(set(compact)) / len(compact)
    return len(compact) >= 40 and unique_ratio < 0.15


def _suspicious_transcript(
    segments: Sequence[TranscriptSegment], duration: float
) -> tuple[bool, str | None]:
    """找连续成片的噪声段；单段毛刺不判死，中文视频里的英文术语段也不判死。"""
    if duration <= 0 or not segments:
        return False, None
    overall = "".join(s.text for s in segments)
    if not overall:
        return False, None
    # 英文视频的英文段是正常内容，不能按"没有中文"判噪；
    # 但强噪声（大量单字母/X 堆砌）即使整体无中文也要抓 ——
    # 那不是英文口播，是解码退化。先数强噪声段，再决定要不要豁免。
    strong_noise = [s for s in segments if _segment_is_strong_noise(s.text)]
    if len(_CJK_RE.findall(overall)) / len(overall) < 0.15 and len(strong_noise) < 3:
        return False, None

    runs: list[list[TranscriptSegment]] = []
    current: list[TranscriptSegment] = []
    for seg in segments:
        if _segment_looks_noisy(seg.text):
            current.append(seg)
            continue
        if current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)

    for run in runs:
        if len(run) < 3:
            continue
        span = run[-1].end - run[0].start
        if span < max(20.0, duration * 0.08):
            continue
        share = min(1.0, span / duration)
        return True, (
            f"{format_timestamp(run[0].start)}–{format_timestamp(run[-1].end)} "
            f"连续 {len(run)} 段疑似重复或乱码，约占全片 {share:.0%}"
        )
    return False, None


def transcript_quality(
    segments: Sequence[TranscriptSegment], duration: float
) -> dict[str, Any]:
    """转录质量指标：字数、语音覆盖、是否疑似乱码、是否内容不足。"""
    characters = sum(len(s.text) for s in segments)
    speech_seconds = sum(max(0, s.end - s.start) for s in segments)
    suspicious, suspicion = _suspicious_transcript(segments, duration)
    if duration <= 0:
        return {
            "characters": characters,
            "speech_seconds": round(speech_seconds, 2),
            "speech_coverage": 0.0,
            "characters_per_second": 0.0,
            "insufficient": False,
            "suspicious": suspicious,
            "suspicion": suspicion,
        }
    coverage = min(1.0, speech_seconds / duration)
    character_rate = characters / duration
    insufficient = duration >= 120 and coverage < 0.25 and character_rate < 1.0
    return {
        "characters": characters,
        "speech_seconds": round(speech_seconds, 2),
        "speech_coverage": round(coverage, 4),
        "characters_per_second": round(character_rate, 4),
        "insufficient": insufficient,
        "suspicious": suspicious,
        "suspicion": suspicion,
    }


def parse_subtitle_payload(payload: str, extension: str) -> list[TranscriptSegment]:
    """统一解析 SRT / VTT / JSON（B站 body / Whisper events）为分段。"""
    ext = extension.lower().lstrip(".")
    if ext in {"json", "json3"}:
        segments = _parse_json_subtitles(payload)
    elif ext in {"vtt", "srt"}:
        segments = _parse_timed_text(payload)
    else:
        raise ValueError(f"Unsupported subtitle format: {extension}")
    return _normalize_segments(segments)


def _parse_json_subtitles(payload: str) -> list[TranscriptSegment]:
    data = json.loads(payload)
    if isinstance(data, dict) and isinstance(data.get("body"), list):
        return [
            TranscriptSegment(
                start=float(item.get("from", 0)),
                end=float(item.get("to", item.get("from", 0))),
                text=str(item.get("content", "")),
            )
            for item in data["body"]
        ]
    events = data.get("events", []) if isinstance(data, dict) else []
    segments: list[TranscriptSegment] = []
    for event in events:
        pieces = event.get("segs") or []
        text = "".join(str(p.get("utf8", "")) for p in pieces)
        start = float(event.get("tStartMs", 0)) / 1000
        duration = float(event.get("dDurationMs", 0)) / 1000
        segments.append(TranscriptSegment(start, start + duration, text))
    return segments


def _parse_timed_text(payload: str) -> list[TranscriptSegment]:
    lines = payload.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    segments: list[TranscriptSegment] = []
    index = 0
    while index < len(lines):
        match = _TIMING_RE.search(lines[index])
        if not match:
            index += 1
            continue
        start = _parse_timestamp(match.group("start"))
        end = _parse_timestamp(match.group("end"))
        index += 1
        text_lines: list[str] = []
        while index < len(lines) and lines[index].strip():
            text_lines.append(lines[index].strip())
            index += 1
        segments.append(TranscriptSegment(start, end, " ".join(text_lines)))
    return segments


def _parse_timestamp(value: str) -> float:
    parts = value.replace(",", ".").split(":")
    if len(parts) == 2:
        minutes, seconds = parts
        return int(minutes) * 60 + float(seconds)
    hours, minutes, seconds = parts
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _normalize_segments(
    segments: Iterable[TranscriptSegment],
) -> list[TranscriptSegment]:
    normalized: list[TranscriptSegment] = []
    for seg in segments:
        text = html.unescape(_TAG_RE.sub("", seg.text))
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            continue
        end = max(seg.start, seg.end)
        normalized.append(TranscriptSegment(max(0, seg.start), end, text))
    return normalized
