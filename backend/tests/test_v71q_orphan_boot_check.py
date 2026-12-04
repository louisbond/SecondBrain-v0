"""启动自检：前端产物孤儿 chunk 检测（v71q，2026-11-30）。

## 背景

台账 P16 复发过 4 次，现象都是"某页加载旧代码 / 你说改了没效果"。
根因：运行目录里同时躺了新老两套 `assets/*.js`，WebView2 命中旧的。

原来只有 `scripts/sync_frontend.py --check-orphans` 能查，
但**打包后的 exe 不带 `scripts/`**，运行时自检 import 不到 ——
只能靠人记得部署前手工跑一次。忘了就漏。

现在实现挪进 `app/core/frontend_path.py`（一定会被打包），
启动时由 `_boot_check_frontend` 扫一遍写日志。

## 本文件钉住什么

1. 真的能查出孤儿（造一个假文件）
2. **不误报动态 import 的 chunk**（最关键 —— 见下方说明）
3. 目录不存在 / 没 index.html 时不炸
4. 启动线程真的挂上了（防"写了函数没人调"）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


def _make_dist(tmp_path: Path, *, with_orphan: bool = False) -> Path:
    """造一个最小的前端产物目录。

    结构模仿真实产物：
      · index.html 只引用入口 a
      · a.js 动态 import 了 b（代码分割）
      · 可选：加一个谁都不引用的 c
    """
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)

    (dist / "index.html").write_text(
        '<script type="module" src="/assets/index-AAAA.js"></script>',
        encoding="utf-8",
    )
    # 入口：动态 import 兄弟 chunk（Vite 代码分割的真实形态）
    (assets / "index-AAAA.js").write_text(
        'const m = await import("./View-BBBB.js");',
        encoding="utf-8",
    )
    (assets / "View-BBBB.js").write_text("export default {}", encoding="utf-8")
    (assets / "index-CCCC.css").write_text(".a{color:red}", encoding="utf-8")
    # CSS 被 index.html 引用
    html = dist / "index.html"
    html.write_text(
        html.read_text(encoding="utf-8")
        + '\n<link rel="stylesheet" href="/assets/index-CCCC.css">',
        encoding="utf-8",
    )

    if with_orphan:
        (assets / "index-OLD123.js").write_text("// 旧构建残留", encoding="utf-8")
    return dist


def test_no_orphan_when_clean(tmp_path: Path) -> None:
    """干净产物 → 零孤儿。"""
    from app.core.frontend_path import find_orphan_assets

    dist = _make_dist(tmp_path)
    assert find_orphan_assets(dist) == []


def test_detects_orphan(tmp_path: Path) -> None:
    """**核心**：造一个没人引用的文件，必须被查出来。

    破坏性验证：把 `find_orphan_assets` 的 `files - referenced`
    改成 `files`（即什么都不算被引用）→ 本用例红。
    """
    from app.core.frontend_path import find_orphan_assets

    dist = _make_dist(tmp_path, with_orphan=True)
    orphans = find_orphan_assets(dist)
    names = [p.name for p in orphans]
    assert "index-OLD123.js" in names, f"孤儿没查出来，实际：{names}"
    assert len(orphans) == 1, f"误报了别的文件：{names}"


def test_dynamic_import_not_orphan(tmp_path: Path) -> None:
    """**关键**：只被兄弟 chunk 动态 import 的文件，不算孤儿。

    ## 为什么这条最重要

    真实产物里，`index-BzBQJFYZ.js`（1MB tslib）只被 `NoteView`
    通过 `import("./index-BzBQJFYZ.js")` 加载，`index.html` 完全没提到它。

    如果判据写成"只看 index.html 引用"，这两个 1MB 就会被误报成孤儿 ——
    用户看到告警去删，页面直接白屏。

    本用例造的就是这个形态：`View-BBBB.js` 只被 `index-AAAA.js` import。
    """
    from app.core.frontend_path import find_orphan_assets

    dist = _make_dist(tmp_path)
    # View-BBBB.js 不在 index.html 里，只在 index-AAAA.js 里被 import
    html_text = (dist / "index.html").read_text(encoding="utf-8")
    assert "View-BBBB" not in html_text, "测试数据本身有问题：index.html 不该提到它"

    names = [p.name for p in find_orphan_assets(dist)]
    assert "View-BBBB.js" not in names, (
        "把动态 import 的 chunk 误判成孤儿了 —— 用户照此删除会白屏"
    )


def test_missing_dist_returns_empty(tmp_path: Path) -> None:
    """目录不存在 → 空列表，不抛异常。"""
    from app.core.frontend_path import find_orphan_assets

    assert find_orphan_assets(tmp_path / "nope") == []


def test_no_index_html_still_works(tmp_path: Path) -> None:
    """没有 index.html 时不炸（只扫 assets 内部引用）。"""
    from app.core.frontend_path import find_orphan_assets

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "a.js").write_text("import('./b.js')", encoding="utf-8")
    (dist / "assets" / "b.js").write_text("x", encoding="utf-8")
    (dist / "assets" / "c.js").write_text("y", encoding="utf-8")

    names = [p.name for p in find_orphan_assets(dist)]
    assert "c.js" in names, f"没 index.html 时应只按内部引用判断，实际：{names}"
    assert "b.js" not in names, "a.js 引用了 b.js，不该判孤儿"


def test_check_frontend_assets_shape(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """`check_frontend_assets()` 的返回结构要对（启动线程靠它）。"""
    from app.core import frontend_path as fp

    dist = _make_dist(tmp_path, with_orphan=True)
    monkeypatch.setattr(fp, "find_frontend_dist", lambda: str(dist))

    snap = fp.check_frontend_assets()
    assert snap["dist"] == str(dist)
    assert snap["ok"] is False
    assert "index-OLD123.js" in snap["orphans"]


def test_check_frontend_assets_ok_when_no_dist(monkeypatch) -> None:  # noqa: ANN001
    """没构建前端（API-only）不算错误 —— `ok` 必须为 True。"""
    from app.core import frontend_path as fp

    monkeypatch.setattr(fp, "find_frontend_dist", lambda: None)
    snap = fp.check_frontend_assets()
    assert snap["dist"] is None
    assert snap["ok"] is True
    assert snap["orphans"] == []


def test_boot_check_is_wired_into_lifespan() -> None:
    """启动线程必须真的挂上（防"写了函数没人调"）。

    本项目已经栽过多次"清理代码很完美但从不执行"
    （v71h 的 `_requeue_running_on_exit` 就是写了从没被调用）。
    """
    src = (BACKEND_DIR / "app" / "main.py").read_text(encoding="utf-8")
    # 去掉注释再找，避免 docstring 里的字样误判
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    code = re.sub(r"#[^\n]*", "", code)
    assert "def _boot_check_frontend" in code, "自检函数不存在"
    assert "target=_boot_check_frontend" in code, (
        "自检函数定义了但没挂到线程上 —— 启动时根本不会跑"
    )
