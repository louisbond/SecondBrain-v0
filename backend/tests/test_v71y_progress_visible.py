"""AI 进度只在任务条显示，且百分比/ETA 用后端权威值（v71ar，2026-12-03）。

## 用户原话

「把智能检索和标签建议和报表的进度也一起补上」

## v71ar 变更

用户截图里右上角浮窗 73% 与任务条 63% 同时出现 —— 两者读同一份
`ai_activity` 快照却各算各的：浮窗用本地秒表，任务条用服务端 elapsed_s。

现在**只保留任务条**：`AiProgressBar` 组件删除、App.vue 卸载，
`useGlobalTasks.pct` 直接用后端 `ai.percent`，ETA 用 `ai.eta_s`。

## 本文件钉住什么

① 浮窗不再挂载 / 组件已删除，任务条仍在全局壳
② 轮询在 `ai.active` 时用快间隔
③ 三个功能的上报点仍在（上报是任务条的数据源）
④ pct 用后端 percent、etaText 用后端 eta_s（改回前端重算即红）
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
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(ln.split("//")[0] for ln in src.splitlines())


# ------------------------------------------------------- 单一进度出口：任务条


def test_ai_progress_overlay_removed() -> None:
    assert not (FRONTEND / "components" / "AiProgressBar.vue").exists(), (
        "浮窗组件已删除，留着会被未来误挂、再次出现双进度条"
    )
    app = _strip_comments(_read("App.vue"))
    assert "<AiProgressBar" not in app, "App.vue 还在挂载浮窗"
    assert "import AiProgressBar" not in app, "App.vue 还在导入浮窗"


def test_task_bar_is_mounted() -> None:
    app = _strip_comments(_read("App.vue"))
    assert "<GlobalTaskBar" in app, "任务条必须全局挂载"
    assert "import GlobalTaskBar" in app, "没导入 GlobalTaskBar"


def test_task_bar_mounted_globally() -> None:
    app = _strip_comments(_read("App.vue"))
    i = app.find("<GlobalTaskBar")
    assert i != -1
    main_i = app.find('class="main-area"')
    assert main_i != -1 and main_i < i, "任务条不在全局壳里"


def test_ai_progress_uses_backend_percent_and_eta() -> None:
    src = _strip_comments(_read("composables/useGlobalTasks.js"))
    i = src.find("const pct = computed(")
    body = src[i : i + 300]
    assert "a.percent" in body, "百分比必须读后端 ai.percent"
    assert "a.elapsed_s" not in body, "不许再用 elapsed_s/est_s 前端重算"
    assert "a.eta_s" in src, "ETA 必须读后端 ai.eta_s"
    assert "etaText" in _strip_comments(_read("components/GlobalTaskBar.vue"))


# ------------------------------------------------------------------ 轮询间隔


def test_poll_faster_when_ai_active() -> None:
    """AI 任务活跃时轮询要加快。

    AI 任务不走 jobs，所以 `running` 是 0。原来按"闲"给 6 秒间隔，
    而进度条每秒跳秒 —— 6 秒才校准一次，用户看到 00:06 卡住不动。
    """
    src = _read("composables/useGlobalTasks.js")
    code = _strip_comments(src)
    i = code.find("function scheduleNext(")
    assert i != -1, "找不到 scheduleNext"
    body = code[i : i + 900]
    assert "ai.value" in body, (
        "轮询间隔没看 ai.active —— AI 任务期间会用 6 秒空闲间隔，进度条看着像卡死"
    )


# ------------------------------------------------------------- 三个功能的上报点


def test_smart_search_reports_progress() -> None:
    """智能检索：后端必须上报（它走 ai_activity，不是 job 队列）。"""
    src = (BACKEND_DIR / "app" / "services" / "smart_search_service.py").read_text(
        encoding="utf-8"
    )
    assert "_with_activity" in src, "智能检索没上报进度"


def test_report_reports_progress() -> None:
    """报表：必须有 start + 分阶段 update + finish。

    报表是三者里唯一**本来就完整**的（v70 就做了），
    保留这条是为了防止以后被误删。
    """
    src = (BACKEND_DIR / "app" / "services" / "recap_service.py").read_text(
        encoding="utf-8"
    )
    assert "ai_activity.start(" in src, "报表没有 start"
    assert "ai_activity.update(" in src, "报表没有分阶段更新"
    assert "ai_activity.finish()" in src, "报表没有 finish（进度条会一直转）"


def test_tag_suggest_has_two_paths() -> None:
    """标签建议走 job 队列，必须有 job 级进度。

    它不走 ai_activity（那套是给同步调用的），而是 `_progress(item_id, p)`，
    经 jobs → status → stageItems → 顶栏任务条显示。
    两条链路各管各的，不能混。
    """
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    i = src.index("def handle_suggest(")
    body = src[i : i + 2500]
    assert "_progress(" in body, (
        "suggest job 没有上报进度 —— 标签建议期间任务条不动"
    )


def test_ai_service_reports_progress() -> None:
    """统一包装器要存在（所有本地 AI 调用自动带进度）。"""
    src = (BACKEND_DIR / "app" / "providers" / "ai_service.py").read_text(
        encoding="utf-8"
    )
    assert "def _with_activity(" in src
    assert "ai_activity.start" in src
    assert "ai_activity.finish" in src
