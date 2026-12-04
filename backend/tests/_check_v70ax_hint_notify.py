"""转写中的标题可区分性 + 提示一致性实测（v70ax）。

## 验什么

### 1. 用户截图的问题：三个「转写中 aeca / 0219 / cf94」

三条同时转写的条目，每个只显示 4 位哈希 —— 分不清谁是谁。
本脚本造三条真实条目（内容哈希文件名、不同时长），
断言拿到的标题**互不相同且有信息量**。

### 2. 系统通知与软件内提示的对齐

- 人在看软件 → `notify()` 不发（软件内 toast 已提示）
- 窗口在后台（心跳过期）→ `notify()` 发
- 采集完成 → `_notify_done` 真的被调用（以前只定义不调用）

## 为什么不用 UI 截图验第 1 条

转写中的状态只存在几秒，CDP 抓不稳。这里直接调 `list_review_queue()`
+ `title_hint()` —— 和前端拿到的是同一条链路的输出。
真实界面由 `_check_v70av_search_ui.py` 那类脚本覆盖。

跑法：
    ../.venv/Scripts/python.exe tests/_check_v70ax_hint_notify.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_v70ax_hint_")
os.environ["SECOND_BRAIN_HOME"] = str(HOME)
os.environ["SECOND_BRAIN_CONFIG"] = str(HOME / "config.toml")

FAILS: list[str] = []
PASSED = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
    else:
        FAILS.append(f"{name}  {detail}")
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))


def seed() -> list[dict]:
    """造三条转写中的条目：内容哈希文件名 + 三种不同时长。"""
    from app.core.db import get_db
    from app.services.ingest_service import get_ingest_service

    hashes = [
        "3de65a1abd713232bf40d81caceccf94",
        "e3341add3780e16e2a05e159258d0219",
        "43c0017012489295b380159da1f6a8f1",
    ]
    svc = get_ingest_service()
    for h in hashes:
        svc.submit([{"url": f"file:///{h}.mp4", "title": h, "platform": "local"}])

    # 补时长 + 推进到提取中（真实采集会这么写；这里直接改隔离库，
    # 因为跑真转写要几分钟）
    db = get_db()
    durations = [754000, 59953, 126780]  # 12:34 / 0:59 / 2:06
    for h, ms in zip(hashes, durations, strict=True):
        db.execute(
            "UPDATE items SET audio_ms = ?, status = 'extracting' WHERE title = ?",
            (ms, h),
        )
    return svc.list_review_queue()


def main() -> int:
    print(f"隔离目录：{HOME}")

    print("\n【1. 转写中的标题必须可区分】")
    items = seed()
    ok("造出 3 条转写中条目", len(items) >= 3, f"{len(items)} 条")

    from app.core.title_hint import title_hint

    titles = []
    for it in items[:3]:
        t = title_hint(
            str(it.get("title") or ""),
            str(it.get("raw_text") or ""),
            str(it.get("source_name") or ""),
            str(it.get("status") or ""),
            duration_ms=it.get("audio_ms"),
        )
        titles.append(t)
        print(f"    audio_ms={str(it.get('audio_ms')):8} → {t}")

    ok("三条标题互不相同", len(set(titles)) == len(titles), f"{titles}")
    ok(
        "标题里有信息（不是纯 4 位哈希）",
        all(len(t) > 6 for t in titles),
        f"{titles}",
    )
    ok(
        "用了时长而不是哈希后缀",
        any(":" in t for t in titles),
        f"{titles}（预期出现 12:34 这类）",
    )

    print("\n【2. 系统通知：人在看 vs 后台】")
    from app.services import notifier

    notifier.mark_attention(False)
    ok("初始状态：不在看", notifier.user_is_watching() is False)

    notifier.mark_attention(True)
    ok("上报可见 → 判定在看", notifier.user_is_watching() is True)
    ok(
        "人在看 → notify() 不发",
        notifier.notify("测试", "人在看") is False,
    )

    # 模拟心跳过期
    notifier._last_attention -= notifier._ATTENTION_TTL + 1
    ok("心跳过期 → 判定不在看", notifier.user_is_watching() is False)
    # "不在看时会发" 这件事用假 winotify 验（真发一条会弹到用户桌面）
    import types

    sent: dict = {}

    class FakeToast:
        def __init__(self, **kw):
            sent.update(kw)

        def set_audio(self, *a, **k):
            pass

        def show(self):
            sent["shown"] = True

    saved = sys.modules.get("winotify")
    sys.modules["winotify"] = types.SimpleNamespace(
        Notification=FakeToast,
        audio=types.SimpleNamespace(Default=None, Silent=None),
    )
    saved_avail = notifier._is_available
    notifier._is_available = lambda: True  # type: ignore[assignment]
    try:
        got = notifier.notify("采集完成", "某条素材")
        ok("不在看 → notify() 真的发出", got is True and sent.get("shown") is True, str(got))
        ok("通知标题正确", sent.get("title") == "采集完成", str(sent.get("title")))
    finally:
        notifier._is_available = saved_avail  # type: ignore[assignment]
        if saved is None:
            sys.modules.pop("winotify", None)
        else:
            sys.modules["winotify"] = saved
        notifier.mark_attention(False)

    print("\n【3. 采集完成会发通知】")
    src = (BACKEND / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    idx = src.index("def _mark_raw_ready")
    ok(
        "_mark_raw_ready 里调了 _notify_done",
        "_notify_done(" in src[idx : idx + 6000],
        "三条分支的汇聚点必须调，否则只加一条会漏",
    )

    print("\n【4. 前端心跳接线】")
    app_vue = (BACKEND.parent / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
    ok("App.vue 启动了心跳", "startAttentionHeartbeat()" in app_vue)
    ok("卸载时会停（不泄漏定时器）", "stopAttention()" in app_vue)

    print("\n" + "=" * 60)
    print(f"结果：{PASSED} 通过，{len(FAILS)} 失败")
    for f in FAILS:
        print(f"  ✗ {f}")
    # 等一会儿，让 DB writer 线程收尾
    time.sleep(0.2)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
