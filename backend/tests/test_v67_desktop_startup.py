"""v67：启动行为的两个承诺，用静态检查钉住。

**为什么用静态检查而不是跑起来**：
这两件事都发生在**打包后的 GUI 进程**里（双击 exe），CI 里没有桌面环境。
但它们都是"少写一行就悄悄退化"的类型，而且退化后用户看到的现象很难归因：

1. **单实例提示之后还会打开浏览器** —— 用户原话：
   「已经有本程序在跑 → 弹窗「已经在运行」并退出，不再抢端口，
     实际上会在浏览器继续打开窗口。」
   如果只 `MessageBoxW` 不 `webbrowser.open`，第二次双击就变成
   "弹了个框什么都没发生"，用户以为程序坏了。

2. **空白页闪现的第三来源** —— 窗口必须在 `loaded` 之后才 `show()`。
   漏掉 `hidden=True` 就会先显示一个空的 WebView2 容器（这才是空白页的根因，
   `background_color` 只解决"渲染了但颜色不对"）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def _read(rel: str) -> str:
    path = BACKEND_DIR / rel
    if not path.exists():
        raise AssertionError(f"源码不存在：{path}")
    return path.read_text(encoding="utf-8")


def test_already_running_does_not_open_browser() -> None:
    """已有实例在跑时：把窗口提到前台 + 退出，**不开浏览器、不弹阻塞框**。

    v70i（用户 2026-11-23）：「多次点击 exe 时虽然会弹出提示窗，
    但还会在浏览器打开多个窗口，要改」。

    · 不许 `webbrowser.open` —— 每点一次多一个浏览器标签；
    · 不许阻塞式 MessageBox —— 第二个进程会卡在那儿不退，
      用户看到的是"点了没反应，过一会又冒一个窗口"。
    """
    src = _read("run.py")

    m = re.search(
        r"if\s+not\s+locked\s+or\s+_running_instance\([^)]*\)\s*:(?P<body>.*?)raise\s+SystemExit",
        src,
        re.S,
    )
    assert m, "找不到单实例分支（应为 `if not locked or _running_instance(...)`）"
    body = m.group("body")
    assert "activate_existing(" in body, "没有把已有窗口提到前台"
    assert "webbrowser.open(" not in body, "单实例分支不许再开浏览器"

    # 提示函数本身也不能有阻塞框/浏览器
    fn = src[src.index("def _notify_already_running("):]
    fn = fn[: fn.index("def _frontend_dist()")]
    assert "webbrowser.open(" not in fn, "_notify_already_running 不许开浏览器"
    assert "if activated:" in fn, "激活成功时应直接返回，不弹框"


def test_single_instance_checked_before_port() -> None:
    """单实例检查必须**早于** find_free_port。

    v70i 实测日志：第二个实例把端口顺延到了 7689 才被拦住，
    提示里给的还是错 URL。检查放前面就不会有这个问题。
    """
    src = _read("run.py")
    idx_lock = src.index("guard.acquire()")
    idx_port = src.index('find_free_port(host, cfg.web.port)')
    assert idx_lock < idx_port, (
        "单实例检查在 find_free_port 之后 —— 第二个实例会先顺延端口，"
        "提示里的 URL 是错的"
    )


def test_single_instance_mutex_guard() -> None:
    """启动必须由内核级互斥量把关，而不是只靠 HTTP 探测。

    只用 HTTP 健康检查判"有没有实例"在时序上不可靠：上一个实例还在起后端时
    探测是通的失败，于是又起第二个 —— 日志里 17:51/17:52/17:53 连开三次
    就是这么发生的。
    """
    src = _read("run.py")
    assert "SingleInstance(" in src, "没有用 SingleInstance 互斥量做单实例守卫"
    assert "guard.acquire()" in src, "没有真正去获取锁"
    assert "guard.release()" in src, "拿到锁后没有释放（异常退出时会残留）"


def test_desktop_window_hidden_until_loaded() -> None:
    """内嵌窗口必须先 hidden 建窗，等 loaded 事件再 show。"""
    src = _read("app/desktop.py")

    assert "hidden=True" in src, (
        "create_window 没有 hidden=True：窗口会在 WebView2 初始化前先显示，"
        "露出空白容器（用户看到的「启动时空白页闪现」）"
    )
    assert re.search(r"events\.loaded\s*\+=", src), (
        "没有订阅 window.events.loaded：无法在首帧就绪后再显示窗口"
    )
    assert re.search(r"\.show\(\)", src), "没有任何 show() 调用：窗口会一直隐藏"


def test_desktop_show_has_timeout_fallback() -> None:
    """要有超时兜底，否则加载失败就变成「启动没反应」。"""
    src = _read("app/desktop.py")
    assert "_REVEAL_TIMEOUT" in src, "缺少超时常量：首帧永远不 ready 时窗口永不显示"
    assert re.search(r"_reveal_fallback", src), "缺少兜底线程：超时后没有强制显示"


def test_reveal_is_idempotent() -> None:
    """loaded 与超时兜底会竞争，必须幂等——否则 show() 可能被并行调用两次。"""
    src = _read("app/desktop.py")
    # 取出 _reveal 函数体
    m = re.search(r"def\s+_reveal\(.*?\n(?P<body>(?:\s{4,}.*\n)+)", src)
    assert m, "找不到 _reveal 函数"
    body = m.group("body")
    assert "_revealed.is_set()" in body, (
        "_reveal 没有幂等保护：loaded 事件和超时兜底会同时触发 show()"
    )
