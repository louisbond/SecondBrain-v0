"""v68 新功能的行为测试。

覆盖三条改动，每条都是"看起来能用、其实容易错"的地方：

1. **报表周期计算**：日报/周报/月报的起止日期。周报最容易错
   （ISO 周一 vs 周日、跨年周），用固定时间点断言。
2. **加工区状态门槛**：`extracted`（待审阅）不能再出现在 AI 总结选择区。
   这是用户明确指出的流程错误，必须有回归保护。
3. **审阅通过接受三种来源状态**：extracted / pending_review / ai_failed
   都要能通过，否则转写内容会"永远卡在审阅区点不动"。
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.recap_service import RecapService  # noqa: E402


def _svc() -> RecapService:
    """只借 `_period_of` 这个纯计算，不需要真库。"""
    return RecapService.__new__(RecapService)


def test_daily_period() -> None:
    svc = _svc()
    label, start, end = svc._period_of("daily", datetime(2026, 11, 21, 15, 30))
    assert start == end == "2026-11-21"
    assert "日报" in label


def test_weekly_period_is_monday_to_sunday() -> None:
    """周报必须周一到周日。2026-11-21 是周六 → 本周一是 11-16。"""
    svc = _svc()
    label, start, end = svc._period_of("weekly", datetime(2026, 11, 21, 15, 30))
    assert start == "2026-11-16", f"周一算错了：{start}"
    assert end == "2026-11-22", f"周日算错了：{end}"


def test_weekly_period_on_monday_itself() -> None:
    """周一当天算周期，起点就是当天（边界：weekday()==0）。"""
    svc = _svc()
    _, start, end = svc._period_of("weekly", datetime(2026, 11, 16, 9, 0))
    assert start == "2026-11-16"
    assert end == "2026-11-22"


def test_monthly_period_last_day() -> None:
    """月报要覆盖到当月最后一天。11 月是 30 天。"""
    svc = _svc()
    label, start, end = svc._period_of("monthly", datetime(2026, 11, 21))
    assert start == "2026-11-01"
    assert end == "2026-11-30", f"月末算错了：{end}"
    assert "2026-11" in label


def test_monthly_period_february_leap() -> None:
    """2 月边界（2028 是闰年，应有 29 号）。这里用算法验证不靠手算。"""
    svc = _svc()
    _, start, end = svc._period_of("monthly", datetime(2028, 2, 10))
    assert start == "2028-02-01"
    assert end == "2028-02-29", f"闰年 2 月算错了：{end}"


def test_monthly_period_december_rolls_year() -> None:
    """12 月的"下月 1 号"要跨年，不能算出 12 月 32 号这种。"""
    svc = _svc()
    _, start, end = svc._period_of("monthly", datetime(2026, 12, 15))
    assert start == "2026-12-01"
    assert end == "2026-12-31", f"跨年月末算错了：{end}"


def test_invalid_kind_raises() -> None:
    """未知类型要报错，而不是静默生成一份周的。"""
    svc = _svc()
    try:
        svc._period_of("yearly")
    except ValueError:
        return
    raise AssertionError("未知的报表类型应该抛 ValueError")


def test_processing_gate_excludes_unreviewed() -> None:
    """加工区不能收 `extracted`（待审阅）—— 用户明确指出的流程错误。

    这条用**静态检查**而不是拉起前端：它在 useReview.js 的 computed 里，
    但语义是"哪些状态能进 AI 总结选择区"，属于规则，改坏了很难发现。
    """
    src = (
        BACKEND_DIR.parent / "frontend" / "src" / "composables" / "useReview.js"
    ).read_text(encoding="utf-8")
    # 找到 rawList 那行，断言里面没有 extracted / extract_failed
    for line in src.splitlines():
        if "const rawList = manual.filter" in line:
            assert "extracted" not in line, (
                f"rawList 又收 extracted 了（待审阅不该进加工区）：{line.strip()}"
            )
            assert "extract_failed" not in line, (
                f"rawList 收了 extract_failed（没正文，进加工区没意义）：{line.strip()}"
            )
            return
    raise AssertionError("没找到 rawList 的定义，检查 useReview.js 是否被改结构")


def test_parsed_from_excludes_extracted() -> None:
    """后端 `_PARSED_FROM` 也不能含 extracted（否则 AI 能直接推未审阅的条目）。"""
    src = (BACKEND_DIR / "app" / "api" / "routes" / "workbench.py").read_text(
        encoding="utf-8"
    )
    for line in src.splitlines():
        if line.startswith("_PARSED_FROM = "):
            assert "extracted" not in line, f"_PARSED_FROM 含 extracted：{line.strip()}"
            return
    raise AssertionError("没找到 _PARSED_FROM 定义")


def test_confirm_collect_accepts_review_states() -> None:
    """审阅通过要接受 extracted / pending_review / ai_failed 三种来源。"""
    src = (BACKEND_DIR / "app" / "api" / "routes" / "items.py").read_text(encoding="utf-8")
    assert '{"extracted", "pending_review", "ai_failed"}' in src, (
        "confirm_collect 没接受三种来源状态 —— 转写内容会卡在审阅区点不动"
    )
