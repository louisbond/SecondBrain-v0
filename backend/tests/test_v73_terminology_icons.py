"""v73 第三批：术语拆解 + 图标语言统一（用户可见文案）。

只查用户可见的模板字符串，不碰注释/API 名/函数名。
"""
from __future__ import annotations

import re
from pathlib import Path

FE = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"
BE = Path(__file__).resolve().parent.parent


def _code(rel: str) -> str:
    """剥掉注释和块注释，只看可执行代码/模板。"""
    src = (FE / rel).read_text(encoding="utf-8")
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"^\s*//.*$", "", src, flags=re.M)
    return src


def test_collect_button_says_start_collect() -> None:
    code = _code("views/workbench/CollectSection.vue")
    assert "开始采集" in code, "采集按钮没改叫「开始采集」"
    assert "'解析'" not in code and '"解析"' not in code, "仍有裸「解析」按钮文案"


def test_parse_tab_renamed() -> None:
    code = _code("views/manage/ManagePrompts.vue")
    assert "排版提示词" in code, "提示词 tab 没改名"
    assert "label: '解析'" not in code


def test_ai_summary_wording() -> None:
    code = _code("views/process/ParseSection.vue")
    assert "重新总结" in code, "AI 生成按钮仍在叫「重新生成」"
    be = (BE / "app" / "api" / "routes" / "workbench.py").read_text(encoding="utf-8")
    assert '"生成解析"' not in be, "进度文案仍叫「生成解析」"


def test_rename_wording_unified() -> None:
    for rel in ("views/FilesView.vue", "views/manage/ManageVocab.vue"):
        assert ">改名</button>" not in _code(rel), f"{rel} 仍用「改名」"
    assert ">重命名</button>" in _code("views/FilesView.vue")


def test_no_color_emoji_in_visible_code() -> None:
    """用户可见代码里不该再有彩色 emoji（注释允许留历史说明）。"""
    emoji = re.compile(r"[\U0001F300-\U0001FAFF]")
    offenders: list[str] = []
    for f in FE.rglob("*"):
        if f.suffix not in (".vue", ".js"):
            continue
        code = _code(f.relative_to(FE).as_posix())
        for m in emoji.finditer(code):
            offenders.append(f"{f.relative_to(FE)}:{m.group()}")
    assert not offenders, f"仍有彩色 emoji：{offenders[:10]}"


def test_report_icon_distinct_from_knowledge() -> None:
    """▤=知识库/文档，▥=报表/趋势，不能一字两义。

    v58：原来第二条断言读 `components/FileTree.vue`（v67 起已是零引用
    死代码，T2.10 删除）。真正的意图是"报表按钮不能复用知识库图标"，
    改成检查活代码里 ▥ 只出现在报表入口。
    """
    app_code = _code("App.vue")
    assert "▥ 报表" in app_code, "报表入口仍该用 ▥"
    assert "▤ 报表" not in app_code, "报表按钮不该用知识库图标 ▤"
    assert "icon: '▥'" in _code("components/ReportModal.vue")


def test_v73_silenced_exceptions_now_logged() -> None:
    """v73 收尾：通知/口令生成的异常不能再静默吞掉。"""
    main = (BE / "app" / "main.py").read_text(encoding="utf-8")
    start = main.index("def run() -> None:")
    run_body = main[start : start + 900]
    assert "自动生成 web_token 失败" in run_body, "LAN 口令生成失败仍静默"
    assert "except Exception:" in run_body
    # 通知监听器也要留痕（全文件查，函数块之外）
    assert "注册 AI 降级通知监听器失败" in main

    pipe = (BE / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    for label in (
        "待核准提醒发送失败",
        "失败通知发送失败",
        "完成通知发送失败",
        "ASR 完成通知发送失败",
    ):
        assert f'logger.warning("{label}", exc_info=True)' in pipe, f"{label} 仍静默"


def test_v73_legacy_redirects_are_tracked() -> None:
    """v73 收尾：旧路由加命中埋点，删不删有数据依据（报告 1.8）。"""
    router = (FE / "router" / "index.js").read_text(encoding="utf-8")
    assert "sb_legacy_redirects" in router, "没有命中计数键"
    assert "function legacy(from, to)" in router
    # 旧入口段的每条 redirect 都必须过 legacy()（新加的也不会漏）
    start = router.index("// ---- 旧入口")
    tail = router[start:]
    # 注释里的历史示例（`/queue` 那条）不算真路由
    tail = "\n".join(line for line in tail.splitlines() if not line.strip().startswith("//"))
    import re

    redirects = re.findall(r"redirect: ([^\n]+)", tail)
    assert len(redirects) >= 10, f"旧路由只剩 {len(redirects)} 条"
    assert all("legacy(" in r for r in redirects), f"有 redirect 未埋点: {redirects}"
    # 计数键必须是旧路径：/insight 与 /search 都指向 /，按目标记会混成一笔
    assert all(f"legacy('{r}'" in router for r in ("/insight", "/search", "/recap")), (
        "埋点仍按目标路径归并，分不清哪条旧路由还在被用"
    )


def test_v73_card_title_secondary_actions_are_icon_only() -> None:
    """v73 收尾：图谱标题栏次要操作收成图标按钮，窄屏不折行（报告 2.4）。"""
    home = (FE / "views" / "HomeView.vue").read_text(encoding="utf-8")
    i = home.index('<div class="card-title">', home.index("home-graph"))
    block = home[i : home.index('<div class="graph-wrap">', i)]
    assert block.count("btn ghost sm icon-only") == 2, "标题栏次要操作未图标化"
    assert "管理归类与标签" not in block, "按钮仍带长文字"
    css = (FE / "assets" / "main.css").read_text(encoding="utf-8")
    assert ".card-title > .btn.icon-only" in css, "缺统一的图标按钮样式"
