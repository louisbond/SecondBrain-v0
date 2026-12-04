"""原创区阅读态渲染 `![[图片]]`（v70av）。

## 这个改动保护的是什么

用户 2026-11-26 截图报：原创稿正文里的 `![[assets/xxx.png]]` **只显示成
一行源码**，图片不出来。

根因不是后端 —— `/api/upload/file` 早就通了（200 + image/png + PNG 魔数）。
问题是阅读态走 `RawTextBlock`，那是**逐行纯文本 + 行号**，
`![[...]]` 只是普通字符。

修法：`ContentEditor` 加 `renderImages` 开关，阅读态改走 `renderMarkdown`。
**只有原创区打开它** —— 审阅区/加工区是转写稿场景，行号比图片重要
（用户 2026-11-18 的原始要求），不能跟着变。

## 为什么用源码断言而不是组件测试

这个仓库没有挂 @vue/test-utils，`frontend_mjs_test.py` 跑的是纯 JS 测试。
所以：
  · `renderMarkdown` 用**真实调用**验证（它是纯函数，能直接测）；
  · `ContentEditor` 的接线用**源码断言**（守的是"开关存在且只给原创区开"，
    这不是行为测试，是防回归）。
真实渲染效果由 `tests/_check_v70av_orig_image.py` 在浏览器里验
（断言 `naturalWidth > 0`，不是"img 标签存在"—— 标签在但图裂了也算失败）。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

FRONTEND = BACKEND_DIR.parent / "frontend" / "src"


def _read(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# 1) 渲染函数：真调用
# --------------------------------------------------------------------------


def test_render_markdown_turns_wiki_image_into_img() -> None:
    """`![[assets/x.png]]` 必须变成指向 `/api/upload/file` 的 `<img>`。

    为什么是 `/api/upload/file` 而不是 `/assets/x.png`：
    `<vault>/assets` 和前端构建产物的 `dist/assets` 是两个不同目录，
    直接写相对路径必然 404（v70z 踩过）。
    """
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        import pytest

        pytest.skip("没装 node，跳过（CI 里有 node 时会跑）")

    md = FRONTEND / "utils" / "markdown.js"
    # Windows 下 ESM 动态 import 必须用 file:// URL，
    # 直接给 `D:/...` 会报 ERR_UNSUPPORTED_ESM_URL_SCHEME（protocol 'd:'）。
    uri = md.resolve().as_uri()
    script = (
        f"import('{uri}').then(m => {{"
        f"  const html = m.renderMarkdown('前\\n\\n![[assets/a_2026-11-21_125732.png]]\\n\\n后');"
        f"  process.stdout.write(JSON.stringify({{html}}));"
        f"}});"
    )
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(FRONTEND.parent),
    )
    assert out.returncode == 0, out.stderr[:400]
    html = json.loads(out.stdout)["html"]

    assert "<img" in html, f"没渲染成 img：{html[:200]}"
    assert "/api/upload/file?path=" in html, f"src 没走取图接口：{html[:200]}"
    assert "![[", f"原始语法还留在 html 里：{html[:200]}"
    # 文件名里的下划线不能被当成斜体标记（v70z 踩过：会把 <em> 插进 URL）
    assert "<em>" not in html, f"下划线被误判成斜体：{html[:300]}"


def test_render_markdown_escapes_html() -> None:
    """安全性：笔记内容里的 `<script>` 必须被转义，不能当标签执行。"""
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        import pytest

        pytest.skip("没装 node")

    md = FRONTEND / "utils" / "markdown.js"
    # Windows 下 ESM 动态 import 必须用 file:// URL，
    # 直接给 `D:/...` 会报 ERR_UNSUPPORTED_ESM_URL_SCHEME（protocol 'd:'）。
    uri = md.resolve().as_uri()
    script = (
        f"import('{uri}').then(m => {{"
        f"  const html = m.renderMarkdown('<script>alert(1)</script>');"
        f"  process.stdout.write(JSON.stringify({{html}}));"
        f"}});"
    )
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, timeout=60, cwd=str(FRONTEND.parent)
    )
    assert out.returncode == 0, out.stderr[:400]
    html = json.loads(out.stdout)["html"]
    assert "<script>" not in html, f"脚本标签没被转义：{html}"
    assert "&lt;script&gt;" in html, f"转义结果不对：{html}"


# --------------------------------------------------------------------------
# 2) 接线：只给原创区开
# --------------------------------------------------------------------------


def test_content_editor_has_render_images_switch() -> None:
    """`ContentEditor` 必须提供 `renderImages` 且默认关闭。"""
    src = _read("components/ContentEditor.vue")
    assert "renderImages" in src, "没有 renderImages 开关"
    assert "renderImages: { type: Boolean, default: false }" in src, (
        "默认必须是 false —— 默认打开会让审阅区/加工区一起失去行号"
    )
    assert "renderMarkdown" in src, "没接 renderMarkdown"
    assert "ce-md-body" in src, "没渲染分支的容器"


def test_only_original_view_enables_render_images() -> None:
    """**只有原创区**打开它。四处复用里多开一处就是回归。

    这是本改动最容易犯的错：图省事把 `render-images` 加到所有
    `ContentEditor` 上，于是审阅转写稿也没行号了 ——
    用户 2026-11-18 明确要求"阅读模式含行号"。
    """
    users = [
        "views/OriginalView.vue",
        "views/process/ReviewCard.vue",
        "views/workbench/ReviewSection.vue",
    ]
    enabled = []
    for rel in users:
        src = _read(rel)
        # 只看 <ContentEditor ...> 标签内部（别的组件写 render-images 不算）
        for block in src.split("<ContentEditor")[1:]:
            head = block.split(">", 1)[0]
            if "render-images" in head:
                enabled.append(rel)
    assert enabled == ["views/OriginalView.vue"], (
        f"render-images 只该在原创区打开，实际在：{enabled}"
    )


def test_mode_hint_reflects_actual_behavior() -> None:
    """阅读态提示必须跟着模式变，不能永远写「带行号」。

    原创区没有行号了还写"带行号"，是**误导读者的文案 bug**。
    """
    src = _read("components/ContentEditor.vue")
    assert "渲染图片" in src, "没有对应的提示文案"
    assert "renderImages ? '阅读模式 · 渲染图片" in src, (
        "提示没按 renderImages 分支"
    )
