"""审阅区轮询的生命周期必须跟住组件（v71r，2026-11-30）。

## 用户报的现象

截图：任务栏「5 待审阅」，审阅区写「还没有待审阅的素材」，而且
**连空态自检提示都没有**。用户说「不太对劲」。

## 实测到的根因（日志为证）

19:13–19:15 两分钟里：

  · `/api/workbench/status`  **24 次**（任务栏轮询，正常）
  · `/api/workbench/review-queue` **仅 1 次**

任务栏一直在更新，审阅区轮询却停了。用户感受是「非得重启才能刷新」。

## 为什么停

`useWorkbenchReview` 是**模块级单例**（`_ctx` 缓存），
而 `onMounted` / `onUnmounted` 注册到的是**第一个**宿主组件实例。

于是：

  ① 首次进采集区 → _ctx 创建 → onMounted 注册 → 轮询启动 ✅
  ② 切到别的页 → ReviewSection 卸载 → onUnmounted → 停掉轮询
  ③ 再切回 → ReviewSection 重新挂载，但 onMounted **不会再执行**
  ④ → 轮询永久停止

## 修法

把 `activate()` / `deactivate()` 暴露出来，由宿主组件在**自己的**
生命周期里调用。

## 本文件钉住什么

1. composable 里不能再有 onMounted / onUnmounted（否则单例陷阱复发）
2. 必须导出 activate / deactivate
3. ReviewSection 必须真的在自己的 onMounted 里调 activate
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO = BACKEND_DIR.parent
FRONTEND = REPO / "frontend" / "src"

sys.path.insert(0, str(BACKEND_DIR))


def _strip_comments(src: str) -> str:
    """剥掉注释 —— 本项目的注释里大量引用 `onMounted` 这类词，
    不剥会假绿/假红（已经踩过两次）。"""
    out = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = re.sub(r"//[^\n]*", "", out)
    return out


def test_composable_has_no_lifecycle_hooks() -> None:
    """**核心**：composable 里不能再出现 onMounted / onUnmounted。

    它们是单例陷阱的根源 —— 只对第一个宿主生效。
    破坏性验证：把 `onMounted(() => stopPoll = ...)` 加回去 → 本用例红。
    """
    src = (FRONTEND / "composables" / "review" / "useWorkbenchReview.js").read_text(
        encoding="utf-8"
    )
    code = _strip_comments(src)

    assert "onMounted(" not in code, (
        "composable 里又出现了 onMounted —— 单例会让它只对第一个宿主生效，"
        "切走再切回来轮询就永久停了"
    )
    assert "onUnmounted(" not in code, "composable 里又出现了 onUnmounted"


def test_exports_activate_and_deactivate() -> None:
    """必须提供 activate / deactivate（实现已抽到 reviewLifecycle.js）。"""
    lifecycle = (FRONTEND / "composables" / "review" / "reviewLifecycle.js").read_text(
        encoding="utf-8"
    )
    code = _strip_comments(lifecycle)
    assert "async function activate(" in code, "没有定义 activate()"
    assert "function deactivate(" in code, "没有定义 deactivate()"
    assert "return { activate, deactivate }" in code, "没有导出两个方法"

    # 主文件必须把它们接进返回值，宿主才拿得到
    main_src = (FRONTEND / "composables" / "review" / "useWorkbenchReview.js").read_text(
        encoding="utf-8"
    )
    main_code = _strip_comments(main_src)
    assert "createReviewLifecycle(" in main_code, "主文件没有使用 lifecycle 模块"
    assert "    activate," in main_code, "activate 没有导出到宿主"
    assert "    deactivate," in main_code, "deactivate 没有导出到宿主"


def test_activate_restarts_poll() -> None:
    """activate 里必须（重新）启动轮询，不能只加载数据。"""
    src = (FRONTEND / "composables" / "review" / "reviewLifecycle.js").read_text(
        encoding="utf-8"
    )
    m = re.search(r"async function activate\(\)\s*\{(.*?)\n  \}", src, re.S)
    assert m, "找不到 activate 函数体"
    body = m.group(1)
    assert "startPoll(" in body, "activate 里没启动轮询 —— 又变成只加载一次"
    assert "ctx.loadList" in body, "activate 里没有首屏加载"
    # 幂等：先 stop 再 start，避免重复调用时启两份
    assert "stopPoll?.()" in body, "activate 不是幂等的 —— 重复挂载会启两份轮询"


def test_host_component_drives_lifecycle() -> None:
    """**关键接线**：ReviewSection 必须在自己的生命周期里调 activate。

    只导出不调用等于没修（本项目栽过多次"函数写好了没人调"）。
    """
    src = (FRONTEND / "views" / "workbench" / "ReviewSection.vue").read_text(
        encoding="utf-8"
    )
    code = _strip_comments(src)

    assert "onMounted(" in code, "ReviewSection 没有 onMounted"
    assert "activate()" in code, "onMounted 里没调 activate() —— 轮询不会启动"
    assert "onUnmounted(" in code, "ReviewSection 没有 onUnmounted"
    assert "deactivate()" in code, "onUnmounted 里没调 deactivate() —— 会泄漏轮询"


def test_empty_state_does_not_lie() -> None:
    """空列表 + 还在读取时，不能说「还没有待审阅的素材」。

    用户截图那次任务栏写着「5 待审阅」，审阅区却说「还没有」。
    数据其实在，只是这一帧还没拉到 —— 断言性文案会误导用户以为数据丢了。
    """
    src = (FRONTEND / "components" / "review" / "FileNameList.vue").read_text(
        encoding="utf-8"
    )
    code = _strip_comments(src)
    assert "loading" in code, "FileNameList 没有 loading prop"
    # 空态文案要受 loading / emptyDiag / error 约束，不能无条件显示
    assert "!items.length && !emptyDiag && !error" in code, (
        "空态文案还是无条件显示 —— 数据没拉到时它会说错话"
    )
