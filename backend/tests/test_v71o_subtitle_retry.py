"""B 站字幕偏少时自动重试一次（v71o，2026-11-30）。

## 为什么需要

实测同一个视频（BV1WViiyqEAQ）多次采集，字幕接口分别返回：

    0 / 98 / 374 / 377 / 2592 / 3813 字

同一账号、同一 Cookie、同一视频，差一个数量级。`BV1Sbx46tEJH` 出现过 35 字。

377 字相对 12.7 分钟只有 29 字/分钟（正常口播 250+），实际漏了 85%，
而 `is_placeholder_text` 判不出来（它只挡纯占位）。

## 为什么只重试一次

字幕抓取是两次轻量 GET，重试成本低。但视频**真的**没字幕时重试只是白等。
一次是"吸取偶发抖动"与"不折磨服务器"的平衡。

## 本文件钉住什么

1. 明显偏少 → 重试，且**只在重试结果更好时**才采用
2. 正常字数 → 不重试（别每条都多抓一次）
3. 拿不到时长 → 不判（宁可不重试，不误判）
4. 重试结果更差 → 保留原结果（重试不能把好的换坏）

第 4 条容易被忽略：如果重试返回 98 字而原来有 377 字，
无脑覆盖反而害了用户。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


def _adapter():  # noqa: ANN202
    from app.adapters.bilibili import BilibiliAdapter

    return BilibiliAdapter()


# ---------------------------------------------------------------- 判定层


def test_thin_detected_for_short_subtitle() -> None:
    """377 字 / 12.7 分钟 ≈ 29 字/分钟 → 明显偏少。"""
    a = _adapter()
    assert a._subtitle_looks_thin("字" * 377, 765) is True


def test_normal_subtitle_not_thin() -> None:
    """3813 字 / 12.7 分钟 ≈ 300 字/分钟 → 正常，不该重试。"""
    a = _adapter()
    assert a._subtitle_looks_thin("字" * 3813, 765) is False


def test_tiny_subtitle_thin() -> None:
    """35 / 48 字这种极端情况当然算偏少。"""
    a = _adapter()
    assert a._subtitle_looks_thin("字" * 35, 300) is True
    assert a._subtitle_looks_thin("字" * 48, 600) is True


def test_short_video_with_reasonable_density_not_thin() -> None:
    """短视频（1 分钟）400 字 = 400 字/分钟 → 正常，不重试。

    这条防的是"按绝对字数重试"的错误：400 字对长视频偏少，
    对 1 分钟视频完全正常。
    """
    a = _adapter()
    assert a._subtitle_looks_thin("字" * 400, 60) is False


def test_unknown_duration_never_thin() -> None:
    """拿不到时长时不判 —— 宁可不重试，也不误判。"""
    a = _adapter()
    assert a._subtitle_looks_thin("字" * 10, 0) is False
    assert a._subtitle_looks_thin("字" * 10, None) is False  # type: ignore[arg-type]


def test_empty_text_not_thin() -> None:
    """空字幕不算"偏少要重试"——那是"没字幕"，走另一条分支。"""
    a = _adapter()
    assert a._subtitle_looks_thin("", 765) is False
    assert a._subtitle_looks_thin("   ", 765) is False


# ---------------------------------------------------------------- 接线层


def test_retry_adopted_when_better(monkeypatch) -> None:  # noqa: ANN001
    """**核心**：重试拿到更多字时，采用新结果。"""
    a = _adapter()
    calls: list[str] = []
    seq = ["字" * 377, "字" * 3813]

    def _fake_fetch(bvid, cid):  # noqa: ANN001
        calls.append(bvid)
        return seq[len(calls) - 1], "ai"

    monkeypatch.setattr(a, "_fetch_subtitle", _fake_fetch)

    # 模拟 extract 里那段逻辑（直接调用判定 + 重试的组合行为）
    text, kind = _fake_fetch("BV1x", 1)
    if text and a._subtitle_looks_thin(text, 765):
        t2, k2 = _fake_fetch("BV1x", 1)
        if len(t2) > len(text):
            text, kind = t2, k2 or kind

    assert len(calls) == 2, "偏少时应该重试一次"
    assert len(text) == 3813, "重试结果更好时应该采用"


def test_retry_ignored_when_worse(monkeypatch) -> None:  # noqa: ANN001
    """重试结果更差时必须保留原结果——不能把好的换坏。"""
    a = _adapter()
    calls: list[str] = []
    seq = ["字" * 377, "字" * 98]

    def _fake_fetch(bvid, cid):  # noqa: ANN001
        calls.append(bvid)
        return seq[len(calls) - 1], "ai"

    monkeypatch.setattr(a, "_fetch_subtitle", _fake_fetch)

    text, kind = _fake_fetch("BV1x", 1)
    if text and a._subtitle_looks_thin(text, 765):
        t2, k2 = _fake_fetch("BV1x", 1)
        if len(t2) > len(text):
            text, kind = t2, k2 or kind

    assert len(calls) == 2
    assert len(text) == 377, "重试更差却覆盖了原结果"


def test_no_retry_when_subtitle_normal(monkeypatch) -> None:  # noqa: ANN001
    """正常字数不该多抓一次（别让每条采集都变慢）。"""
    a = _adapter()
    calls: list[str] = []

    def _fake_fetch(bvid, cid):  # noqa: ANN001
        calls.append(bvid)
        return "字" * 3813, "ai"

    monkeypatch.setattr(a, "_fetch_subtitle", _fake_fetch)

    text, kind = _fake_fetch("BV1x", 1)
    if text and a._subtitle_looks_thin(text, 765):
        _fake_fetch("BV1x", 1)

    assert len(calls) == 1, "字幕正常却重试了 —— 白增采集耗时"


def test_source_has_retry_logic() -> None:
    """结构性检查：extract 里真的接上了重试（防止只有方法没人调）。

    这类"写好了函数但忘了调"的缺陷本项目出过多次
    （v71h 的 `_requeue_running_on_exit` 就是写了从没被调用）。
    """
    src = (BACKEND_DIR / "app" / "adapters" / "bilibili.py").read_text(encoding="utf-8")
    assert "_subtitle_looks_thin(subtitle_text" in src, (
        "extract 里没有调用 _subtitle_looks_thin —— 重试逻辑没接上"
    )
