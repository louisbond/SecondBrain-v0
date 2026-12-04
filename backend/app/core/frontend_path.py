"""前端构建产物的定位（`main` 与 `/api/capabilities` 共用）。

## 为什么抽成单独模块

`/api/capabilities` 要回答「前端到底构建了没有」——这个判断必须和
**真正挂载静态文件的那段逻辑是同一份**。各写一份的结果是自相矛盾：
capabilities 说构建好了、打开页面却只看到
`{"message":"SecondBrain 后端已启动，前端尚未构建"}`，
或者反过来（能力说没构建、页面其实正常）——两种都让人无从排查。

原本这段逻辑在 `app/main.py` 里。挪出来之后，`main` 只负责挂载，
判断只有一处。

## v71q（2026-11-30）：孤儿 chunk 检测也放在这里

`find_orphan_assets()` 原来只写在 `scripts/sync_frontend.py` 里。
但**打包后的 exe 不带 `scripts/` 目录**，运行时想自检就 import 不到 ——
于是只能靠人记得在部署前手工跑一次脚本。

现在实现挪进本模块（属于 `app` 包，一定会被打包），
两处共用同一份代码：
  · `scripts/sync_frontend.py` 部署前检查
  · `app/main.py` 启动自检（写日志 + 诊断页可见）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from app.core.config import get_config


def find_frontend_dist() -> Any:
    """定位前端构建产物目录；找不到返回 None（走 API-only 模式）。

    判定标准是 **`index.html` 真的存在**，不是"目录存在"：
    实测踩过 `frontend/dist` 只剩 `assets/`、没有 index.html 的情况
    （被中断的构建），目录在、页面起不来。
    """
    cfg = get_config()
    candidates: list[Any] = [
        cfg.data_dir.parent / "frontend" / "dist",
        # backend/app/core/frontend_path.py → 上三级是项目根 → frontend/dist
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "frontend", "dist"),
        os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "..", "frontend", "dist"
        ),
    ]
    # 打包态：前端在 _MEIPASS/frontend/dist
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, os.path.join(meipass, "frontend", "dist"))

    for path in candidates:
        p = os.path.abspath(str(path))
        if os.path.isdir(p) and os.path.exists(os.path.join(p, "index.html")):
            return p
    return None


def find_orphan_assets(root: Any) -> list[Path]:
    """找出 `assets/` 里**没有任何文件引用**的 js/css。

    ## 为什么需要（台账 P16 复发×4 的根因）

    构建产物目录里会残留旧 hash 文件。它们不被任何页面加载，
    却会被同步进运行目录。历史上造成过四次事故，表现都是
    "某页加载旧代码 / 你说改了没效果"：运行目录里同时存在新旧两套 chunk，
    WebView2 命中旧的。

    ## 判定方式

    扫 `assets/` 里每个 js/css 的**全部内容** + 顶层 `index.html`，
    只要某个文件名在任意一处出现过，就算"被引用"。

    ⚠️ **不能只看 `index.html` 直接引用**：Vite 的代码分割会产生多个
    入口级 chunk，它们由兄弟 chunk 通过 `import("./xxx.js")` 动态加载。
    实测 `index-BzBQJFYZ.js`（1MB tslib）只被 `NoteView` 动态 import、
    `index-lkNgILTm.js`（vendor）只被 `markdown` 动态 import ——
    只查 index.html 会把它们误判成孤儿。

    ## 只报告，不删除

    删错的代价比留着大（可能删掉正在被动态加载的 chunk）。
    调用方自己决定怎么处理。

    :param root: 前端产物目录（含 `index.html` 与 `assets/`）
    :returns: 孤儿文件路径列表（已排序）；目录不存在时返回空列表
    """
    base = Path(root)
    assets = base / "assets"
    if not assets.is_dir():
        return []

    files = {p.name for p in assets.iterdir() if p.is_file() and p.suffix in (".js", ".css")}
    if not files:
        return []

    candidates = [p for p in assets.iterdir() if p.is_file() and p.suffix in (".js", ".css")]
    index_html = base / "index.html"
    if index_html.is_file():
        candidates.append(index_html)

    referenced: set[str] = set()
    for p in candidates:
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name in files:
            if name in text:
                referenced.add(name)

    return sorted(assets / n for n in files - referenced)


def check_frontend_assets() -> dict[str, Any]:
    """启动自检用：一次性拿到前端产物的健康快照。

    返回字段：
      · `dist`:     产物目录（None = 没构建，走 API-only）
      · `orphans`:  孤儿 chunk 的**文件名列表**（便于写日志，不含绝对路径）
      · `ok`:       无孤儿即 True

    找不到产物时 `ok=True`（"没前端"是另一种合法状态，不算错误）。
    """
    dist = find_frontend_dist()
    if not dist:
        return {"dist": None, "orphans": [], "ok": True}
    orphans = [p.name for p in find_orphan_assets(dist)]
    return {"dist": str(dist), "orphans": orphans, "ok": not orphans}
