"""Windows 系统通知（toast）。

对齐 v0.5.0 §3.1 / §5.3：
「后台处理（抓取/转写/AI），完成或失败发 Windows toast」
「每周日 21:00 自动生成周报」

winotify 不可用时静默降级（不阻塞主流程），并把消息记入日志。

## v70ax：只在**窗口不在前台**时才发（用户 2026-11-27）

用户原话：「系统提示和软件内提示不同步/有时差/有功能上的重合」。

查下来是两类不同步叠在一起：

1. **漏发**：`_notify_done` 定义了但从未被调用 —— 采集完成从来不发系统通知，
   而软件内 toast 照常弹。所以"软件里提示了、右下角没有"。
2. **重复**：失败/ASR 完成两处会同时发系统通知 **和** 软件内 toast，
   人就在屏幕前时两边一起跳。

对齐规则：**人在看软件时不发系统通知，只发软件内 toast；窗口在后台才发系统通知。**
这样两边永远只有一边会提示，且不会漏。

怎么知道"人在看"：前端每 15 秒上报一次 `visibilityState`（`/api/system/attention`），
超过 45 秒没上报就认为"不在看"（窗口关了、页面挂了、用户切走了）。
用**上报心跳**而不是后端猜窗口焦点：webview 的焦点状态在后端拿不到，
而 `document.visibilityState` 在前端是准确的。
"""

from __future__ import annotations

import threading
import time

from app.core.config import get_config

_lock = threading.Lock()
_available: bool | None = None

#: 最近一次"前端可见"心跳的时间戳（monotonic 秒）。0 = 从没上报过。
_last_attention: float = 0.0
#: 心跳多久算过期。前端每 15 秒报一次，45 秒 = 连丢两次才认为不在看
#: （留一次容错：页面在忙别的、GC 卡顿都可能拖后一拍）。
_ATTENTION_TTL = 45.0


def mark_attention(visible: bool) -> None:
    """前端上报"窗口是否可见"。`visible=False` 立即视为不在看。"""
    global _last_attention
    with _lock:
        _last_attention = time.monotonic() if visible else 0.0


def user_is_watching() -> bool:
    """用户此刻是不是正看着软件（决定要不要发系统通知）。"""
    with _lock:
        last = _last_attention
    if last <= 0.0:
        return False
    return (time.monotonic() - last) <= _ATTENTION_TTL


def _is_available() -> bool:
    global _available
    with _lock:
        if _available is not None:
            return _available
        try:
            import winotify  # type: ignore  # noqa: F401

            _available = True
        except Exception:
            _available = False
        return _available


def notify(
    title: str,
    message: str,
    *,
    sound: bool = True,
    timeout: int = 8,
    force: bool = False,
) -> bool:
    """发一条系统通知。返回是否成功发出。

    `force=True` 绕过"用户正在看就不发"的判断 —— 只给**用户必须知道、
    且软件内不一定看得到**的事用（比如 AI 主链降级：它可能发生在
    用户正在别的页面操作时，而那条 toast 在页面角落很容易被忽略）。
    """
    cfg = get_config()
    if not cfg.notify.windows_toast:
        return False
    # 人在看软件 → 软件内 toast 已经提示了，不再多弹一个系统通知。
    # 这是本文件头说的"对齐规则"，避免两边同时跳。
    if not force and user_is_watching():
        return False
    if not _is_available():
        print(f"[notify] {title}：{message}")
        return False

    try:
        from winotify import Notification, audio  # type: ignore

        # winotify 的签名是 (app_id, title, msg, icon, duration, launch) ——
        # **没有 timeout 参数**。之前多传一个 timeout，每次调用都 TypeError，
        # 被下面的 except 吞掉，于是「后台处理完发 toast」这个承诺从来没兑现过，
        # 只在控制台留一行「通知发送失败」。显示时长只能靠 duration 两档。
        toast = Notification(
            app_id="SecondBrain",
            title=title,
            msg=message,
            duration="long" if timeout > 5 else "short",
        )
        try:
            # audio 模块里也没有 `Looping`（只有 LoopingAlarm / LoopingCall 系列），
            # 静音/默认提示音才是稳的。
            toast.set_audio(audio.Default if sound else audio.Silent, loop=False)
        except Exception:  # noqa: BLE001
            pass
        toast.show()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[notify] 通知发送失败：{exc}")
        return False


# ---- 业务封装 ----------------------------------------------------------


def notify_batch_done(success: int, failed: int, duplicate: int) -> None:
    """批量会话结束汇总（§8.2）。"""
    notify(
        "SecondBrain · 本轮采集完成",
        f"成功 {success} 条、失败 {failed} 条（可手动补）、重复 {duplicate} 条",
    )


def notify_item_done(title: str, platform_label: str) -> None:
    notify("SecondBrain · 采集完成", f"{platform_label}｜{title}")


def notify_item_failed(title: str, reason: str) -> None:
    notify("SecondBrain · 采集失败", f"{title}\n{reason}")


def notify_asr_done(title: str) -> None:
    notify("SecondBrain · 转写完成", title)


def notify_review_ready(count: int) -> None:
    notify("SecondBrain · 有待核准条目", f"{count} 条等待你确认")


def notify_weekly_report(path: str) -> None:
    notify("SecondBrain · 周报已生成", path)


def notify_fallback(provider: str, reason: str) -> None:
    """AI 主链降级提示（§6.1）。

    **`force=True`**：这条必须让用户看到。它常发生在用户正在别的页面
    操作时，而那条 toast 弹在页面角落很容易被忽略 —— 而"AI 已经切到
    备链"直接影响后续所有总结的质量，不能只靠一个角落提示。
    """
    notify(
        "SecondBrain · AI 已切换备链",
        f"{provider} 失败，已自动降级到 ollama。\n{reason}",
        sound=True,
        timeout=12,
        force=True,
    )
