"""v70be 第四批：字幕接口抖动必须可统计。

ISOLATION: 不读真实库 / 真实 vault —— 每个用例用 tempfile.mkdtemp() 造独立 home，
           fixture 里设 SECOND_BRAIN_HOME 指向它，结束即丢弃。
           （grep 本文件不会出现 D:/ 开头的真实路径字面量。）

## 起因（运维在用户真实日志里查出来的）

同一条视频（`BV1WViiyqEAQ`）连续四次采集，B 站返回的字幕字数：

```
12:37:20  字幕=0 字     → 走转写
13:03:27  字幕=377 字   → 用字幕
15:17:30  字幕=2592 字  → 用字幕
16:34:16  字幕=0 字     → 走转写   ← 这就是卡死 4.5 小时的 item 7
```

**同一视频、同一台机器、字幕从 0 → 377 → 2592 → 0。** 接口本身在抖。

而"取到 0 字就降级转写"这条路会一路走到 CPU 转写；转写再撞上队列问题，
最终落成「有 13 分钟正常语音（`mean_volume -18.6dB`，仅 1 段静音）
却只剩 63 字简介、状态 `extract_failed`」。

## 这条用例锁什么

日志级别按"可不可疑"分，而不是一律 INFO：

| 情形 | 级别 | 理由 |
|---|---|---|
| 已配登录态、仍取 0 字 | **WARNING** | 接口异常，要能被告警规则捞出、能统计降级率 |
| 没配登录态、取 0 字 | INFO | 预期行为（B 站对匿名请求恒定返回空），否则每个匿名用户刷一堆警告 |
| 取到字幕 | INFO | 正常 |

用例**直接调产品函数** `subtitle_log_level()` —— 不重放日志逻辑。
重放的话改坏产品代码也照样绿，等于没测。
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.adapters.bilibili import subtitle_log_level


@pytest.mark.parametrize(
    ("has_subtitle", "logged_in", "expected"),
    [
        # 已配登录态却取 0 字 = 接口抖动 → 必须能被告警捞出
        (False, True, logging.WARNING),
        # 没配登录态取 0 字 = 预期行为 → INFO，否则真人用户全被刷警告
        (False, False, logging.INFO),
        # 取到字幕 = 正常
        (True, True, logging.INFO),
        (True, False, logging.INFO),
    ],
)
def test_subtitle_log_level(has_subtitle, logged_in, expected) -> None:
    """日志级别必须按"可不可疑"分。

    破坏性验证：把 `subtitle_log_level` 改成恒 `return logging.INFO`
    → 第一条参数化（已配登录态 + 0 字）红。
    """
    assert subtitle_log_level(has_subtitle, logged_in) == expected


def test_anomaly_suffix_is_constant_and_greppable() -> None:
    """可疑情形要在文案里点明，且只能有一份（便于 grep 统计降级率）。

    运维是靠"逐条查库、比对 extractor"才推出来"5 条全是 ASR"的，
    就因为日志里没有任何可 grep 的标记。
    """
    from app.adapters.bilibili import _SUBTITLE_ANOMALY_SUFFIX

    assert "异常" in _SUBTITLE_ANOMALY_SUFFIX
    assert "0 字" in _SUBTITLE_ANOMALY_SUFFIX
    src = Path(__import__("app.adapters.bilibili", fromlist=["x"]).__file__).read_text(
        encoding="utf-8"
    )
    # 文案只定义一次（避免两处不一致，改一处漏一处）
    literal = '"（异常：已配登录态仍取到 0 字，接口可能抖动，值得重试）"'
    assert src.count(literal) == 1, "异常文案被重复硬编码了"


def test_adapter_wires_the_helper(caplog) -> None:
    """适配器里必须真的用上 `subtitle_log_level()`，不是定义了却没人调。

    这类"函数在但没接上"的缺陷本项目已经踩过：`asr.concurrency` 解析了
    却没人读、`notify_done` 定义了却没被调用。

    破坏性验证：把适配器里的 `_subtitle_log_level` 改成常量 `logging.INFO`
    → 本用例红。
    """
    import app.adapters.bilibili as bmod

    src = Path(bmod.__file__).read_text(encoding="utf-8")
    assert "subtitle_log_level(" in src.split("def subtitle_log_level")[0], (
        "适配器里没有调用 subtitle_log_level() —— 分级逻辑没接上"
    )
    assert "_subtitle_log_level" in src, "日志行没用上算出来的级别"


def test_adapter_logs_bvid_and_counts() -> None:
    """日志必须带 bvid / 字幕字数 / 登录态 —— 缺任何一个都统计不了。"""
    import app.adapters.bilibili as bmod

    src = Path(bmod.__file__).read_text(encoding="utf-8")
    for token in ("bvid", "字幕=%d 字", "登录态=", "→ %s"):
        assert token in src, f"日志模板缺字段：{token}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
