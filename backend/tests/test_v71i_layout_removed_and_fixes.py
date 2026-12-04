"""排版模块移除 + 加工中 tab 去掉 + 工具栏不换行 + 已选数不悬空（v71i）。

用户 2026-11-29 一次报 4 条：

1. 「排版模板模块功能异常，并且排版完后原文无法切换了，把排版模块去掉并解决bug」
2. 「【加工中】是个空架子，没有用」
3. 「排版有毛病，换行了」
4. 「【合并总结】功能异常」

## 第 4 条的真因（截图实证）

界面写「已选 4 / 2 篇」—— **已选比候选还多**。`selectedIds` 只增不删：
素材生成完被推去 pending_review（离开白名单），`candidates` 刷新后它没了，
但 `selectedIds` 里还留着 —— 点合并会带着失效 id 请求，后端静默跳过。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
FRONTEND = BACKEND_DIR.parent / "frontend" / "src"


def _fe(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 1. 排版模块移除

def test_review_section_has_no_layout_module() -> None:
    """审阅区不能有排版模板的 UI。"""
    src = _fe("views/workbench/ReviewSection.vue")
    assert "rv-layout-lbl" not in src, "审阅区又有排版模板标签"
    assert "applyLayout" not in src, "审阅区又有「应用排版」按钮"
    assert "TemplateListSelect" not in src, "审阅区又引入了模板选择器"


def test_body_always_shows_raw_text() -> None:
    """**核心**：正文框必须只显示原文，不能被 layoutBody 短路。

    这是用户报「排版完后原文无法切换」的直接原因：
    原来的同步是 `layoutBody || detailBody`，一旦 layout_text 存在，
    detailBody 永远轮不上。
    """
    src = _fe("composables/review/useWorkbenchReview.js")
    assigns = re.findall(r"editBody\.value\s*=\s*([^\n]+)", src)
    assert assigns, "找不到 editBody 赋值"
    bad = [a for a in assigns if "layoutBody" in a]
    assert not bad, f"正文框又被排版稿短路：{bad}"
    assert any("detailBody" in a for a in assigns), "正文框没读 detailBody"


def test_save_body_writes_raw_text() -> None:
    """保存必须写 raw_text。

    以前「有排版稿就写 layout_text」—— 用户在界面上改的是原文，
    却写进了 layout_text，raw_text 一个字没变，下次打开还是旧的。
    """
    src = _fe("composables/review/useWorkbenchReview.js")
    m = re.search(r"async function saveBody\(\).*?\n  \}", src, re.S)
    assert m, "找不到 saveBody"
    body = m.group(0)
    assert "raw_text: editBody.value" in body, "saveBody 没写 raw_text"
    assert "layout_text: editBody.value" not in body, "saveBody 还在写 layout_text"


# ---------------------------------------------------------------- 2. 加工中 tab 去掉

def test_no_ai_processing_tab() -> None:
    """任务栏不能再有「加工中」这个 tab。

    `ai_processing` 是请求内瞬时状态，永远显示 0；进度由顶栏
    `ai_activity`（带百分比+秒表）表达，重复且误导。
    """
    src = _fe("composables/useGlobalTasks.js")
    assert "label: '加工中'" not in src, "「加工中」tab 又回来了"
    assert "states: ['ai_processing']" not in src, "还有分组在数 ai_processing"
    # 但 ai_activity 必须在（进度靠它表达）
    assert "ai_activity" in src or "AI 处理中" in src, (
        "去掉了加工中 tab，却没保留 ai_activity 进度 —— 用户看不到 AI 在跑"
    )


# ---------------------------------------------------------------- 3. 工具栏不换行

def test_create_req_does_not_wrap() -> None:
    """创作要求那块必须 nowrap。

    `flex-wrap: wrap` 会让整块内容在宽度紧张时折到下一行，
    AI 总结按钮孤零零留在右边（截图实证）。
    而且它有固定 32px 高，换行后内容会被裁掉。
    """
    src = _fe("views/process/CreateRequirement.vue")
    # 不能用 `[^}]*` —— 块内的注释可能含 `}`，正则会提前截断。
    # 取从 `.create-req {` 到第一个「行首 }」之间的内容。
    start = src.find(".create-req {")
    assert start > 0, "找不到 .create-req 样式"
    end = src.find("\n}", start)
    assert end > start
    block = src[start:end]
    assert "flex-wrap: nowrap" in block, f".create-req 还是 wrap，会换行：{block[:200]}"
    # 只查**属性声明**，不查注释（注释里引用了旧写法说明历史）
    decls = [
        ln.strip()
        for ln in block.splitlines()
        if ln.strip().startswith(("flex-wrap:", "flex-wrap :"))
    ]
    assert decls and all("nowrap" in d for d in decls), f"有 wrap 声明：{decls}"


# ---------------------------------------------------------------- 4. 已选数不悬空

def test_selected_ids_pruned_after_reload() -> None:
    """候选刷新后必须把失效的 id 从选中集合摘掉。

    这是「已选 4 / 2 篇」的根因，也是「合并总结功能异常」的根因：
    带着已消失的 id 去请求，后端 `get_item` 拿到 None → 静默跳过。
    """
    src = _fe("composables/review/useParsePanel.js")
    m = re.search(r"async function loadCandidates\(\).*?\n  \}", src, re.S)
    assert m, "找不到 loadCandidates"
    body = m.group(0)

    # **必须剥掉注释再断言**。第一版就是这么假绿的：函数体里有大段
    # 说明注释，注释里写着 "selectedIds" 和 "alive"，于是无论代码怎么写
    # 断言都能过 —— 把清理逻辑删掉测试照样绿（破坏性验证当场抓到）。
    code = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)

    assert "selectedIds" in code, (
        "loadCandidates 没清理 selectedIds —— 已选数会超过候选数（用户报的 bug）"
    )
    # 必须是"按存活集合过滤"，不是简单清空（清空会让用户每次刷新都丢选择）
    assert "filter" in code or "alive" in code, (
        "loadCandidates 没有按存活集合过滤 selectedIds"
    )
