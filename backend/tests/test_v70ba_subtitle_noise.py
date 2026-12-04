"""B 站「音乐符号字幕」必须被识别成垃圾，交给 ASR（v70ba，2026-11-27）。

## 用户报的「原文显示的对不上」

截图：选中「怎么做，才能立刻掌控自己的时间？」，原文却是
「UP主：达尔文散人 / 简介：大道至简」。看起来是"串条了"，
但查下来**三条不同视频的正文真的完全一样**：

    UP主：达尔文散人
    简介：大道至简，悟者大成。
    ♪ 音乐 ♪   × 13

B 站对**没有口播**的视频（纯音乐/纯画面）也会给一份 AI 字幕，
内容就是重复的音乐符号。程序原来"非空即有效"，于是：
  · 不走 ASR（以为已经有字幕）
  · 三条视频正文撞成一样
  · 用户以为界面串条了

修法：`_subtitle_is_noise()` 判掉无意义内容，返回空 → 交给 ASR。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def test_music_symbols_are_noise() -> None:
    """只有 `♪ 音乐 ♪` 的字幕必须判为垃圾。"""
    from app.adapters.bilibili import _subtitle_is_noise

    text = "\n".join(["♪ 音乐 ♪"] * 13)
    assert _subtitle_is_noise(text) is True


def test_real_speech_is_not_noise() -> None:
    """正常口播字幕不能误判。"""
    from app.adapters.bilibili import _subtitle_is_noise

    text = (
        "今天我们来聊一聊知识管理这个话题。首先要明确一点，"
        "知识库不等于第二大脑，它只是一个存储工具。"
        "真正重要的是你如何把知识用起来，形成自己的判断。"
    )
    assert _subtitle_is_noise(text) is False


def test_filler_words_are_noise() -> None:
    """B 站常见填充词（求赞/关注）单独出现时也是空的。"""
    from app.adapters.bilibili import _subtitle_is_noise

    assert _subtitle_is_noise("请不吝点赞 订阅 转发 打赏支持明镜与点点栏目") is True


def test_empty_is_noise() -> None:
    from app.adapters.bilibili import _subtitle_is_noise

    assert _subtitle_is_noise("") is True
    assert _subtitle_is_noise("   \n\n  ") is True
    assert _subtitle_is_noise("。。。") is True


def test_too_short_is_noise() -> None:
    """太短的字幕不可用（"好的" 两个字当正文毫无意义）。"""
    from app.adapters.bilibili import _subtitle_is_noise

    assert _subtitle_is_noise("好的") is True


def test_mixed_music_and_speech_is_not_noise() -> None:
    """有音乐符号但也有实质口播 → 不是垃圾。

    这条防"一刀切"：真实视频经常开头有 `♪` 再接着说人话。
    """
    from app.adapters.bilibili import _subtitle_is_noise

    text = (
        "♪ 音乐 ♪\n"
        "大家好，今天想跟大家分享一个我用了三年的笔记方法。"
        "它的核心不是收集，而是在需要的时候能找回来。"
        "所以我给每一条笔记都强制写一个「什么时候会用到」。\n"
        "♪ 音乐 ♪"
    )
    assert _subtitle_is_noise(text) is False


def test_adapter_returns_empty_for_noise_subtitle(monkeypatch) -> None:
    """`_download_subtitle` 遇到垃圾字幕必须返回空串（触发 ASR 路径）。

    用假的 client 模拟 B 站返回，验证集成点真的接上了 ——
    只测 `_subtitle_is_noise` 这个纯函数不够，
    忘了在 `_download_subtitle` 里调用它的话照样是原 bug。
    """
    from app.adapters.bilibili import BilibiliAdapter

    adapter = BilibiliAdapter(cookie=None)

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"body": [{"content": "♪ 音乐 ♪"} for _ in range(13)]}

    class FakeClient:
        def get(self, _url):
            return FakeResp()

    # `client` 是 property（每次读都新建 httpx.Client），不能直接赋值 ——
    # 用 monkeypatch 换掉 property 本身。
    monkeypatch.setattr(
        type(adapter), "client", property(lambda _self: FakeClient())
    )
    assert adapter._download_subtitle("http://example.com/sub.json") == "", (
        "垃圾字幕没被过滤 —— 会继续走「有字幕」分支，正文变成音乐符号"
    )
