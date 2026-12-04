"""画面文字识别（OCR）：ASR 的兜底，不是主路径。

## 定位

**只在 ASR 没转出东西时才跑**（`[ocr] auto_trigger = "asr_empty"`）。
典型场景：纯字幕视频、BGM 盖过人声、方言太重、无人声的操作演示。

抖音上大量视频是「口播 + 大字字幕」，那种情况下 OCR 拿到的是和 ASR
一模一样的话 —— 纯冗余，还多花十几秒。所以默认不跑。

B 站默认跳过：官方字幕 API 已经给了高质量文本，OCR 无增益。

## 为什么是这套组合

1. **PP-OCRv5/v6 mobile**（RapidOCR 内置，onnxruntime 推理）
   - 比 v4 mobile 强：中英混排 +13%，手写 +20%，支持竖排繁体
   - 单帧 0.3–0.8 秒，纯 CPU，不需要 GPU
2. **分区检测**：底部字幕区优先（快），每 5 帧补一次全图（捞 PPT/书页/图表）
3. **多帧投票**：字幕停留 1–2 秒，同一句话会被采到多次。逐位置字符
   多数表决，把「口播」被识别成「口插」这类随机错字压掉。
4. **不做模型纠错**：OCR 只做多帧投票，结果直接落盘，
   采集链路不依赖任何大模型。

## 不保留采样帧

帧是中间产物：OCR 结果已经带时间码存下来了，帧本身没有长期价值。
删掉视频后如果想重新 OCR，会明确提示「需要重新提供视频」，
而不是默默留 3MB 帧占地方。
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import get_config

# 水印 / 平台 UI 的高频噪声词。判定条件同时要求「短」，
# 避免把「记得点赞关注不迷路」这种真口播误杀。
_NOISE_WORDS = (
    "点赞",
    "关注",
    "收藏",
    "转发",
    "分享",
    "评论",
    "小红书",
    "抖音",
    "快手",
    "bilibili",
    "哔哩哔哩",
    "剪映",
    "字幕由",
)
# 只有纯符号/数字的行没有语义价值
_MEANINGLESS = re.compile(r"^[\s\d\W_]+$")


@dataclass
class OcrLine:
    """一行画面文字（带时间码）。"""

    start: float
    end: float
    text: str
    score: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": round(self.start, 2),
            "end": round(self.end, 2),
            "text": self.text,
        }


@dataclass
class OcrResult:
    ok: bool
    lines: list[OcrLine] = field(default_factory=list)
    text: str = ""
    error: str = ""
    frames: int = 0
    elapsed_ms: int = 0


@dataclass(frozen=True)
class TextBox:
    """一条 OCR 文本 + 它的归一化包围盒（0~1，左上为原点）。

    为什么需要完整 bbox（v70ah）：
    以前的 `_recognize()` 只返回纵向位置 `y_norm`，横向信息和框大小全丢了，
    于是只能做「按 y 切条」这种单维过滤 —— 切不掉浮层、画中画、
    角落水印，也识别不出「画面里哪一块才是正文」。

    有了完整 bbox 才能做**连通块聚类**：把相邻的文本框并成块，
    取最大的那块当内容区，其余（标签栏、任务栏、书签栏）自然被排除。
    """

    text: str
    score: float
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def w(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def h(self) -> float:
        return max(0.0, self.y1 - self.y0)


def _normalize(text: str) -> str:
    """比对用的归一化：去空白和标点，只留字。"""
    return re.sub(r"[\s\W_]+", "", text or "")


def _is_noise(text: str) -> bool:
    """水印、平台 UI、账号名、纯符号。"""
    raw = (text or "").strip()
    if len(raw) < 2:
        return True
    if _MEANINGLESS.match(raw):
        return True
    # 以 @ 开头的是账号名水印（`@某某某`），画面文字里没有语义价值
    if raw.startswith("@") and len(raw) <= 16:
        return True
    core = _normalize(raw)
    if not core:
        return True
    return any(word in raw and len(raw) <= len(word) + 3 for word in _NOISE_WORDS)


def vote_texts(texts: list[str]) -> str:
    """多帧投票：同一句话被识别出多个变体时，逐位置取多数。

    为什么要字符级而不是整行投票：OCR 的错字位置是随机的，
    5 次识别出来 5 个略微不同的串，整行投票永远没有多数。
    但逐位置看，「口播」的「播」可能在 5 次里对了 3 次。

    长度不一致时用 SequenceMatcher 对齐到最长的那条。
    """
    candidates = [t.strip() for t in texts if (t or "").strip()]
    if not candidates:
        return ""
    if len(candidates) == 1:
        return candidates[0]

    # 出现次数最多的长度做基准，再挑该长度里最长的一条
    counts = Counter(len(c) for c in candidates)
    base_len = counts.most_common(1)[0][0]
    same_len = [c for c in candidates if len(c) == base_len]
    base = max(same_len, key=lambda c: c)

    # 逐位置收集字符
    columns: list[list[str]] = [[] for _ in range(len(base))]
    for text in candidates:
        if text == base:
            for i, ch in enumerate(base):
                columns[i].append(ch)
            continue
        matcher = difflib.SequenceMatcher(None, base, text, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for offset in range(i2 - i1):
                    columns[i1 + offset].append(text[j1 + offset])
            elif tag == "replace":
                # 替换段长度可能不同，按位置就近投票
                span = min(i2 - i1, j2 - j1)
                for offset in range(span):
                    columns[i1 + offset].append(text[j1 + offset])

    voted: list[str] = []
    for i, chars in enumerate(columns):
        if not chars:
            voted.append(base[i])
            continue
        # 平票时优先保留基准字符，避免抖动
        counter = Counter(chars)
        best = counter.most_common(1)[0][0]
        if counter[best] == 1 and base[i] in counter:
            best = base[i]
        voted.append(best)
    return "".join(voted)


def group_lines(
    samples: list[tuple[float, list[tuple[str, float, float]]]]
) -> list[OcrLine]:
    """把「每帧的多条文本」聚成「带时间跨度的行」。

    samples: [(时间秒, [(文本, 置信度, 纵向位置 0~1)])]

    聚类依据是**纵向位置分桶**（画面横向 12 等分的带）+ 文本相似度。
    不能只按文本相似度聚：同一句话在画面上出现两次（标题 + 字幕）
    会被误并成一条。
    """
    if not samples:
        return []

    # 桶 → 槽列表；槽 = {"variants": [...], "score": float, "times": [...]}
    buckets: dict[int, list[dict[str, Any]]] = {}

    for stamp, items in samples:
        for text, score, y_norm in items:
            if _is_noise(text):
                continue
            key = int(max(0.0, min(1.0, y_norm)) * 12)
            slots = buckets.setdefault(key, [])
            core = _normalize(text)
            target = None
            for slot in slots:
                ratio = difflib.SequenceMatcher(
                    None, slot["core"], core, autojunk=False
                ).ratio()
                if ratio >= 0.55:
                    target = slot
                    break
            if target is None:
                buckets[key].append(
                    {
                        "core": core,
                        "variants": [text],
                        "score": score,
                        "times": [stamp],
                    }
                )
            else:
                target["variants"].append(text)
                target["score"] = max(target["score"], score)
                target["times"].append(stamp)

    interval = _frame_interval(samples)
    # v70u：`ocr.vote_min_frames` 以前是**假开关** —— 配置能写、代码从不读。
    # 语义：至少几帧都说同一句话才采信（压掉随机错字）。
    # 这里按配置过滤帧数不足的槽位：只有 1 帧识别出来的文字噪声概率太高，
    # 用户设成 2 就该丢掉。
    from app.core.config import get_config

    min_frames = max(1, int(get_config().ocr.vote_min_frames or 1))
    lines: list[OcrLine] = []
    for slots in buckets.values():
        for slot in slots:
            if len(slot["variants"]) < min_frames:
                continue
            text = vote_texts(slot["variants"])
            if not text or _is_noise(text):
                continue
            start = min(slot["times"])
            end = max(slot["times"]) + interval
            lines.append(
                OcrLine(start=start, end=end, text=text, score=round(slot["score"], 3))
            )
    lines.sort(key=lambda item: (item.start, item.text))
    return lines


def _frame_interval(samples: list[tuple[float, Any]]) -> float:
    if len(samples) < 2:
        return 2.0
    gaps = [
        samples[i + 1][0] - samples[i][0] for i in range(len(samples) - 1) if samples[i + 1][0] > samples[i][0]
    ]
    if not gaps:
        return 2.0
    gaps.sort()
    return gaps[len(gaps) // 2]


#: 连通块聚类的间距阈值（归一化坐标）。
#:
#: 一个文本框的高度约 0.02~0.04，行距约 1 个行高。
#: 取 0.025 能把同一段落的行并成块，又不会把相隔很远的
#: 标签栏和正文页并到一起。
_CLUSTER_GAP_X = 0.045
_CLUSTER_GAP_Y = 0.025


def _boxes_touch(a: TextBox, b: TextBox, gap_x: float, gap_y: float) -> bool:
    """两个框各自向外膨胀 gap 后是否相交。"""
    return not (
        a.x1 + gap_x < b.x0
        or b.x1 + gap_x < a.x0
        or a.y1 + gap_y < b.y0
        or b.y1 + gap_y < a.y0
    )


def cluster_boxes(
    boxes: list[TextBox],
    gap_x: float = _CLUSTER_GAP_X,
    gap_y: float = _CLUSTER_GAP_Y,
) -> list[list[TextBox]]:
    """把相邻文本框聚成连通块（并查集）。

    这是「内容区域检测」的基础：一帧里的文字会自然分成若干块 ——
    浏览器标签栏一块、任务栏一块、正文区域一块。取最大的那块当内容区，
    其余（界面噪声）就被排除了。

    为什么比「按 y 切条」好：切条只能排除画面上下两端，
    切不掉画中画、浮层、角落水印、侧边栏；连通块天然按空间关系分组。
    """
    n = len(boxes)
    if n == 0:
        return []
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i in range(n):
        for j in range(i + 1, n):
            if _boxes_touch(boxes[i], boxes[j], gap_x, gap_y):
                union(i, j)

    groups: dict[int, list[TextBox]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(boxes[i])
    return list(groups.values())


def content_region(
    boxes: list[TextBox],
    *,
    min_boxes: int = 1,
    min_chars: int = 6,
    min_height: float = 0.10,
    max_aspect: float = 9.0,
    edge_band: float = 0.035,
) -> tuple[float, float, float, float] | None:
    """最大的「连通文字块」→ 包围盒 (x0, y0, x1, y1)，找不到返回 None。

    实测背景（`docs/OCR_THRESHOLD_STUDY.md`）：PS 教学视频录屏里，
    真正的教学内容只有几百字，而浏览器标签栏 + 书签栏 + 任务栏每次都
    贡献 10 行以上噪声。按 y 切条能去掉上下两端，但去不掉书签栏
    这类位于画面上部的横条。

    过滤规则（每条都有实测依据）：
      · `min_boxes / min_chars` —— 单个孤立文本框多是水印或图标
      · `min_height` —— 标签栏/书签栏/任务栏都是薄横条（高度 3%~6%）
      · `max_aspect` —— 超宽横条（宽/高 > 9）必是 UI 栏，不是正文
      · `edge_band` —— 紧贴画面上下边缘且高度很小的，直接算 UI

    打分用**总字符数**：正文的文字量通常远大于界面元素。
    """
    clusters = cluster_boxes(boxes)
    best: tuple[float, float, float, float] | None = None
    best_score = 0.0

    for group in clusters:
        if len(group) < min_boxes:
            continue
        chars = sum(len(b.text.strip()) for b in group)
        if chars < min_chars:
            continue
        # 只有 1 个框时必须有足够宽度（幻灯片大标题 / 单行字幕）。
        # 否则一个角落的孤立小标签也会被当成「内容区」。
        if len(group) == 1 and group[0].w < 0.25:
            continue
        x0 = min(b.x0 for b in group)
        y0 = min(b.y0 for b in group)
        x1 = max(b.x1 for b in group)
        y1 = max(b.y1 for b in group)
        h = y1 - y0
        w = x1 - x0
        # 单个框可能只是「一行大标题」，高度天然很小（约 0.05）；
        # 多框成段时要求更高的最小高度，避免把一排散落的图标并成内容区。
        min_h = min_height if len(group) >= 2 else 0.03
        if h < min_h or h <= 0 or w <= 0:
            continue
        if w / h > max_aspect:
            continue  # 薄横条 = UI 栏
        # 贴边且很矮 → 标签栏/任务栏
        if h < 0.08 and (y0 < edge_band or y1 > 1.0 - edge_band):
            continue
        if chars > best_score:
            best_score = float(chars)
            best = (x0, y0, x1, y1)
    return best


def _median_region(
    regions: list[tuple[float, float, float, float]],
) -> tuple[float, float, float, float] | None:
    """多帧检测结果取逐坐标中位数，避免单帧误检带偏。"""
    if not regions:
        return None
    xs0 = sorted(r[0] for r in regions)
    ys0 = sorted(r[1] for r in regions)
    xs1 = sorted(r[2] for r in regions)
    ys1 = sorted(r[3] for r in regions)
    mid = len(regions) // 2
    return (xs0[mid], ys0[mid], xs1[mid], ys1[mid])


class OcrService:
    """视频画面文字 → 带时间码的行。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self._engine: Any = None
        self._engine_error = ""

    # -- 引擎 -------------------------------------------------------------
    def _get_engine(self) -> Any:
        """懒加载 RapidOCR（模型首次调用才载入，避免拖慢启动）。"""
        if self._engine is not None or self._engine_error:
            return self._engine
        try:
            from rapidocr import RapidOCR

            self._engine = RapidOCR()
        except Exception as exc:  # noqa: BLE001
            self._engine_error = f"{type(exc).__name__}: {exc}"[:200]
            self._engine = None
        return self._engine

    def available(self) -> bool:
        try:
            import rapidocr  # type: ignore  # noqa: F401
        except Exception:
            return False
        return True

    def info(self) -> dict[str, Any]:
        engine = self._get_engine()
        return {
            "available": engine is not None,
            "error": self._engine_error,
            "auto_trigger": self.cfg.ocr.auto_trigger,
            "model_tier": self.cfg.ocr.model_tier,
            "sample_seconds": self.cfg.ocr.sample_seconds,
        }

    # -- 抽帧 -------------------------------------------------------------
    def _sample_frames(self, video_path: str) -> tuple[list[tuple[float, Any]], int]:
        """按间隔采样帧，返回 [(时间秒, RGB ndarray)] 与视频总帧数。

        顺序解码（不 seek）：短视频占绝大多数，seek 的精度问题
        （关键帧对齐）比多解几十帧更麻烦。长视频自动放宽间隔。
        """
        import av

        width = int(self.cfg.ocr.sample_width or 1280)
        interval = float(self.cfg.ocr.sample_seconds or 2.0)

        samples: list[tuple[float, Any]] = []
        total_frames = 0
        next_at = 0.0
        try:
            with av.open(video_path) as container:
                stream = next(
                    (s for s in container.streams if s.type == "video"), None
                )
                if stream is None:
                    return [], 0
                # 长视频放宽采样间隔，别让 10 分钟的视频 OCR 跑十分钟
                duration = 0.0
                if container.duration:
                    duration = container.duration / 1_000_000
                if duration > 600:
                    interval = max(interval, 4.0)
                elif duration > 300:
                    interval = max(interval, 3.0)

                for frame in container.decode(stream):
                    if not isinstance(frame, av.VideoFrame):
                        continue
                    total_frames += 1
                    if frame.pts is None or stream.time_base is None:
                        stamp = total_frames * 0.04
                    else:
                        stamp = float(frame.pts * stream.time_base)
                    if stamp + 1e-6 < next_at:
                        continue
                    next_at = stamp + interval
                    height = int(width * frame.height / max(1, frame.width))
                    if height % 2:
                        height += 1
                    small = frame.reformat(width=width, height=height, format="rgb24")
                    samples.append((stamp, small.to_ndarray()))
        except Exception as exc:  # noqa: BLE001
            # v58 / T1.11：原来静默返回已采到的部分帧，上层当正常结果继续 OCR。
            # 行为不变（部分帧总比全失败强），但必须留痕 ——
            # 否则用户只看到"OCR 少了几段"，查不到根因。
            import logging as _logging

            _logging.getLogger(__name__).warning(
                "视频帧解码中断，已采到 %s 帧（继续 OCR）：%s", len(samples), exc
            )
            return samples, total_frames
        return samples, total_frames

    # -- 识别 -------------------------------------------------------------
    def _recognize(self, image: Any) -> list[tuple[str, float, float]]:
        """单张图 → [(文本, 置信度, 纵向位置 0~1)]。

        兼容 RapidOCR 2.x（tuple 返回）与 3.x（RapidOCROutput 对象）。
        """
        engine = self._get_engine()
        if engine is None:
            return []
        try:
            out = engine(image)
        except Exception:  # noqa: BLE001
            return []

        texts = getattr(out, "txts", None)
        scores = getattr(out, "scores", None)
        boxes = getattr(out, "boxes", None)
        if texts is None and isinstance(out, tuple):
            # 2.x: (boxes, txts, scores)
            boxes, texts, scores = out[0], out[1], out[2]

        if not texts:
            return []
        height = float(getattr(image, "shape", (0, 0))[0] or 1)
        result: list[tuple[str, float, float]] = []
        for index, text in enumerate(texts):
            score = float(scores[index]) if scores is not None and index < len(scores) else 0.0
            y_norm = 0.5
            if boxes is not None and index < len(boxes):
                box = boxes[index]
                try:
                    ys = [float(point[1]) for point in box]
                    y_norm = (sum(ys) / len(ys)) / height
                except Exception:  # noqa: BLE001
                    y_norm = 0.5
            result.append((str(text), score, y_norm))
        return result

    def _recognize_boxes(self, image: Any) -> list[TextBox]:
        """单张图 → 带归一化包围盒的文本框列表。

        与 `_recognize()` 的区别：这个保留 x/y/宽/高，
        才能做连通块聚类（见 `cluster_boxes` / `content_region`）。
        """
        engine = self._get_engine()
        if engine is None:
            return []
        try:
            out = engine(image)
        except Exception:  # noqa: BLE001
            return []

        texts = getattr(out, "txts", None)
        scores = getattr(out, "scores", None)
        boxes = getattr(out, "boxes", None)
        if texts is None and isinstance(out, tuple):
            boxes, texts, scores = out[0], out[1], out[2]
        if not texts:
            return []

        shape = getattr(image, "shape", (0, 0))
        height = float(shape[0] or 1)
        width = float(shape[1] or 1) if len(shape) > 1 else 1.0

        result: list[TextBox] = []
        for index, raw_text in enumerate(texts):
            score = (
                float(scores[index])
                if scores is not None and index < len(scores)
                else 0.0
            )
            x0 = y0 = 0.0
            x1 = y1 = 1.0
            if boxes is not None and index < len(boxes):
                box = boxes[index]
                try:
                    xs = [float(pt[0]) for pt in box]
                    ys = [float(pt[1]) for pt in box]
                    # 像素 → 0~1；clip 防止个别框越界
                    x0 = max(0.0, min(1.0, min(xs) / width))
                    x1 = max(0.0, min(1.0, max(xs) / width))
                    y0 = max(0.0, min(1.0, min(ys) / height))
                    y1 = max(0.0, min(1.0, max(ys) / height))
                except Exception:  # noqa: BLE001
                    x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0
            result.append(
                TextBox(
                    text=str(raw_text),
                    score=score,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                )
            )
        return result

    def _recognize_frame(
        self, image: Any, full: bool
    ) -> list[tuple[str, float, float]]:
        """一帧 → 文本行。

        分区检测：默认只跑底部 40%（字幕区，快得多）；
        每 5 帧跑一次全图（捞 PPT、书页、图表里的字）。
        """
        height = int(getattr(image, "shape", (0, 0))[0] or 0)
        if height <= 0:
            return []
        collected: list[tuple[str, float, float]] = []

        # 底部字幕区（全图高度的 58%~100%）
        top = int(height * 0.58)
        bottom = image[top:, :, :]
        for text, score, y_norm in self._recognize(bottom):
            collected.append((text, score, 0.58 + y_norm * 0.42))

        if full:
            for text, score, y_norm in self._recognize(image):
                # 和底部结果重复的丢掉（同一句话别记两遍）
                core = _normalize(text)
                if any(
                    difflib.SequenceMatcher(
                        None, core, _normalize(existing), autojunk=False
                    ).ratio()
                    > 0.7
                    for existing, _, _ in collected
                ):
                    continue
                collected.append((text, score, y_norm))
        return collected

    # -- 内容区域检测 -----------------------------------------------------
    def detect_content_region(
        self, video_path: str, probe_frames: int = 3
    ) -> tuple[float, float, float, float] | None:
        """采样几帧，找出「画面里真正有内容的那一块」。

        做法：每帧把文本框聚类成连通块，取最大块（`content_region`）；
        多帧结果取逐坐标中位数，避免某一帧的误检带偏。

        Returns:
            归一化包围盒 (x0, y0, x1, y1)，检测不出返回 None。
        """
        try:
            samples, _total = self._sample_frames(video_path)
        except Exception:  # noqa: BLE001
            return None
        return self._region_from_samples(samples, probe_frames)

    def _region_from_samples(
        self,
        samples: list[tuple[float, Any]],
        probe_frames: int = 3,
    ) -> tuple[float, float, float, float] | None:
        """从已解码的采样帧里检测内容区（避免重复解码视频）。"""
        return self._detect_region(samples, probe_frames)

    def _detect_region(
        self,
        samples: list[tuple[float, Any]],
        probe_frames: int = 3,
    ) -> tuple[float, float, float, float] | None:
        """检测「内容区域」—— 画面里真正有正文的那一块。

        返回归一化包围盒，检不出返回 None。

        **检不出时必须跳过，不能退回全图。** 这是实测踩出来的：

        PS 教学录屏里，艺术家在纯画布上作画时，屏幕上只有浏览器
        标签栏和任务栏。如果「没检出内容区就退回全图 OCR」，
        等于把噪声当正文写进笔记 —— 实测 92 行 OCR 里 11 行是
        「大会员 / 已关闭弹幕 / 花瓣网-陪你做生活的设计师」。

        反过来说，纯幻灯片（文字从上到下铺满）中部一定有文字，
        聚类出的块本来就接近整帧，裁剪等同于全图，不需要特例分支。
        """
        if not samples:
            return None
        step = max(1, len(samples) // max(1, probe_frames))
        picked = samples[::step][:probe_frames]

        regions: list[tuple[float, float, float, float]] = []
        for _stamp, image in picked:
            boxes = self._recognize_boxes(image)
            if not boxes:
                continue
            region = content_region(boxes)
            if region is not None:
                regions.append(region)

        # 检不出内容区 → 画面上只有界面元素（标签栏/任务栏/菜单），
        # **跳过而不退回全图**。退回全图等于把噪声当正文写进笔记
        # （实测 92 行 OCR 里 11 行是「大会员 / 已关闭弹幕 / 花瓣网」）。
        return _median_region(regions)

    def _recognize_region(
        self,
        image: Any,
        region: tuple[float, float, float, float],
    ) -> list[tuple[str, float, float]]:
        """只识别指定区域，返回 (文本, 置信度, 全帧纵向位置)。

        裁掉 UI 区域后有两个好处：
          1. 标签栏/任务栏/书签栏的文字根本不会被识别
          2. 同样的像素预算下，正文的等效分辨率更高（识别更准）
        """
        shape = getattr(image, "shape", (0, 0))
        height = int(shape[0] or 0)
        width = int(shape[1] or 0) if len(shape) > 1 else 0
        if height <= 0 or width <= 0:
            return []

        # 外扩 1%，避免把紧贴边界的正文行切掉
        x0 = int(max(0.0, region[0] - 0.01) * width)
        y0 = int(max(0.0, region[1] - 0.01) * height)
        x1 = int(min(1.0, region[2] + 0.01) * width)
        y1 = int(min(1.0, region[3] + 0.01) * height)
        if x1 <= x0 or y1 <= y0:
            return []
        crop = image[y0:y1, x0:x1]
        if getattr(crop, "size", 0) == 0:
            return []

        span = (y1 - y0) / float(height)
        base = y0 / float(height)
        out: list[tuple[str, float, float]] = []
        for tb in self._recognize_boxes(crop):
            # crop 内 0~1 的 cy 映射回全帧坐标，group_lines 才能正确分桶
            out.append((tb.text, tb.score, base + tb.cy * span))
        return out

    # -- 触发判据 ---------------------------------------------------------
    def probe_text_density(self, video_path: str, frames: int = 4) -> dict[str, float]:
        """采样少量帧，判断画面上「内容文字」有多少。**不做全量 OCR。**

        为什么要这个方法（v70ag，用户 2026-11-26 要求先跑 8/60 看效果）：

        `auto_trigger = asr_empty` 只在 ASR 完全没转出东西时才跑 OCR。
        但 PPT / 代码演示 / 软件教学这类视频，**老师一边操作一边讲解**，
        ASR 能转出大量文字，于是 OCR 永不触发 —— 而关键信息
        （笔刷参数、图层设置、代码行）全在屏幕上，全部丢失。

        **为什么不用「ASR 字密度」当判据**（实测推翻了原方案）：
        22 条真实口播样本的密度下限是 **189 字/分**，中位 308。
        阈值定 80 或 150 都永远触发不了；而教学类视频口播是连续的，
        密度同样不低。所以「密度低 → 需要 OCR」这个因果不成立。
        完整数据见 `docs/OCR_THRESHOLD_STUDY.md`。

        改用「屏幕文字分区统计」：
          · **边缘区**（y<0.12 或 y>0.88）：浏览器标签栏、任务栏、软件菜单。
            有大量文字说明这是**桌面录屏** —— 需要 OCR 的最强信号。
          · **中部区**（0.12≤y≤0.88）：真正的正文内容。

        实测 5 个视频（2 教学 + 3 口播）：
        | 视频 | 边缘行数 | 中部字符 |
        |---|---|---|
        | PS教学-女性素体 | 13.9 | 42.6 |
        | PS教学-骨骼比例 | 20.8 | 77.5 |
        | 口播 ×3        |  2.0 | 22~43.8 |

        边缘行数完全分离（13.9+ vs 2.0），中部字符有重叠。
        所以**主判据用边缘行数**，中部字符做辅助。

        Returns:
            {"edge_lines": 平均边缘行数, "mid_chars": 平均中部字符数,
             "frames": 实际采样帧数}
            视频不可读/无视频轨时返回全 0（调用方按"不确定"处理）。
        """
        # 三个字段必须和成功路径**完全同构** —— 少了 `mid_lines` 会让调用方
        # 用 `d["mid_lines"]` 时 KeyError，而失败路径恰恰是最难复现、
        # 最需要日志完整的时刻。
        empty = {
            "edge_lines": 0.0,
            "mid_chars": 0.0,
            "mid_lines": 0.0,
            "frames": 0,
        }
        if not video_path or not Path(video_path).exists():
            return empty

        try:
            samples, _total = self._sample_frames(video_path)
        except Exception:  # noqa: BLE001
            return empty
        if not samples:
            return empty

        # 均匀抽 frames 个（_sample_frames 已按间隔采样，这里再抽一层控制成本）
        step = max(1, len(samples) // max(1, frames))
        picked = samples[::step][:frames]

        edge_total = 0
        mid_total = 0
        mid_chars_total = 0
        for _stamp, image in picked:
            boxes = self._recognize(image)
            for text, _score, y_norm in boxes:
                t = text.strip()
                if len(t) < 2:  # 单字符多是图标/噪声（'X' '日' '^'）
                    continue
                if y_norm < 0.12 or y_norm > 0.88:
                    edge_total += 1
                else:
                    mid_total += 1
                    mid_chars_total += len(t)

        n = len(picked)
        return {
            "edge_lines": edge_total / n,
            # v70au：`mid_chars` 必须真的是**字符数**。
            #
            # 这里原来写的是 `"mid_chars": mid_total / n` —— `mid_total` 数的
            # 是**行数**。而阈值 `sparse_mid_chars = 60` 是按字符标定的
            # （见 `docs/OCR_THRESHOLD_STUDY.md` 的表格「中部字符 42.6 / 77.5」）。
            #
            # 后果：判据变成「一屏中部要有 60 行文字」才触发。一屏最多约
            # 30 行，所以这条判据**从上线起一次都没命中过**。实测 PS 教学：
            # 中部行数 13.8（< 60，不触发）、中部字符 123.0（> 60，该触发）。
            #
            # 之所以一直没被发现：另一个判据「边缘行数 ≥ 8」在桌面录屏上
            # 是 18~28，靠它就触发了。所以症状是"中部文字多但边缘干净的视频"
            # （纯 PPT 全屏、网页正文截图）永远不跑 OCR —— 恰好是目标场景的一部分。
            "mid_chars": mid_chars_total / n if n else 0.0,
            # 行数单独带出去，方便排查与将来按行数设阈值
            "mid_lines": mid_total / n if n else 0.0,
            "frames": n,
        }

    # -- 主流程 -----------------------------------------------------------
    def transcribe_video(
        self,
        video_path: str,
        duration_ms: int = 0,
        on_progress: Any = None,
        asr_text: str = "",
    ) -> OcrResult:
        """视频 → 画面文字（带时间码）。

        `asr_text` 用于去重：OCR 出来的行如果和 ASR 结果高度重复，
        说明这句话已经被「听到」了，没必要再记一遍。
        """
        import time as _time

        started = _time.time()
        if not self.available():
            return OcrResult(
                ok=False,
                error="未安装 rapidocr（pip install rapidocr）；这是可选组件，不影响转写",
            )

        # 引擎初始化失败必须说出来。以前这里不检查，`_get_engine()` 返回 None
        # 一路走到「画面里没识别出文字」，把「模型/配置缺失」伪装成
        # 「这个视频没有字幕」，连开发时都看不出来（打包漏了 config.yaml
        # 就这么静默失效过一版）。
        if self._get_engine() is None:
            return OcrResult(
                ok=False,
                error=f"OCR 引擎无法初始化：{self._engine_error or '未知原因'}",
                elapsed_ms=int((_time.time() - started) * 1000),
            )

        samples, total_frames = self._sample_frames(video_path)
        if not samples:
            return OcrResult(
                ok=False,
                error="视频里没有可读取的画面（可能只有音轨）",
                elapsed_ms=int((_time.time() - started) * 1000),
            )

        # v70ah：先找「内容区域」，只对这块做 OCR。
        #
        # 背景（实测）：PS 教学录屏的 92 行 OCR 结果里，11 行是
        # 「大会员 / 已关闭弹幕 / 花瓣网-陪你做生活的设计师」这类界面元素，
        # 真正的教学内容一个没抓到。原因是旧逻辑走全图 OCR，把浏览器
        # 标签栏、书签栏、任务栏全都识别进来了。
        #
        # 现在改成：聚类文本框 → 取最大连通块 → 只识别这块。
        # `use_content_region = false` 可退回旧的「按 y 切条」行为。
        try:
            cfg_ocr = get_config().ocr
        except Exception:  # noqa: BLE001
            cfg_ocr = None

        # region 为 None 有两种含义，靠下面是否早退区分：
        #   · 启用了检测但检不出 → 已经 return，走不到循环
        #   · 未启用检测（use_content_region=false）→ 循环里走老的按 y 切条
        region: tuple[float, float, float, float] | None = None
        if cfg_ocr is None or bool(getattr(cfg_ocr, "use_content_region", True)):
            probe = int(getattr(cfg_ocr, "region_probe_frames", 3)) if cfg_ocr else 3
            region = self._detect_region(samples, probe)

            # 画面上只有界面文字、没有正文 → 直接跳过。
            # 以前"没检出内容区就退回全图"，等于把浏览器标签栏、任务栏
            # 当正文写进笔记（实测 92 行 OCR 里 11 行是界面元素）。
            if region is None:
                return OcrResult(
                    ok=False,
                    error="画面上只有界面元素、没有正文内容，跳过 OCR",
                    frames=len(samples),
                    elapsed_ms=int((_time.time() - started) * 1000),
                )

        collected: list[tuple[float, list[tuple[str, float, float]]]] = []
        for index, (stamp, image) in enumerate(samples):
            if region is not None:
                items = self._recognize_region(image, region)
            else:
                items = self._recognize_frame(image, full=index % 5 == 0)
            if items:
                collected.append((stamp, items))
            if on_progress is not None:
                try:
                    on_progress(index + 1, len(samples))
                except Exception:  # noqa: BLE001
                    pass

        if not collected:
            return OcrResult(
                ok=False,
                error="画面里没识别出文字（纯画面 / 只有人像）",
                frames=len(samples),
                elapsed_ms=int((_time.time() - started) * 1000),
            )

        lines = group_lines(collected)
        lines = self._drop_duplicated_with_asr(lines, asr_text)
        if not lines:
            return OcrResult(
                ok=False,
                error="画面文字与口播内容重复，无需补充",
                frames=len(samples),
                elapsed_ms=int((_time.time() - started) * 1000),
            )

        body = "\n".join(line.text for line in lines)
        return OcrResult(
            ok=True,
            lines=lines,
            text=body,
            frames=len(samples),
            elapsed_ms=int((_time.time() - started) * 1000),
        )

    @staticmethod
    def _drop_duplicated_with_asr(lines: list[OcrLine], asr_text: str) -> list[OcrLine]:
        """丢掉已经被 ASR 听到过的行（画面字幕和口播同源时会出现）。"""
        core_asr = _normalize(asr_text)
        if not core_asr:
            return lines
        kept: list[OcrLine] = []
        for line in lines:
            core = _normalize(line.text)
            if not core:
                continue
            # 整句出现在 ASR 里 → 这句话已经听到过
            if core in core_asr:
                continue
            kept.append(line)
        return kept

_ocr: OcrService | None = None


def get_ocr_service() -> OcrService:
    global _ocr
    if _ocr is None:
        _ocr = OcrService()
    return _ocr
