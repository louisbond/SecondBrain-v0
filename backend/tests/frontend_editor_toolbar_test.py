"""编辑器工具栏 20 项源码契约（v71ad 批次 3）。

UI 断言验证「按钮真的能点」，这里验证「20 项清单本身没被改回去」。
每条都能证伪：把对应源码改回旧实现就会红。
"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"

TOOLS = SRC / "composables" / "useEditorTools.js"
OPTIONS = SRC / "components" / "editor" / "vditorOptions.js"
EDITOR = SRC / "components" / "MarkdownEditor.vue"
PICKER = SRC / "composables" / "useLinkPicker.js"
TAG_API = SRC / "api" / "taxonomy.js"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_twenty_features_present_in_declared_order() -> None:
    text = _read(TOOLS)
    block = re.search(r"TOOL_FEATURE_NAMES\s*=\s*\[(.*?)\]", text, re.S)
    assert block, "必须有 20 项语义清单"
    names = re.findall(r"'([^']+)'", block.group(1))
    expected = [
        "undo", "redo", "wikilink", "attach", "tag",
        "list", "ordered-list", "headings", "indent", "embed",
        "bold", "italic", "strike", "highlight", "code",
        "quote", "link", "check", "outdent", "mobile-tools",
    ]
    assert names == expected, f"20 项顺序/命名不对：{names}"

    toolbar = re.search(r"TOOLBAR_FULL\s*=\s*\[(.*?)\]", text, re.S)
    assert toolbar, "TOOLBAR_FULL 必须存在"
    buttons = re.findall(r"'([^']+)'", toolbar.group(1))
    assert all(n in buttons for n in expected), "工具栏按钮漏项"
    assert "'ordered'" not in _read(OPTIONS), "Vditor 不认 ordered，必须是 ordered-list"


def test_mark_and_custom_buttons_wired() -> None:
    options = _read(OPTIONS)
    assert "markdown: { mark: true }" in options, "高亮阅读态渲染没打开"
    assert "TOOLBAR_FULL" in options and "createToolItems" in options
    tools = _read(TOOLS)
    for name in ("wikilink", "attach", "tag", "embed", "highlight", "mobile-tools"):
        assert re.search(rf"['\"]?{re.escape(name)}['\"]?:\s*item\(", tools), (
            f"自定义按钮 {name} 没有实现"
        )
    assert "toggleMark" in tools and "lastIndexOf(mark" in tools, "高亮要能取消"
    assert "dispatchEvent" in tools, "手改 DOM 后必须派 input，否则 v-model 丢内容"


def test_tag_suggest_and_three_picker_modes() -> None:
    assert "/api/tags/suggest" in _read(TAG_API), "前端没接标签候选接口"
    picker = _read(PICKER)
    assert "tagsApi.suggest" in picker, "标签候选没走词表"
    for variant in ("#${title}", "![[${title}]]", "[[${title}]]"):
        assert variant in picker, f"缺少插入形态 {variant}"


def test_mobile_toolbar_rebuilds_and_keeps_value() -> None:
    editor = _read(EDITOR)
    assert "toolbarVariant" in editor and "TOOLBAR_MOBILE" in editor
    assert "rebuildEditor(mode.value, val)" in editor, "切换档位必须复用保内容的重建"
    assert "toggle-tools" in editor, "顶栏要有切换入口"
    # 高亮插入后必须同时通知 v-model 与字数，否则界面数字和正文分叉
    block = re.search(r"highlight:\s*\(\)\s*=>\s*\{(.*?)\}", editor, re.S)
    assert block, "高亮按钮没接线"
    assert "queueEmit()" in block.group(1) and "syncStats()" in block.group(1)
