"""知识图谱三层分树 + 节点操作（v71w，2026-11-30）。

## 用户原话

「b层文件分区不了，知识图谱中的节点要能点击进行操作删改移动操作。
 a/b/c 层要分成三棵树状图，三棵树上的节点可以各自有自己的关系，
 就像【全知识】app 中人物/事件关系图一样」。

## 这次改了什么

1. `graph_service.build()` 的 `level` 参数补上 `inbox`（A 层）
   —— 原来只认 `note`/`processed`，而 A 层是三层里条数最多的
2. 新增 `build_three_trees()`：一次返回三棵树，前端本地切换
3. 新增节点操作：改名（同时改文件名+title）、移动到别的层、手动连关系
4. 新增 `graph_edges` 表存手动关系（与正文双链推导的自动边分开）

## 本文件钉住什么

① 三层都能单独成图，且节点不串层
② 手动关系边能存/取/删，且与自动边区分
③ 改名必须**同时**改文件名和 title（只改一个会让双链断掉）
④ 移动只允许在库内（出库=脱离索引，图谱立刻看不到它）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO = BACKEND_DIR.parent
FRONTEND = REPO / "frontend" / "src"

sys.path.insert(0, str(BACKEND_DIR))

#: 三层的 level 取值（与 notes 表的 level 字段一致）。
LEVELS = ("inbox", "processed", "note")


def _read(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


def _strip_comments(src: str) -> str:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(ln.split("//")[0] for ln in src.splitlines())


# ------------------------------------------------------------ 后端：三层过滤


def test_build_accepts_all_three_levels() -> None:
    """`build()` 必须认全三层 —— 漏 `inbox` 是最容易犯的错。

    原来只判 `level in ("note", "processed")`，而 `notes` 表里
    `inbox` 有 19 条（三层里最多）。也就是"按层看图"一直是残缺的。
    """
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def build(")
    body = src[i : i + 3000]
    for lv in LEVELS:
        assert f'"{lv}"' in body, f"build() 的 level 分支漏了 {lv}"
    assert 'if level in ("inbox", "note", "processed")' in body, (
        "level 过滤条件没有同时包含三层"
    )


def test_three_trees_method_exists() -> None:
    """必须有一次返回三棵树的方法（前端切换要瞬时）。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    assert "def build_three_trees(" in src, "缺少 build_three_trees()"
    i = src.index("def build_three_trees(")
    body = src[i : i + 2500]
    for lv in LEVELS:
        assert f'"{lv}"' in body, f"build_three_trees 没遍历 {lv}"


