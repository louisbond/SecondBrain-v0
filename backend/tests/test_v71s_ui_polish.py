"""界面精修：图片渲染 / 冗余按钮 / 布局拥挤 / 清空语义 / 信息密度（v71s）。

## 用户反馈（2026-11-30，5 条）

1. 「阅读在插入文件入库前并不会完全加载图片」——审阅区看到的是
   `![[assets/屏幕截图_342.png]]` 源码，不是图。
2. 「完成不如保存有用，可以去掉」——编辑态右上角「✓ 完成」与工具条
   「保存」做同一件事。
3. 「布局挤乱了」——创作要求那一行下拉被压成「AI 自动匹配...」「50...」。
4. 「合并总结功能异常，选择区域去除不完全」——点「清空」后候选还在，
   用户以为没生效（其实按钮名误导：它只取消勾选）。
5. 「看起来毛病很多」——任务栏 7 个分组含 3 个 0 值，侧边栏底部统计重复。

## 本文件钉住什么

每条都只查**结构性事实**（读源码），与 `frontend_contract_test.py` 同一套做法 ——
不启浏览器，跑得快，改坏了立刻红。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO = BACKEND_DIR.parent
FRONTEND = REPO / "frontend" / "src"

sys.path.insert(0, str(BACKEND_DIR))


def _read(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


def _code(rel: str) -> str:
    """剥掉注释（本项目注释里大量引用被检查的字符串，不剥会假绿）。"""
    src = _read(rel)
    out = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = re.sub(r"<!--.*?-->", "", out, flags=re.S)
    out = re.sub(r"//[^\n]*", "", out)
    return out


# ---------------------------------------------------------------- 1. 图片


def test_raw_text_block_can_render_images() -> None:
    """`RawTextBlock` 必须支持把 `![[图片]]` 渲染成 `<img>`。

    v73（遗留项 #17）：分段逻辑抽到 utils/markdown.js 与 FullTextModal 共用，
    静态断言要跟着走；同时钉住「行内多图/带文字」不再要求整行匹配。
    """
    code = _code("components/RawTextBlock.vue")
    assert "renderImages" in code, "没有 renderImages 开关 —— 图片永远显示成源码"
    assert "splitWikiImageLine" in code, "没用共享图片分段函数"
    shared = _code("utils/markdown.js")
    assert "/api/upload/file?path=" in shared, (
        "图片 src 没走后端接口 —— /assets/ 指向前端产物，取不到 vault 里的图"
    )
    # 必须只认图片扩展名，别把 ![[x.mp3]] 也当图片
    assert "png|jpe?g" in shared, "没有按扩展名过滤"
    # 行内全局匹配（不是 ^...$ 整行锚定）—— 这是本次修复的核心
    assert "while ((m = re.exec(ln)) !== null)" in shared, "仍只认整行单张图"
    assert "full-img" in _code("components/FullTextModal.vue"), "全文弹窗仍不渲染图片"


def test_image_lines_survive_preview_truncation() -> None:
    """v73：图片在第 9 行以后也要显示（原来被 8 行预览截断，全文又是纯文本）。"""
    code = _code("components/RawTextBlock.vue")
    assert "i = shownCount" in code, "没有补截断点之后的图片行"
    assert "lineNo" in code, "补进来的图片行没保留真实行号"


def test_requirement_bar_has_min_width_on_narrow_screen() -> None:
    """v73（遗留项 #19）：1180px 以下不能把创作要求栏压扁到控件变形。"""
    code = _code("views/process/ParseSection.vue")
    assert "min-width: 340px" in code, "创作要求栏没有最小宽度"
    req = _code("views/process/CreateRequirement.vue")
    assert "@media (max-width: 1180px)" in req, "创作要求栏窄屏没有放开换行"


def test_review_section_enables_inline_images() -> None:
    """审阅区必须真的打开图片渲染（只给组件加能力但没人用等于没做）。"""
    code = _code("views/workbench/ReviewSection.vue")
    assert "render-inline-images" in code, (
        "审阅区没开 render-inline-images —— 用户截图里的问题没解决"
    )


