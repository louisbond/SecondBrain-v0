"""v73：刷新只读 + 重启挂在卡顿告警的 ↻ 重试按钮。

v71aq 的老断言是全文 grep 字符串 —— `:disabled` 出现在别的按钮上也能过，
是典型假绿。这里改成**按代码块定位**再断言，写回旧行为必红。
"""
from __future__ import annotations

from pathlib import Path

FE = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"
BAR = FE / "components" / "GlobalTaskBar.vue"
COMP = FE / "composables" / "useQuickRestart.js"
TASKS = FE / "composables" / "useGlobalTasks.js"


def _button_block(src: str, marker: str) -> str:
    """取包含 marker 的那个 <button>...</button> 块。"""
    i = src.index(marker)
    start = src.rfind("<button", 0, i)
    end = src.index("</button>", i) + len("</button>")
    assert start >= 0, f"找不到 {marker} 所在的 button"
    return src[start:end]


def test_refresh_button_is_read_only() -> None:
    src = BAR.read_text(encoding="utf-8")
    btn = _button_block(src, 'class="gtb-refresh"')
    assert "⟳ 刷新" in btn, "刷新按钮文案"
    assert "@click=\"onRefreshClick\"" in btn, "刷新按钮没绑处理函数"
    # v73：刷新按钮不该再 disabled，也不该再调 quickRestart
    assert ":disabled" not in btn, "只读刷新不该被 busy 禁用"
    assert "quickRestart" not in btn

    # onRefreshClick 必须只调 refresh，不能碰 quickRestart
    i = src.index("function onRefreshClick()")
    body = src[i : src.index("}", i) + 1]
    assert "refresh()" in body
    assert "quickRestart" not in body


def test_restart_wired_to_stalled_retry_button() -> None:
    src = BAR.read_text(encoding="utf-8")
    # 卡顿告警里的 ↻ 重试按钮才是重启入口
    i = src.index("async function onRetryStalled()")
    body = src[i : src.index("\n}", i) + 2]
    assert "quickRestart()" in body, "重启没挂到卡顿重试按钮"

    # useQuickRestart 仍保留（确认框 + retryItem + refresh）
    comp = COMP.read_text(encoding="utf-8")
    assert "会丢掉已转进度，从头重来" in comp, "确认文案必须说清丢进度"
    assert "retryItem(item)" in comp
    assert "if (!okGo) return false" in comp, "拒确认不能动任务"


def test_refresh_never_calls_requeue_endpoint() -> None:
    tasks = TASKS.read_text(encoding="utf-8")
    start = tasks.index("refresh: async () => {")
    body = tasks[start : tasks.index("\n    }", start)]
    assert "workbenchApi.refresh()" not in body, "refresh 仍在调会改数据的端点"
    assert "await pollAll()" in body, "refresh 不再拉数据"
    assert "emitDataChanged('refresh')" in body, "refresh 广播不能丢"
