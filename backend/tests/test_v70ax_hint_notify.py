"""提示一致性：转写中的标题 + 系统通知与软件内提示的对齐（v70ax）。

## 两个用户报的问题

### 1. 「只有第一个转写的有文件名」

截图：三个同时转写的条目显示 `转写中 aeca` / `转写中 0219` / `转写中 cf94`。

真相不是"第一个有名字、别的不显示"，而是**三个都只显示了 4 位哈希**——
用户根本分不清谁是谁，也不知道是什么内容。

根因：`title_hint` 第 4 步兜底取 `name[-4:]`。而转写中这一刻：
  · `title` 是内容哈希（平台导出的文件名就是哈希）
  · 正文还是占位 `（等待本地视频转写）`
  · 但 `source_name` 和 `duration_ms` **本来是可用的**，却没被用上

现在按信息量挑区分符：可读文件名 > 时长（`12:34`）> 哈希**前** 8 位。

### 2. 「系统提示和软件内提示不同步/有时差/有功能上的重合」

两类问题叠在一起：

| 问题 | 表现 | 根因 |
|---|---|---|
| 漏发 | 软件里提示了，右下角没有 | `_notify_done` 定义了但**从未调用** |
| 重复 | 两边同时跳 | 失败/ASR 完成两处不判"人在不在看" |

现在规则：**人在看软件 → 只发软件内 toast；窗口在后台 → 才发系统通知。**
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


# --------------------------------------------------------------------------
# 1) 转写中的标题：必须能区分，且有信息量
# --------------------------------------------------------------------------


def test_hint_uses_duration_when_no_body() -> None:
    """转写中只有哈希 + 时长 → 用时长（`12:34`）而不是 4 位哈希。

    「12:34 的视频」比 `cf94` 有用得多：用户记得自己导入的是个什么长度的片子。
    """
    from app.core.title_hint import title_hint

    h = "3de65a1abd713232bf40d81caceccf94"
    got = title_hint(h, "", h + ".mp4", "extracting", duration_ms=754000)
    assert got == "（转写中 12:34）", got


def test_hint_duration_formats_hours() -> None:
    """超过 1 小时要带小时位，不能显示成 `95:00`。"""
    from app.core.title_hint import title_hint

    h = "3de65a1abd713232bf40d81caceccf94"
    got = title_hint(h, "", h + ".mp4", "extracting", duration_ms=5700 * 1000)
    assert got == "（转写中 1:35:00）", got


def test_hint_uses_readable_source_name_first() -> None:
    """源文件名可读时优先用它 —— 比时长更直接。"""
    from app.core.title_hint import title_hint

    h = "3de65a1abd713232bf40d81caceccf94"
    got = title_hint(h, "", "录屏2026-11-27.mp4", "extracting", duration_ms=60000)
    assert got == "录屏2026-11-27", got


def test_hint_fallback_uses_hash_prefix_not_suffix() -> None:
    """三者都没有 → 哈希**前** 8 位。

    为什么是前 8 位：用户在资源管理器里看到的是 `3de65a1abd71...`，
    前 8 位能对上；后 4 位（原来的写法）对不上任何他看得见的东西。
    8 位也够区分 —— 内容哈希前 8 位撞车在实际库里几乎不可能。
    """
    from app.core.title_hint import title_hint

    a = "3de65a1abd713232bf40d81caceccf94"
    b = "e3341add3780e16e2a05e159258d0219"
    ga = title_hint(a, "", a + ".mp4", "extracting")
    gb = title_hint(b, "", b + ".mp4", "extracting")
    assert ga == "（转写中 3de65a1a）", ga
    assert gb == "（转写中 e3341add）", gb
    assert ga != gb, "两条必须能区分"


def test_three_pending_items_are_distinguishable() -> None:
    """复刻用户截图：三条同时转写，标题必须互不相同。"""
    from app.core.title_hint import title_hint

    hashes = [
        "3de65a1abd713232bf40d81caceccf94",
        "e3341add3780e16e2a05e159258d0219",
        "43c0017012489295b380159da1f6a8f1",
    ]
    got = [title_hint(h, "", h + ".mp4", "extracting") for h in hashes]
    assert len(set(got)) == 3, f"标题撞车了：{got}"


def test_short_source_name_does_not_beat_body() -> None:
    """`x.mp4` 这种过短文件名**不能**当标题，要让位给正文首句。

    这是改 duration 支持时顺带发现的真 bug：原来只要"不是哈希"就用，
    于是 `x.mp4` → 标题变成 `x`，比正文首句还没信息量。
    """
    from app.core.title_hint import title_hint

    h = "3de65a1abd713232bf40d81caceccf94"
    got = title_hint(h, "22岁中国小伙大三措学\n第二行", "x.mp4", "extracting")
    assert got == "22岁中国小伙大三措学", got


def test_truncated_hash_is_recognised() -> None:
    """界面上被截断的哈希（`3de65a1a...`）也必须判为哈希。

    原来 `...` 会被当成扩展名剥掉，`3de…` 这种短的判不出来，
    于是展示层把一个省略号哈希当成"用户起的好名字"原样返回。
    """
    from app.core.title_hint import looks_like_hash

    assert looks_like_hash("3de65a1a...") is True
    assert looks_like_hash("3de65a1a…") is True
    assert looks_like_hash("3de…") is True
    # 用户缩写不该被误判
    assert looks_like_hash("ab…") is False
    assert looks_like_hash("我的录屏") is False


def test_readable_title_untouched() -> None:
    """用户自己起的名字一个字都不许改。"""
    from app.core.title_hint import title_hint

    assert title_hint("这是我的3位", "正文", "x.mp4", "extracted") == "这是我的3位"
    assert title_hint("鸽子汤为啥都没喝", "", "", "extracting", duration_ms=99000) == (
        "鸽子汤为啥都没喝"
    )


# --------------------------------------------------------------------------
# 2) 系统通知与软件内提示对齐
# --------------------------------------------------------------------------


def test_notify_skips_when_user_watching() -> None:
    """人在看软件时，`notify()` 必须**不发**（返回 False）。

    这就是"不重复"的实现：软件内 toast 已经提示了，不再多弹一个系统通知。
    """
    from app.services import notifier

    notifier.mark_attention(True)
    try:
        assert notifier.user_is_watching() is True
        # winotify 可能没装，但这里不该走到那一步 —— 看门条件先拦下
        assert notifier.notify("t", "m") is False
    finally:
        notifier.mark_attention(False)


def test_notify_force_bypasses_watching(monkeypatch) -> None:
    """`force=True` 必须绕过判断（AI 降级这类必须让用户知道的事）。"""
    import sys as _sys
    import types

    from app.services import notifier

    sent: dict = {}

    class FakeToast:
        def __init__(self, **kw):
            sent.update(kw)

        def set_audio(self, *a, **k):
            pass

        def show(self):
            sent["shown"] = True

    fake_mod = types.SimpleNamespace(
        Notification=FakeToast,
        audio=types.SimpleNamespace(Default=None, Silent=None),
    )
    monkeypatch.setitem(_sys.modules, "winotify", fake_mod)
    monkeypatch.setattr(notifier, "_is_available", lambda: True)

    notifier.mark_attention(True)  # 人正在看
    try:
        assert notifier.user_is_watching() is True
        got = notifier.notify("t", "m", force=True)
        assert got is True, "force=True 时应该真的发出去"
        assert sent.get("shown") is True
    finally:
        notifier.mark_attention(False)


def test_attention_expires() -> None:
    """心跳过期后必须回到"不在看"。

    不实现过期的话：用户直接关掉窗口后 `_last_attention` 永远停在"可见"，
    之后所有系统通知都被静默吞掉 —— 比不实现还糟。
    """
    from app.services import notifier

    notifier.mark_attention(True)
    try:
        assert notifier.user_is_watching() is True
        # 直接把时间戳挪到很久以前
        notifier._last_attention -= notifier._ATTENTION_TTL + 1
        assert notifier.user_is_watching() is False, "过期后必须判为不在看"
    finally:
        notifier.mark_attention(False)


def test_attention_endpoint_exists() -> None:
    """前端心跳要有对应接口，否则上报全 404（静默失效）。"""
    src = (BACKEND_DIR / "app" / "api" / "routes" / "system.py").read_text(encoding="utf-8")
    assert "/system/attention" in src, "缺心跳接口"
    assert "mark_attention" in src, "接口没真的调 mark_attention"


def test_done_notification_is_actually_called() -> None:
    """`_notify_done` 必须**真的被调用** —— 它以前只定义不调用，
    于是"采集完成"从来只有软件内 toast、没有系统通知（用户报的漏发）。
    """
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    # 排除定义行与内部实现
    calls = [
        ln for ln in src.splitlines()
        if "_notify_done(" in ln and not ln.strip().startswith("def ")
    ]
    assert calls, "`_notify_done` 定义了但没有任何调用点"
    # 必须落在采集收尾的汇聚点上
    assert "_mark_raw_ready" in src
    idx = src.index("def _mark_raw_ready")
    tail = src[idx : idx + 6000]
    assert "_notify_done(" in tail, "_mark_raw_ready 里没调 _notify_done（三条分支会漏）"


def test_frontend_heartbeat_wired() -> None:
    """App.vue 必须真的启动心跳，否则后端永远认为"不在看"→ 事事都发系统通知。"""
    src = (BACKEND_DIR.parent / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
    assert "startAttentionHeartbeat" in src, "App.vue 没引入心跳"
    assert "stopAttention = startAttentionHeartbeat()" in src, "没在 onMounted 里启动"
    assert "stopAttention()" in src, "卸载时没停，定时器会泄漏"


# --------------------------------------------------------------------------
# 3) 列名陷阱：duration_ms 是输出字段，audio_ms 才是数据库列
# --------------------------------------------------------------------------


def test_review_list_uses_audio_ms_column() -> None:
    """`list_pending` 的 SQL 必须查 `audio_ms`，不能写 `duration_ms`。

    踩过：我把输出字段名 `duration_ms` 直接写进 SELECT，直接
    `no such column: duration_ms` —— 两条已存在的用例立刻红。
    数据库里叫 `audio_ms`（`workbench_service.status()` 组装输出时才改名）。
    """
    src = (BACKEND_DIR / "app" / "services" / "review_service.py").read_text(encoding="utf-8")
    idx = src.index("def list_pending")
    block = src[idx : idx + 900]
    assert "audio_ms" in block, "list_pending 没查 audio_ms（时长拿不到）"
    assert "duration_ms " not in block.replace("duration_ms=d", ""), (
        "SELECT 里出现了 duration_ms —— 数据库没有这一列"
    )


def test_pending_list_actually_returns_rows() -> None:
    """真跑一次 `list_pending`，确认 SQL 不报列名错误。

    纯源码断言抓不到"列名写错"之外的变化（比如以后有人删了 audio_ms）。
    这条走真实查询。
    """
    from app.services.review_service import get_review_service

    rows = get_review_service().list_pending(limit=5)
    assert isinstance(rows, list), rows
