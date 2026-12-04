"""v71z 回归：api.get 不解包，调用方必须自己取字段。

## 为什么需要这条（用户 2026-12-01）

文件管理页整页报废：底部红字「读取文件列表失败：t is not iterable」。

根因：后端 `/api/workbench/vault-tree` 返回 `{tree: [...]}`，
`api.get` **不会自动解包**（这是项目里反复踩的坑，Comment 都写过），
而 `FilesView.load()` 直接把它塞进 `for (const n of tree)`。

首页 `HomeView.loadNotes()` 有兜底，`FilesView` 漏了 —— 同一个接口
两处调用，一处正确一处崩溃，说明"每次调用都要记得解包"这种约定
靠人是守不住的。所以用测试钉住。

## 这条测试能失败吗

把 `FilesView.vue` 里的
    const res = await workbenchApi.vaultTree()
    const tree = Array.isArray(res) ? res : res?.tree
改回
    const tree = await workbenchApi.vaultTree()
这条就红。已实测（见提交说明）。
"""

from __future__ import annotations

import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"


def _strip_comments(src: str) -> str:
    """去掉注释。

    **必须去**：本项目的注释里大量引用旧写法和错误信息
    （"以前直接把它当数组"、"报 is not iterable"），
    不剥离就会把注释当代码命中，产生假红。这个坑踩过多次。
    """
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"^\s*//.*$", "", src, flags=re.M)
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    return src


def test_files_view_unpacks_vault_tree() -> None:
    """文件管理必须从 {tree} 里取数组，不能把响应对象当数组。"""
    src = _strip_comments((FRONTEND / "views" / "FilesView.vue").read_text(encoding="utf-8"))

    assert "workbenchApi.vaultTree()" in src, "FilesView 不再调用 vaultTree？先看是不是换了接口"
    # 必须出现解包
    assert re.search(
        r"const\s+tree\s*=\s*Array\.isArray\(\s*res\s*\)\s*\?\s*res\s*:\s*res\?\.tree",
        src,
    ), (
        "FilesView 没有解包 vaultTree 的响应。\n"
        "后端返回 {tree: [...]}，api.get 不解包，"
        "直接 for...of 会抛 'is not iterable'，整页白屏。"
    )


def test_files_view_layer_compare_uses_key() -> None:
    """layerOf() 返回对象，比层必须比 `.key`。

    ## 踩的是什么

    `layerOf(path)` 返回 `{key, label, cls}`。代码里曾写成
    `if (layerOf(f.path) === '01_Inbox')` —— 对象永远不等于字符串，
    这个判断恒为 false。后果是**A 层素材走普通笔记删除**，
    不会级联删掉它的 B 层成品与归档音频，留下孤儿文件。

    这类错误没有报错、没有日志，只有"删完之后库里还有残留"这种
    很久以后才被发现的现象。
    """
    src = _strip_comments((FRONTEND / "views" / "FilesView.vue").read_text(encoding="utf-8"))

    # 不能出现 layerOf(...) 直接与字符串比较
    bad = re.findall(r"layerOf\([^)]*\)\s*===?\s*['\"]", src)
    assert not bad, f"layerOf() 返回对象，不能直接和字符串比：{bad}"
    bad2 = re.findall(r"['\"]\s*===?\s*layerOf\(", src)
    assert not bad2, f"反向比较同样错：{bad2}"

    # 且必须用 .key 比过至少一次（证明真的在做层判断）
    assert re.search(r"layerOf\([^)]*\)\.key\s*===", src), (
        "找不到 layerOf(...).key === 的用法，层判断可能被删掉了"
    )


def test_graph3d_height_defaults_to_fill_parent() -> None:
    """Graph3D 的 height 默认值必须是 0（撑满父容器）。

    默认 520 会溢出高度不足的卡片：整合区实测可用 447，
    按 520 画就把内容顶出卡片、右侧留空黑带（v71z 用户报的「布局乱了」）。
    """
    src = _strip_comments((FRONTEND / "components" / "Graph3D.vue").read_text(encoding="utf-8"))
    m = re.search(r"height:\s*\{\s*type:\s*Number,\s*default:\s*(\d+)", src)
    assert m, "找不到 height prop 定义"
    assert m.group(1) == "0", (
        f"Graph3D.height 默认值被改成了 {m.group(1)}；"
        "固定像素会溢出高度不足的父容器，必须是 0（撑满）"
    )


def test_homeview_double_click_opens_note() -> None:
    """图谱双击必须走"打开笔记"（路由），不是只高亮文件树。

    v71z 用户报「节点无法双击进行操作」。上一版把 `@open-note`
    绑到了 `openGraphNode`，而它只设 activeNotePath（右侧树高亮），
    页面根本不跳 —— 事件发了、父组件也收到了，用户看到的是"没反应"。
    """
    src = _strip_comments((FRONTEND / "views" / "HomeView.vue").read_text(encoding="utf-8"))

    m = re.search(r"@open-note=\"([^\"]+)\"", src)
    assert m, "GraphThreeTrees 上找不到 @open-note 绑定"
    handler = m.group(1).strip()
    assert "openGraphNode" not in handler, (
        "@open-note 又绑回 openGraphNode 了 —— 它只高亮右侧文件树、不跳转。\n"
        "双击应该走 openNote（router.push 到 /note/...）。"
    )
    assert "openNote" in handler, f"@open-note 应绑 openNote，实际是 {handler!r}"
