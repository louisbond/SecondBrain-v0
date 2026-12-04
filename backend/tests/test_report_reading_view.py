"""v71ar：报表阅读视图与表格/Mermaid/高亮渲染契约。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT.parent / "frontend" / "src"
MODAL = FE / "components" / "ReportModal.vue"
COMP = FE / "composables" / "useReportMarkdown.js"
RECAP = ROOT / "app" / "services" / "recap_service.py"


def test_report_modal_renders_markdown_reading_view() -> None:
    src = MODAL.read_text(encoding="utf-8")
    assert "useReportMarkdown" in src
    assert "viewMode" in src
    assert 'v-html="bodyHtml"' in src
    assert 'class="rp-scroll md-body"' in src
    assert "min(980px" in src and "min(88vh" in src
    assert "右上角浮窗" not in src


def test_report_markdown_uses_local_libraries() -> None:
    src = COMP.read_text(encoding="utf-8")
    assert "markdown-it" in src or "MarkdownIt" in src
    assert "mermaid" in src
    assert "highlight.js" in src
    assert "html: false" in src, "必须转义原始 HTML"


def test_report_body_has_table_and_mermaid() -> None:
    src = RECAP.read_text(encoding="utf-8")
    start = src.index("def _render_report(")
    end = src.index("\ndef ", start + 10)
    body = src[start:end]
    assert "| 指标 | 数量 |" in body
    assert "```mermaid" in body
    assert "xychart-beta" in body
