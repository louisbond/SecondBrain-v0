"""识别策略：拿到视频后先走哪条路。

**为什么单独成模块**：`asr.recognition_policy` 这个配置以前只写不读 ——
写进 config.toml 就没人再管它，界面上是个假开关（用户能选，选了没反应）。

现在把它接到采集流水线的判定上。判定写成**纯函数**（不读配置、不打接口），
好处有两个：
  1. 能单测（见 tests/test_recognition.py）
  2. 采集流水线里那一大坨布尔表达式变得可读

两个策略：
- `subtitle_first`（默认）：平台字幕可用就直接用，最快；
  只有短视频且正文太薄时才转写。
- `asr_only`：只要能拿到媒体直链就强制转写，字幕不用。
  没有直链就转不了写（拿不到音频），只能退回字幕/正文。

## v71m（2026-11-30）：「保留音频」不再影响是否转写

以前这里是"勾了保留音频就必须转写"，可界面那个勾选框写的是
**「保留音频」**，不是「强制转写」。用户勾它只想把 mp3 存下来，
结果程序把已经拿到的字幕扔掉、重跑一遍本地模型 —— 在一台 CPU-only
的机器上，8 分钟视频要白烧十几分钟。

实测日志（同一视频，字幕 3813 字已经到手）：

    bilibili 字幕：BV1WViiyqEAQ 字幕=3813 字 类型=ai → 用字幕
    ASR 开始下载/抽音频 item=7 来源=https://...BV1WViiyqEAQ

现在音频归档由**独立任务** `audio` 负责（`pipeline.handle_audio`），
和"用不用字幕"彻底解耦：正文照用字幕，mp3 后台慢慢下。
"""

from __future__ import annotations

SUBTITLE_FIRST = "subtitle_first"
ASR_ONLY = "asr_only"

# 低于这个字数的正文基本只是标题/简介，不是真正的文
TRANSCRIPT_MIN_CHARS = 200


def should_transcribe(
    *,
    policy: str,
    collect_audio: bool,
    needs_asr: bool,
    media_available: bool,
    thin_text: bool,
    short_video: bool,
) -> bool:
    """这一条素材要不要走 ASR 转写。

    参数：
    - policy: `subtitle_first` / `asr_only`（不认识的按字幕优先）
    - collect_audio: 用户勾了「保留音频」。**v71m 起不再影响判定** ——
      它只表示"要把 mp3 归档"，由独立的 `audio` 任务负责。
      参数保留是为了不破坏既有调用方（20 处），也方便将来若需
      "只要音频、不要正文"时再启用。
    - needs_asr: 平台自己没给正文（抖音等），必须转写
    - media_available: 拿到了媒体直链（没直链就转不了写）
    - thin_text: 正文太薄（只有标题/简介）
    - short_video: 短视频平台（抖音/快手）
    """
    # 平台明确要求转写（没正文）—— 两种策略下都得转。
    if needs_asr:
        return True

    # v71m（2026-11-30）：这里原本有一支
    #     if collect_audio and media_available: return True
    # 把"要归档 mp3" 当成了"必须转写"，与界面文案「保留音频」不符。
    # 已删除：音频归档改由 pipeline.handle_audio 独立执行，
    # 不再霸占转写这条路。
    _ = collect_audio  # 见 docstring：保留参数，不再参与判定

    if not media_available:
        # 拿不到音频，转不了写
        return False

    if policy == ASR_ONLY:
        return True

    # 字幕优先：短视频 + 正文太薄才值得转写（长视频字幕通常够用）
    return bool(short_video and thin_text)

    if policy == ASR_ONLY:
        return True

    # 字幕优先：短视频 + 正文太薄才值得转写（长视频字幕通常够用）
    return bool(short_video and thin_text)