def test_three_trees_isolated_per_level() -> None:
    """三棵树必须各自独立构图（不能混在一起）。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def build_three_trees(")
    body = src[i : i + 2500]
    assert "level=key" in body or "level=lv" in body, (
        "build_three_trees 没有按层调用 build() —— 三棵树会混在一起"
    )


# ------------------------------------------------------------ 后端：节点操作


def test_rename_changes_both_filename_and_title() -> None:
    """改名必须同时改文件名与 title。

    只改文件名 → 列表/图谱还显示旧名（它们读 title）。
    只改 title → 双链 `[[旧名]]` 解析不到文件。
    """
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def rename_node(")
    body = src[i : i + 3000]
    assert "p.rename(target)" in body, "没改文件名 —— 双链会断"
    assert 'fm["title"]' in body, "没改 frontmatter 的 title —— 列表还显示旧名"
    assert "reindex_one" in body, "改名后没重建索引 —— 搜索/图谱还是旧的"


def test_rename_blocks_path_escape() -> None:
    """改名后的路径必须在库内（防止改到库外）。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def rename_node(")
    body = src[i : i + 3000]
    assert "relative_to(root" in body, "改名没校验目标是否在库内"


def test_move_stays_inside_vault() -> None:
    """移动目标必须在库内 —— 出库就等于脱离索引。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def move_node(")
    body = src[i : i + 3000]
    assert "relative_to(root" in body, "移动没校验目标目录是否在库内"
    assert "shutil.move" in body, "没有真的移动文件"


def test_move_cleans_old_index() -> None:
    """移动后必须清掉旧路径索引，否则图谱留幽灵节点。

    v71ac 批次 2：改成统一走 relink 原语（它内部 UPDATE notes.note_path
    并重建 links 表），不再手写 `DELETE FROM notes` —— 两套实现必然发散。
    """
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def move_node(")
    body = src[i : i + 3000]
    assert "relink_with_capture" in body, "移动后没走 relink —— 旧索引与双链都会断"
    assert "rs.capture(root)" in body, "capture 必须在物理移动之前"


# ------------------------------------------------------------ 后端：手动关系


def test_graph_edges_table_declared() -> None:
    """`graph_edges` 表必须建（手动关系要落库）。"""
    src = (BACKEND_DIR / "app" / "core" / "db.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS graph_edges" in src, (
        "没有 graph_edges 表 —— 手动连的关系存不下来"
    )


def _build_body(src: str) -> str:
    """取 `build()` 的函数体（按缩进边界，不按固定字符数）。

    ## 为什么不能用 `src[i:i+12000]`

    原来就是这么写的，v71aa 给 build() 加了几段注释之后，
    `manual_edges()` 落到了 12000 字符窗口之外，测试直接变红 ——
    但代码**一点没坏**。固定窗口的测试会随无关改动漂移，
    而且失效方向是"假红"（更糟的是改成假绿）。
    """
    i = src.index("def build(")
    # 从 def 行之后开始，找到第一个缩进回到 4 空格（或更少）的顶层 def
    rest = src[i:]
    lines = rest.split("\n")
    out = [lines[0]]
    for line in lines[1:]:
        if line.startswith("    def ") or (line and not line.startswith(" ") and line.strip()):
            break
        out.append(line)
    return "\n".join(out)


def test_manual_edges_merged_into_graph() -> None:
    """手动边要合进 build() 的结果，且带 manual 标记。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    assert 'kind": "manual"' in src or '"manual": True' in src, (
        "自动边与手动边没有区分标记"
    )
    body = _build_body(src)
    assert "manual_edges()" in body, "build() 没有合并手动边 —— 连了也看不见"


def test_manual_edge_skips_dangling() -> None:
    """手动边两端找不到节点时要跳过，不能画出悬空的线。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("manual_edges()", src.index("def build("))
    body = src[i : i + 1200]
    assert "continue" in body, "手动边没有跳过无效端点的逻辑"


def test_manual_edges_survives_missing_table() -> None:
    """老库没有 graph_edges 表时不能整页崩。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def manual_edges(")
    body = src[i : i + 800]
    assert "except" in body, "manual_edges 没兜底 —— 老库会 500"


# ------------------------------------------------------------ 接口与前端


def test_api_endpoints_exist() -> None:
    """四个操作端点都要有。"""
    src = (BACKEND_DIR / "app" / "api" / "routes" / "workbench.py").read_text(
        encoding="utf-8"
    )
    for ep in (
        "@router.get(\"/graph/three-trees\")",
        "@router.post(\"/graph/rename\")",
        "@router.post(\"/graph/move\")",
        "@router.post(\"/graph/edge\")",
    ):
        assert ep in src, f"缺少端点 {ep}"


def test_frontend_component_wired() -> None:
    """首页必须真的用三棵树组件，而不是还挂着旧的单图。"""
    home = _strip_comments(_read("views/HomeView.vue"))
    assert "GraphThreeTrees" in home, "首页没接入三棵树组件"
    assert "<Graph3D" not in home, "首页还直接挂着旧的单图 Graph3D"


def test_frontend_three_tabs() -> None:
    """三棵树组件要有 A/B/C 三个切换 tab。"""
    comp = _read("components/GraphThreeTrees.vue")
    for key in LEVELS:
        assert f"'{key}'" in comp, f"三棵树组件缺 {key} 层"
    assert "TREE_TABS" in comp, "没有层切换定义"
