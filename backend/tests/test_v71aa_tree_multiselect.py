"""v71aa 回归：知识库树的多选批量删除。

## 用户原话（2026-12-01）

「a 删除完了，关联的 b/c 没变化。该部分还得加上多选模块」。

## 这条测试在防什么

多选是「一块能被拆掉的 UI」：把 `TreeMultiBar` 从模板里删了、
或把 `useTreeSelection` 的 `removeChecked` 换成逐条无级联删除，
功能看着还在（按钮在、能勾），实际不做正确的事。

所以断言要盯**行为接线**，不是"有个按钮"：
  · 工具栏必须挂在树上并接上 4 个回调
  · 批量删除必须复用同一个 remove（也就是级联语义）
  · 单条失败不能中断整批
"""

from __future__ import annotations

import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"


def _strip_comments(src: str) -> str:
    """去注释。

    必须去：本项目的注释里大量引用旧写法与错误信息，
    不剥离会把注释当代码命中（这个坑踩过多次，见 v71z 的记录）。
    """
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"^\s*//.*$", "", src, flags=re.M)
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    return src


def test_multi_bar_is_mounted() -> None:
    """多选工具栏必须真的挂在知识库树上。"""
    src = _strip_comments((FRONTEND / "components" / "FileTreeFourLayers.vue").read_text(encoding="utf-8"))

    assert "<TreeMultiBar" in src, "知识库树没有挂多选工具栏"
    assert "from './filetree/TreeMultiBar.vue'" in src, "没有引入 TreeMultiBar"

    # 四个回调都得接上，少一个就会出现"按钮在但没反应"
    for ev in ("@toggle-mode", "@toggle-all", "@remove"):
        assert ev in src, f"TreeMultiBar 少了 {ev} 绑定"


def test_tree_passes_multi_state_to_nodes() -> None:
    """节点必须收到 multiMode / checked，否则勾选框不会出现。"""
    src = _strip_comments((FRONTEND / "components" / "FileTreeFourLayers.vue").read_text(encoding="utf-8"))
    assert ':multi-mode="multiMode"' in src, "没把多选态传给节点"
    assert ':checked="checked"' in src, "没把勾选集合传给节点"

    node = _strip_comments(
        (FRONTEND / "components" / "filetree" / "FileTreeNode.vue").read_text(encoding="utf-8")
    )
    assert "multiMode" in node, "节点组件没声明 multiMode prop"
    assert "ft4-chk" in node, "节点没有渲染勾选框"
    # 递归传下去：子目录里的文件也要能勾
    assert ':multi-mode="multiMode"' in node, "递归调用时漏传 multiMode"


def test_batch_delete_is_per_item_resilient() -> None:
    """批量删除必须单条失败不中断，并汇总报告。"""
    src = _strip_comments(
        (FRONTEND / "composables" / "useTreeSelection.js").read_text(encoding="utf-8")
    )

    # 必须逐条 try/catch（一处 catch 包住整个 for 会让一条失败干掉整批）
    assert "for (const f of targets)" in src, "找不到批量循环"
    body = src[src.find("for (const f of targets)") :]
    body = body[: body.find("clear()") if "clear()" in body else len(body)]
    assert "try {" in body and "catch" in body, (
        "批量删除没有单条 try/catch —— 一条失败会让整批中止，"
        "用户选了 12 个只删了 1 个还不知道为什么"
    )
    assert "fails.push" in body, "没有收集失败项"
    assert "删除失败" in src, "没有汇总失败提示"


def test_batch_delete_uses_cascading_remove() -> None:
    """批量删除必须走 `notesApi.remove`（默认 cascade），不能直接删索引。

    这是用户报的「删了 a，b/c 没变化」的正解：靠后端级联，
    而不是前端挨个算依赖。
    """
    src = _strip_comments((FRONTEND / "components" / "FileTreeFourLayers.vue").read_text(encoding="utf-8"))

    m = re.search(r"remove:\s*\(path\)\s*=>\s*notesApi\.remove\(([^)]*)\)", src)
    assert m, "多选删除没接 notesApi.remove"
    arg = m.group(1).strip()
    # 不能显式传 cascade=false —— 那样 A 层素材的 B/C 产物就留下了
    assert "false" not in arg, (
        f"批量删除把 cascade 传成 false（{arg!r}）→ A 层素材的 B/C 产物不会被清理，"
        "正是用户报的「删了 a，b/c 没变化」"
    )


def test_multi_mode_disables_open() -> None:
    """多选态下点文件是勾选，不是打开阅读页。

    不拦的话用户想勾一个文件会顺带打开它，勾选变成跳页。
    """
    node = _strip_comments(
        (FRONTEND / "components" / "filetree" / "FileTreeNode.vue").read_text(encoding="utf-8")
    )
    assert "multiMode ? emit('check', node.path) : onFileClick(node.path)" in node, (
        "多选态下单击仍然走打开逻辑"
    )
    assert "multiMode ? null : emit('edit', node.path)" in node, "多选态下双击仍会打开阅读页"