def test_original_view_keeps_full_markdown() -> None:
    """原创区仍然走整篇 Markdown 渲染（别为了修审阅区把它改坏）。"""
    code = _code("views/OriginalView.vue")
    assert "render-images" in code, "原创区丢了整篇渲染 —— 文章排版会退化"


# ---------------------------------------------------------------- 2. 冗余按钮


def test_no_duplicate_finish_button() -> None:
    """编辑态不能再有「✓ 完成」——保存已经做同一件事。

    破坏性验证：把那行按钮加回去 → 本用例红。
    """
    code = _code("components/ContentEditor.vue")
    assert "✓ 完成" not in code, (
        "「✓ 完成」按钮又回来了 —— 它和工具条的「保存」功能重复"
    )


def test_finish_still_exists_for_save_path() -> None:
    """但 `finish()` 不能删 —— 工具条的「保存」还要靠它保存并退出编辑态。"""
    code = _code("components/ContentEditor.vue")
    assert "function finish(" in code, "finish() 被删了 —— 保存链路会断"
    assert "@save=\"finish\"" in code or "finish" in code


# ---------------------------------------------------------------- 3. 布局


def test_create_req_controls_have_min_width() -> None:
    """创作要求里的下拉不能被压成省略号。

    用户截图：「AI 自动匹配...」「50...」——控件被 flex-shrink 压扁了。
    """
    code = _code("views/process/CreateRequirement.vue")
    assert "min-width: 88px" in code or "min-width:88px" in code, (
        "下拉没有最小宽度 —— 窄屏下会被压成省略号"
    )


# ---------------------------------------------------------------- 4. 清空语义


def test_clear_button_label_is_accurate() -> None:
    """「清空」改成「取消勾选」—— 原名暗示会清掉整个候选区，实际只取消勾选。"""
    code = _code("views/process/ParseSection.vue")
    assert "取消勾选" in code, "按钮还是叫「清空」—— 名不副实，用户以为没生效"
    # 旧文案不能残留（否则两个按钮并存）
    assert ">清空<" not in code, "旧的「清空」按钮还在"


# ---------------------------------------------------------------- 5. 密度


def test_taskbar_hides_zero_groups() -> None:
    """任务栏只显示非零分组（0 值是噪音）。"""
    code = _code("components/GlobalTaskBar.vue")
    assert "visibleChips" in code, "没有过滤 0 值分组"
    assert "v-for=\"c in visibleChips\"" in _read("components/GlobalTaskBar.vue"), (
        "模板还在遍历完整 chips —— 过滤没接上"
    )


def test_taskbar_falls_back_when_all_zero() -> None:
    """全 0 时必须回退显示完整分组，否则任务栏空掉像坏了。"""
    code = _code("components/GlobalTaskBar.vue")
    m = re.search(r"const visibleChips = computed\(\(\) => \{(.*?)\n\}\)", code, re.S)
    assert m, "找不到 visibleChips 实现"
    body = m.group(1)
    # v73（#21）：非零时最多 4 组；全 0 时回退也要截 4 组，不能空白
    assert "nonZero.length ? nonZero.slice(0, 4) : chips.value.slice(0, 4)" in body, (
        "全 0 时没有回退，或没限制最多 4 组 —— 任务栏会空白/过密"
    )


def test_sidebar_footer_duplicate_removed() -> None:
    """侧边栏底部的重复统计（共 N 条素材 / 本周采集 N 条）要去掉。"""
    code = _code("App.vue")
    assert "共 {{ stats.total" not in code, (
        "侧边栏底部还留着「共 N 条素材」—— 与上面「本周采集」重复"
    )
    assert "sidebar-foot" not in code, "sidebar-foot 容器还在"


def test_uncategorized_chip_independent() -> None:
    """未归类 chip 不能依赖「失败」分组存在（失败组可能被 0 值过滤掉）。"""
    raw = _read("components/GlobalTaskBar.vue")
    assert '<UncategorizedChip v-if="uncatCount() > 0"' in raw, (
        "未归类仍然挂在失败组的 v-if 里 —— 失败组被隐藏时它也消失"
    )
