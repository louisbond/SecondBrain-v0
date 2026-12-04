"""界面信息去重：0 值 / 重复计数 / 口径不一致（v71t）。

## 用户反馈（2026-11-30 第二次截图）

「这对嘛，你改的不够吧」

上一轮（v71s）只把**任务栏**的 0 值分组藏了，左边栏那块完全没动。
截图里能同时数出这些重复/矛盾：

| 位置 | 内容 |
|---|---|
| 任务栏 chip | `3 待审阅` |
| 任务栏右侧 | `采集队列共 7 条（3 条待审阅）` ← 同一个 3 说两遍 |
| 右上角 | `待核准 3` |
| 左边栏 | `库中待核准 3` ← 与右上角同一个数 |
| 左边栏 | `失败任务 0` ← 纯噪音 |
| 审阅区标题 | `6 篇` ← 和任务栏「3 待审阅」看起来矛盾 |
| 审阅区头部 | `待审阅 · 未入 A 层　5141 字` |
| 正文框标题 | `📄 原文　5141 字` ← 同一个数上下两行 |

## 本文件钉住什么

和 `test_v71s_ui_polish.py` 同一套做法：只读源码做结构断言，
不启浏览器。每条都能失败 —— 改回去立刻红。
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


def _strip_comments(src: str) -> str:
    """去掉 // 、/* */ 和 HTML 注释，避免注释里的字面量干扰断言。

    这个坑踩过两次（v71l 的 `os._exit`、v71s 的「✓ 完成」）：
    注释里引用被删掉的旧代码时，`in` 断言会误命中，测试变成假红。
    """
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    lines = []
    for ln in src.splitlines():
        i = ln.find("//")
        lines.append(ln[:i] if i >= 0 else ln)
    return "\n".join(lines)


# ---------------------------------------------------------------- 侧边栏 0 值


def test_sidebar_stats_module_exists() -> None:
    """侧边栏派生逻辑必须在独立模块里（src 根目录有 500 行预算闸）。"""
    p = FRONTEND / "composables" / "sidebarStats.js"
    assert p.exists(), "composables/sidebarStats.js 不见了"


def test_sidebar_filters_zero_counts() -> None:
    """计数为 0 的统计项必须被过滤掉。

    用户截图里「失败任务 0」就挂在那儿。改成不过滤 → 本用例红。
    """
    src = _read("composables/sidebarStats.js")
    code = _strip_comments(src)
    assert "count > 0" in code, (
        "buildSidebarStats 没有过滤 0 值 —— 用户会看到「失败任务 0」这类纯噪音"
    )
    assert ".filter(" in code, "没有 filter 调用，0 值会被渲染出来"


def test_sidebar_failed_has_no_exception() -> None:
    """失败组**不能**有"0 也要显示"的例外。

    曾经想让它常驻（好确认"没有失败"），但那与任务栏隐藏 0 值分组的
    判断矛盾 —— 同一个界面两处对 0 值态度不同，用户会觉得没改完。
    """
    src = _read("composables/sidebarStats.js")
    code = _strip_comments(src)
    # 不允许出现 "失败例外" 这类绕过过滤的写法
    for bad in ("|| r.key === 'failed'", 'r.key === "failed" ||', "key === 'failed' && true"):
        assert bad not in code, f"失败组被开了例外：{bad}"


def test_app_uses_sidebar_stats() -> None:
    """App.vue 必须真的用上那个派生函数，而不是又把 4 项写死在模板里。"""
    code = _strip_comments(_read("App.vue"))
    assert "buildSidebarStats" in code, "App.vue 没调用 buildSidebarStats"
    assert 'v-for="s in sidebarStats"' in code, (
        "模板没用 v-for 渲染 sidebarStats —— 又写死 4 个按钮了"
    )
    # 写死的四项文案不该再出现在模板里（只应存在于 sidebarStats.js）
    for label in ("本周采集", "库中待核准", "本周创作", "失败任务"):
        assert label not in code, (
            f"App.vue 里还硬编码着「{label}」—— 应该只有 sidebarStats.js 维护"
        )


# ------------------------------------------------------------ 重复的待核准数


def test_topbar_pending_badge_removed() -> None:
    """右上角「待核准 N」与侧边栏「库中待核准 N」重复，必须去掉。"""
    src = _read("App.vue")
    # 模板区（去掉注释后）不该再有那个徽标
    code = _strip_comments(src)
    assert "待核准 {{ stats.pending_review }}" not in code, (
        "右上角「待核准」徽标还在 —— 侧边栏已经有一个同样的数"
    )


def test_topbar_keeps_manuscript_badge() -> None:
    """「待补手稿」要保留 —— 侧边栏没有它，不重复。"""
    src = _read("App.vue")
    assert "待补手稿" in src, "误删了「待补手稿」徽标（它不重复，应当保留）"


# -------------------------------------------------------- 任务栏内部重复计数


def test_taskbar_idle_text_no_duplicate_review_count() -> None:
    """空闲态文案不该再带「（N 条待审阅）」。

    左边已经有一个「N 待审阅」chip，一行里同一个数说两遍。
    """
    src = _read("components/GlobalTaskBar.vue")
    code = _strip_comments(src)
    assert "条待审阅）" not in code, (
        "任务栏空闲文案还带「（N 条待审阅）」—— 与左侧 chip 重复"
    )
    assert "采集队列共" in code, "空闲文案的「采集队列共 N 条」被误删了"


def test_taskbar_review_count_var_removed() -> None:
    """`reviewCount` 已无人使用，留着会误导后来者。"""
    src = _read("components/GlobalTaskBar.vue")
    code = _strip_comments(src)
    assert "const reviewCount" not in code, (
        "reviewCount 已无用但仍定义着 —— 应删除，避免以后有人又用它拼文案"
    )


# ---------------------------------------------------- 审阅区篇数与任务栏对账


def test_review_count_has_breakdown() -> None:
    """审阅区标题必须说明「N 篇」的构成。

    任务栏「待审阅」只算 extracted，审阅区列表是 REVIEWABLE 全集
    （含 pending_review / ai_failed / extract_failed），两个数天然不同。
    不解释就会被当成算错。

    注意判据必须是**模板里真的渲染了** `fileBreakdown`，而不是
    "文件里出现了这个词" —— 后者在"定义留着、模板删了"（死代码）时
    仍然是绿的，等于没测到。这条已经用证伪验证过。
    """
    src = _read("views/workbench/ReviewSection.vue")
    code = _strip_comments(src)
    assert "const fileBreakdown" in code, "fileBreakdown 定义不见了"
    assert "{{ fileBreakdown }}" in code, (
        "fileBreakdown 定义了但模板没渲染 —— 用户还是只看到一个裸数字"
    )
    assert "待审" in src and "待手核" in src, "构成说明里没有区分「待审」和「待手核」"


def test_review_breakdown_counts_from_files() -> None:
    """构成必须从**同一份 files** 算，不能另请求一个接口。

    这个仓库"两处各自维护同一个概念"已经栽过多次（任务栏 vs 审阅区
    白名单不一致导致转写中必然对不上）。
    """
    src = _read("views/workbench/ReviewSection.vue")
    code = _strip_comments(src)
    i = code.find("const fileBreakdown")
    assert i != -1, "找不到 fileBreakdown 定义"
    body = code[i : i + 900]
    assert "files.value" in body, (
        "fileBreakdown 没从 files.value 算 —— 另起数据源必然和列表对不上"
    )


# ------------------------------------------------------------- 重复的字数


def test_review_header_no_char_count() -> None:
    """头部元信息不该再显示「N 字」——正文框标题行已经有一个。"""
    src = _read("views/workbench/ReviewSection.vue")
    code = _strip_comments(src)
    assert "{{ shownCharCount }} 字" not in code, (
        "头部还在显示「N 字」，与正文框标题行重复"
    )


def test_shown_char_count_still_used_for_short_warning() -> None:
    """但 `shownCharCount` 本身不能删 —— 「内容较短」提示要用它判阈值。"""
    src = _read("views/workbench/ReviewSection.vue")
    code = _strip_comments(src)
    assert "const shownCharCount" in code, (
        "shownCharCount 被整个删掉了 —— 「内容较短」提示会失去判据"
    )
    assert "shownCharCount < 500" in code, "「内容较短」的阈值判断不见了"


def test_content_editor_shows_char_count() -> None:
    """字数只剩正文框标题行这一处，它必须还在。"""
    src = _read("components/ContentEditor.vue")
    code = _strip_comments(src)
    assert "{{ count }} 字" in code, (
        "正文框标题行的字数也没了 —— 现在两处都没了，用户看不到字数"
    )
