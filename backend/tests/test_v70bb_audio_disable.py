"""「保留音频」在纯文章链接时必须禁用（v70bb，用户 2026-11-27）。

## 用户的问题

「当粘贴的是链接，是否无法保留音频，如是则禁用【保留音频】」

## 后端事实

`core/recognition.py`：

```python
if collect_audio and media_available:   # 有媒体直链才走
    return True
```

所以：

| 输入 | 有音频可归档 |
|---|---|
| 本地文件 | ✅ |
| B站/抖音等视频链接 | ✅（能拿到直链） |
| **纯文章链接**（公众号/知乎/普通网页） | ❌ |

第三类勾了也什么都不会发生。前端据此禁用。

**这些测试守后端那份判定** —— 前端禁用只是提示，
真正决定"要不要下载音频"的是 `should_transcribe`。
如果它的行为变了（比如以后纯文章也去抽音频），
前端的禁用就变成误导，必须同步。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def _should(**kw):
    from app.core.recognition import should_transcribe

    base = {
        "policy": "subtitle_first",
        "collect_audio": False,
        "needs_asr": False,
        "media_available": False,
        "thin_text": False,
        "short_video": False,
    }
    base.update(kw)
    return should_transcribe(**base)


def test_collect_audio_with_media_no_longer_triggers_transcribe() -> None:
    """有媒体 + 勾了保留音频 → **不再**转写（v71m，2026-11-30）。

    ## 旧断言是反的

    这里原本断言 `is True`，理由是"要归档 MP3 必须转"——那时确实只有
    ASR 那条路能捎带归档音频。代价是勾一下就把字幕扔掉跑本地 CPU 转写。

    现在归档由独立的 `audio` 任务负责，和转写解耦。
    `test_collect_audio_without_media_does_nothing` 仍然有效：
    没媒体源既不转写、也不排 audio。
    """
    assert _should(collect_audio=True, media_available=True) is False


def test_collect_audio_without_media_does_nothing() -> None:
    """**纯文章链接：勾了保留音频也不该转写**。

    这正是"禁用"的依据 —— 有音频才谈得上保留，没音频时
    这个开关是空的，前端应该置灰而不是让人勾完等一个不会来的 MP3。
    """
    assert _should(collect_audio=True, media_available=False) is False


def test_needs_asr_always_transcribes() -> None:
    """平台明确要求转写（没正文）→ 两种策略都转。"""
    assert _should(needs_asr=True) is True
    assert _should(needs_asr=True, policy="asr_only") is True


def test_subtitle_first_long_video_no_transcribe() -> None:
    """字幕优先 + 长视频 + 正文够厚 → 不转写（字幕就够了）。"""
    assert _should(policy="subtitle_first", media_available=True, thin_text=False) is False


def test_asr_only_with_media_transcribes() -> None:
    """强制转写 + 有媒体 → 转。"""
    assert _should(policy="asr_only", media_available=True) is True


def test_short_video_thin_text_transcribes() -> None:
    """字幕优先 + 短视频 + 正文太薄 → 转（口播才有价值）。"""
    assert (
        _should(
            policy="subtitle_first",
            media_available=True,
            thin_text=True,
            short_video=True,
        )
        is True
    )


def test_frontend_video_host_list_covers_known_platforms() -> None:
    """前端的视频站域名清单必须覆盖后端支持的平台。

    漏一个的后果：那个平台的链接会让「保留音频」被错误禁用，
    而它其实能拿到直链。
    """
    src = (
        BACKEND_DIR.parent
        / "frontend"
        / "src"
        / "views"
        / "workbench"
        / "CollectSection.vue"
    ).read_text(encoding="utf-8")
    # 后端适配器支持的平台，各自至少有一个域名在前端清单里
    for host in ("bilibili.com", "douyin.com", "kuaishou.com", "xiaohongshu.com"):
        assert host in src, f"前端 VIDEO_HOSTS 缺 {host} —— 该平台会被错误禁用"


def test_frontend_disables_audio_by_default_false() -> None:
    """禁用逻辑必须真的绑到 checkbox 上（不是只算了个变量）。"""
    src = (
        BACKEND_DIR.parent
        / "frontend"
        / "src"
        / "views"
        / "workbench"
        / "CollectSection.vue"
    ).read_text(encoding="utf-8")
    assert ':disabled="!audioUsable"' in src, "checkbox 没绑禁用态"
    assert "audioUsable" in src
