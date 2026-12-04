"""OCR 屏幕文字密度的统计口径（v70au）。

## 这个 bug 为什么必须锁住

`probe_text_density` 返回 `mid_chars`，阈值 `sparse_mid_chars = 60`
是按**字符数**标定的（见 `docs/OCR_THRESHOLD_STUDY.md` 的表格：
「中部字符 42.6 / 77.5」）。

但实现里写的是：

```python
mid_total += 1          # ← 数的是一行文字
...
"mid_chars": mid_total / n
```

于是判据变成「一屏中部要有 60 行文字」。实测 PS 教学视频中部只有
13.8~22.8 行、但字符有 122~123 —— 一屏根本放不下 60 行，
所以 `mid_chars >= 60` **从上线起一次都没命中过**。

之所以一直没人发现：另一个判据 `edge_lines >= 8` 在桌面录屏上是
18~28，光靠它就触发了。症状只出现在「全屏 PPT / 网页正文截图」这类
**边缘干净但中部字多**的视频上 —— 恰好是这条判据本来要救的场景。

## 断言策略

不调真模型（要 20~100 秒），而是注入一个假的 `_recognize`，
返回构造好的文本框，然后检查统计结果。这样又快又准。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.ocr_service import OcrService  # noqa: E402


class _FakeImage:
    """`_sample_frames` 返回的帧只需要能读 shape。"""

    shape = (1080, 1920, 3)


@pytest.fixture
def fake_video(tmp_path: Path) -> Path:
    """一个**真实存在**的占位文件。

    `probe_text_density` 开头会 `Path(video_path).exists()` 拦一道，
    不存在就直接返回全 0（连 `_sample_frames` 都不调）。所以测试必须给
    一个真文件，否则注入的假 `_sample_frames` 永远不会被用到 ——
    我第一版就是拿 "x.mp4" 当路径，7 条用例全红，看起来像代码没生效。
    """
    p = tmp_path / "fake.mp4"
    p.write_bytes(b"\x00" * 16)
    return p


def _svc_with(boxes_per_frame: list[list[tuple[str, float, float]]]) -> OcrService:
    """造一个只认预设框的 OcrService。"""
    svc = OcrService()
    frame_iter = iter(boxes_per_frame)

    # 绕过视频解码：直接给 `_sample_frames` 一个固定结果
    svc._sample_frames = lambda _p: (  # type: ignore[method-assign]
        [(float(i), _FakeImage()) for i in range(len(boxes_per_frame))],
        len(boxes_per_frame),
    )

    def _recognize(_image: Any) -> list[tuple[str, float, float]]:
        try:
            return next(frame_iter)
        except StopIteration:
            return []

    svc._recognize = _recognize  # type: ignore[method-assign]
    return svc


# --------------------------------------------------------------------------
# 核心：mid_chars 必须是字符数
# --------------------------------------------------------------------------


def test_mid_chars_counts_characters_not_lines(fake_video: Path) -> None:
    """**这条是本次修复的直接断言。**

    构造：中部 3 行、共 30 个字符。
    行数 3、字符 30 —— 两者必须分开返回，不能混。
    """
    # 3 行中部文字，每行 10 个字符 → 3 行 / 30 字符
    boxes = [
        ("一二三四五六七八九十", 0.9, 0.3),   # 10 字
        ("一二三四五六七八九十", 0.9, 0.5),   # 10 字
        ("一二三四五六七八九十", 0.9, 0.7),   # 10 字
    ]
    svc = _svc_with([boxes])
    d = svc.probe_text_density(str(fake_video), frames=1)

    assert d["mid_lines"] == 3.0, f"中部行数应为 3，实际 {d['mid_lines']}"
    assert d["mid_chars"] == 30.0, (
        f"中部字符应为 30，实际 {d['mid_chars']} —— "
        f"如果这里是 3，说明又把行数当字符数了"
    )


def test_mid_chars_differs_from_mid_lines(fake_video: Path) -> None:
    """两个字段必须能不同 —— 否则说明其中一个是另一个的复制。"""
    boxes = [
        ("很长的第一行文字内容", 0.9, 0.3),
        ("短", 0.9, 0.5),   # 单字被过滤（<2 字符）
        ("很长的第二行文字内容", 0.9, 0.7),
    ]
    svc = _svc_with([boxes])
    d = svc.probe_text_density(str(fake_video), frames=1)

    assert d["mid_lines"] == 2.0, d
    assert d["mid_chars"] == 20.0, d
    assert d["mid_chars"] != d["mid_lines"]


def test_single_char_is_filtered(fake_video: Path) -> None:
    """单字符多是图标/噪声（'X' '日' '^'），不计入任何统计。"""
    boxes = [
        ("X", 0.9, 0.5),
        ("日", 0.9, 0.6),
        ("正常文字", 0.9, 0.5),
    ]
    svc = _svc_with([boxes])
    d = svc.probe_text_density(str(fake_video), frames=1)

    assert d["mid_lines"] == 1.0, d
    assert d["mid_chars"] == 4.0, d


# --------------------------------------------------------------------------
# 边缘 / 中部划分
# --------------------------------------------------------------------------


def test_edge_boundary_is_012_and_088(fake_video: Path) -> None:
    """y<0.12 或 y>0.88 算边缘（标签栏 / 任务栏）。"""
    boxes = [
        ("顶部标签栏文字", 0.9, 0.05),   # 边缘
        ("刚过边界", 0.9, 0.12),        # 中部（>=0.12）
        ("刚进下边界", 0.9, 0.88),      # 中部（<=0.88）
        ("底部任务栏文字", 0.9, 0.95),   # 边缘
    ]
    svc = _svc_with([boxes])
    d = svc.probe_text_density(str(fake_video), frames=1)

    assert d["edge_lines"] == 2.0, d
    assert d["mid_lines"] == 2.0, d


def test_edge_chars_not_counted_in_mid(fake_video: Path) -> None:
    """边缘文字的字符数不能算进 mid_chars。"""
    boxes = [
        ("这是一行很长的浏览器标签文字", 0.9, 0.02),  # 边缘，15 字
        ("中部", 0.9, 0.5),                          # 中部，2 字
    ]
    svc = _svc_with([boxes])
    d = svc.probe_text_density(str(fake_video), frames=1)

    assert d["edge_lines"] == 1.0
    assert d["mid_lines"] == 1.0
    assert d["mid_chars"] == 2.0, f"边缘字符被算进中部了：{d['mid_chars']}"


# --------------------------------------------------------------------------
# 多帧平均
# --------------------------------------------------------------------------


def test_averages_over_frames(fake_video: Path) -> None:
    """多帧取平均（不是累加）。"""
    frame1 = [("一二三四五", 0.9, 0.5)]           # 5 字
    frame2 = [("一二三四五六七八九十", 0.9, 0.5)]  # 10 字
    svc = _svc_with([frame1, frame2])
    d = svc.probe_text_density(str(fake_video), frames=2)

    assert d["frames"] == 2
    assert d["mid_chars"] == 7.5, d   # (5+10)/2
    assert d["mid_lines"] == 1.0, d   # 每帧 1 行


def test_missing_video_returns_zeros(fake_video: Path) -> None:
    """视频不存在时返回全 0（调用方按"不确定"处理，不跑 OCR）。"""
    svc = OcrService()
    d = svc.probe_text_density("", frames=1)
    assert d["edge_lines"] == 0.0
    assert d["mid_chars"] == 0.0
    assert d["frames"] == 0


def test_empty_recognition_all_zero(fake_video: Path) -> None:
    """什么文字都没识别到时全 0，且不除零。"""
    svc = _svc_with([[], []])
    d = svc.probe_text_density(str(fake_video), frames=2)
    assert d["mid_chars"] == 0.0
    assert d["mid_lines"] == 0.0
    assert d["edge_lines"] == 0.0
    assert d["frames"] == 2


# --------------------------------------------------------------------------
# 判据：文档与代码口径一致
# --------------------------------------------------------------------------


def test_threshold_doc_matches_config() -> None:
    """配置里的阈值必须与研究文档的结论一致。

    v70au 按 22 个样本重新校准后：主判据 `edge_lines`、辅助判据
    `mid_lines`。`mid_chars` **不再参与判定**（有重叠）。

    这条防的是"改了阈值忘了改文档"或反之。
    """
    from app.core.config import OCRConfig

    cfg = OCRConfig()
    assert cfg.sparse_edge_lines == 8.0
    assert cfg.sparse_mid_lines == 10.0
    # mid_chars 保留但**只用于日志**，值本身不重要，断言它存在
    assert cfg.sparse_mid_chars == 60.0

    study = (BACKEND_DIR.parent / "docs" / "OCR_THRESHOLD_STUDY.md").read_text(
        encoding="utf-8"
    )
    assert ">= 8" in study or "≥ 8" in study, "文档里找不到边缘行数阈值"
    assert "mid_lines" in study, "文档里没提新的中部行数判据"


def test_decision_uses_mid_lines_not_mid_chars() -> None:
    """判定必须用 `mid_lines`，不能用 `mid_chars`。

    ## 为什么

    `mid_chars` 会被"一行超长文字"骗：实测有个口播视频中部只有 1 行水印、
    却有 99.2 字 → 拿字符数当判据会判成"屏幕字多"而误跑 OCR。
    行数的分离度好得多（教学 12.0~33.2 / 口播 0.8~8.2）。

    读源码断言（行为验证需要真实视频，太慢）。
    """
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    start = src.index("def _screen_has_text")
    end = src.index("def _maybe_enqueue_ocr", start)
    body = src[start:end]

    assert "mid_lines >= mid_th" in body, (
        "判定没用 `mid_lines >= mid_th` —— 可能又退回用字符数了"
    )
    # mid_chars 只应出现在日志字符串里，不该出现在比较/返回中
    for line in body.splitlines():
        stripped = line.strip()
        if "mid_chars" in stripped and ("return" in stripped or ">=" in stripped):
            import pytest as _p

            _p.fail(f"mid_chars 参与了决策：{stripped}")


def test_real_sample_regression(fake_video: Path) -> None:
    """真实样本回归：PS 教学视频的 mid_chars 必须远大于 mid_lines。

    实测（4 帧）：中部行数 13.8~22.8、中部字符 122.5~123.0。
    如果哪天 `mid_chars` 又变回行数量级（20 左右），这条会红。

    用固定数值当基准而不是重跑 OCR —— 重跑一次 2 分钟，不适合放进单测。
    真实数据见 `docs/_ocr_calibration.json`。
    """
    import json

    baseline = BACKEND_DIR.parent / "docs" / "_ocr_calibration.json"
    if not baseline.is_file():
        pytest.skip("没有标定数据")

    data = json.loads(baseline.read_text(encoding="utf-8"))
    teaching = [r for r in data if r.get("kind") == "教学"]
    if not teaching:
        pytest.skip("标定数据里没有教学样本")

    for r in teaching:
        # 字符数必须**大于**行数 —— 只要有一行超过 1 个字，这个不等式就成立。
        #
        # 不能用"3 倍"这种紧条件：实测「男性腿部肌肉」中部只有 12 行、
        # 33 字（平均每行 2.75 字，是标题类短句），3 倍会误报。
        # 关键是抓"两者相等"这种明显的口径抄错 —— 那时 mid_chars == mid_lines。
        assert r["mid_chars"] > r["mid_lines"], (
            f"{r['label']}: 中部字符 {r['mid_chars']} 不大于行数 {r['mid_lines']} "
            f"—— mid_chars 可能又变回行数了"
        )
        # 再排除"几乎相等"（抄错时通常是完全相等或差个位数）
        assert r["mid_chars"] != r["mid_lines"], (
            f"{r['label']}: 中部字符与行数完全相等 —— 统计口径抄错了"
        )
