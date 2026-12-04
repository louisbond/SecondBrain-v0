"""识别策略（字幕优先 / 强制转写）的判定逻辑。

**背景**：`asr.recognition_policy` 这个配置以前**只写不读** ——
写进 config.toml 就没人再管它，界面上是个假开关。

现在把它接到采集流水线上：拿到视频后先走哪条路。

- `subtitle_first`（默认）：平台有字幕就用字幕，短视频/正文太薄才转写。
- `asr_only`：只要能拿到媒体直链就强制转写，字幕不用。

判定写成纯函数（不打接口、不读文件），才能单测。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.recognition import ASR_ONLY, SUBTITLE_FIRST, should_transcribe  # noqa: E402


def test_subtitle_first_uses_existing_rules():
    """字幕优先：有字幕就不转写；正文太薄 + 有直链才转写。"""
    # 有直链、正文够长、有字幕 → 不转写
    assert (
        should_transcribe(
            policy=SUBTITLE_FIRST,
            collect_audio=False,
            needs_asr=False,
            media_available=True,
            thin_text=False,
            short_video=True,
        )
        is False
    )
    # 有直链、正文太薄、短视频 → 转写
    assert (
        should_transcribe(
            policy=SUBTITLE_FIRST,
            collect_audio=False,
            needs_asr=False,
            media_available=True,
            thin_text=True,
            short_video=True,
        )
        is True
    )


def test_collect_audio_does_not_force_transcribe():
    """勾「保留音频」**不再**强制转写（v71m，2026-11-30）。

    ## 旧断言是反的

    这里原本写着「勾了保留音频 → 一定转写（要归档 MP3）」，并且它是绿的。
    但那条断言的语义和界面文案不符：勾选框叫**「保留音频」**，不是
    「强制转写」。用户勾它只想把 mp3 存下来，结果程序把已经拿到的字幕
    扔掉、重跑本地模型。

    实测日志（同一视频，字幕 3813 字已到手）：

        bilibili 字幕：BV1WViiyqEAQ 字幕=3813 字 类型=ai → 用字幕
        ASR 开始下载/抽音频 item=7 来源=https://...BV1WViiyqEAQ

    8.8 分钟的音频在 CPU-only 机器上要啃十几分钟，只为留一个 mp3。

    现在音频归档由独立任务负责，不再影响"用不用字幕"这个判定。
    **本用例就是钉住这个新语义的** —— 把那一支加回去它立刻红。
    """
    # 有字幕、正文够长、勾了保留音频 → 仍然**不转写**
    assert (
        should_transcribe(
            policy=SUBTITLE_FIRST,
            collect_audio=True,
            needs_asr=False,
            media_available=True,
            thin_text=False,
            short_video=True,
        )
        is False
    )
    # 长视频同理
    assert (
        should_transcribe(
            policy=SUBTITLE_FIRST,
            collect_audio=True,
            needs_asr=False,
            media_available=True,
            thin_text=False,
            short_video=False,
        )
        is False
    )


def test_subtitle_first_never_transcribes_without_media():
    """没有媒体直链就转不了写（拿不到音频）。"""
    assert (
        should_transcribe(
            policy=SUBTITLE_FIRST,
            collect_audio=False,
            needs_asr=False,
            media_available=False,
            thin_text=True,
            short_video=True,
        )
        is False
    )


def test_asr_only_forces_transcribe_when_media_available():
    """强制转写：有直链就转写，不看字幕也不看正文厚薄。"""
    assert (
        should_transcribe(
            policy=ASR_ONLY,
            collect_audio=False,
            needs_asr=False,
            media_available=True,
            thin_text=False,
            short_video=True,
        )
        is True
    )
    assert (
        should_transcribe(
            policy=ASR_ONLY,
            collect_audio=False,
            needs_asr=False,
            media_available=True,
            thin_text=False,
            short_video=False,
        )
        is True
    )


def test_asr_only_without_media_cannot_transcribe():
    """没有直链就转不了写 —— 只能退回字幕/正文。"""
    assert (
        should_transcribe(
            policy=ASR_ONLY,
            collect_audio=False,
            needs_asr=False,
            media_available=False,
            thin_text=True,
            short_video=True,
        )
        is False
    )


def test_needs_asr_always_transcribes():
    """平台自己要求转写（如抖音没给正文）→ 一定转写。"""
    assert (
        should_transcribe(
            policy=SUBTITLE_FIRST,
            collect_audio=False,
            needs_asr=True,
            media_available=True,
            thin_text=False,
            short_video=False,
        )
        is True
    )


def test_unknown_policy_falls_back_to_subtitle_first():
    """配置里写了不认识的策略 → 按字幕优先处理（别把采集搞挂）。"""
    assert (
        should_transcribe(
            policy="whatever",
            collect_audio=False,
            needs_asr=False,
            media_available=True,
            thin_text=True,
            short_video=True,
        )
        is True
    )


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
