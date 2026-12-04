"""系统级接口（不属于任何业务模块）。

目前只有 `/api/capabilities`：前端拿它决定按钮要不要置灰、
以及"置灰的原因怎么写"。

为什么不塞进 `/api/settings` 或 `/api/workbench`：
  · settings 是设置页专用的大对象（含路径、密钥相关字段），
    前端为了判断一个按钮去拉它既浪费也容易被误读；
  · workbench 是工作区实时状态（每 2 秒轮询），capabilities 是
    **进程级**的事实，几分钟才变一次，两者的刷新节奏完全不同。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/capabilities")
async def get_capabilities(refresh: int = 0) -> dict[str, Any]:
    """这台机器现在能做什么，不能做的话为什么。

    返回结构见 `app/services/capabilities.py` 的模块注释。
    每一段都是独立探测，某一段失败不影响其它段（前端只置灰那一个按钮）。

    `?refresh=1` 绕过 30 秒缓存 —— 设置页「重新探测」用（装完组件不重启程序）。
    """
    from app.services.capabilities import collect

    return collect(force=bool(refresh))


@router.post("/system/attention")
async def report_attention(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """前端上报「窗口是否可见」，用来决定要不要发 Windows 系统通知。

    ## 为什么由前端上报，而不是后端自己判断

    webview 的窗口焦点状态在后端拿不到（进程不在前台时，
    `GetForegroundWindow` 只能拿到别的程序的句柄，判断不了"用户在看我们"）。
    而 `document.visibilityState` 在前端是**准确**的：切走标签页、
    最小化窗口都会立刻变 `hidden`。

    ## 对齐规则（用户 2026-11-27）

    用户原话：「系统提示和软件内提示不同步/有时差/有功能上的重合」。
    现在的规则是 —— **人在看软件时不发系统通知**（软件内 toast 已经提示了），
    窗口在后台才发。这样两边永远只有一边会提示。

    ## 心跳过期

    前端每 15 秒报一次；后端 45 秒没收到就认为"不在看"。
    不这么做的话，用户直接关掉窗口后 `_last_attention` 会永远停在
    "可见"，之后所有系统通知都被静默吞掉 —— 那比不实现还糟。
    """
    from app.services.notifier import mark_attention, user_is_watching

    visible = True
    if isinstance(payload, dict) and "visible" in payload:
        visible = bool(payload.get("visible"))
    mark_attention(visible)
    return {"ok": True, "watching": user_is_watching()}
