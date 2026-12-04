"""接口设置浮层稳定性源码契约（v71aj）。改回旧写法就会红。"""
from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"
PANEL = SRC / "components" / "AiProfilePanel.vue"


def test_panel_loads_on_mount_and_refreshes_silently() -> None:
    text = PANEL.read_text(encoding="utf-8")
    assert "onMounted(() => load())" in text, "必须在挂载时先读一次，打开才有现成列表"
    assert "load(true)" in text, "打开时只能静默刷新，不能切 loading 态"
    assert "v-if=\"loading && !profiles.length\"" in text, (
        "加载文案不能顶掉已有列表，否则面板高度会跳"
    )
    assert "async function load(silent = false)" in text
    assert "Date.now() - lastLoadedAt > 3000" in text, "刚读过就不能再刷一次列表（会重绘闪一下）"
    assert "transform: translateZ(0)" in text, "弹层要有独立合成层，避免 WebView2 残影"
