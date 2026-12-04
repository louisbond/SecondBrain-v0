"""链接与本地文件的功能对等（v70bd，2026-11-27）。

## 用户的观察

「按理说链接和本地文件的各功能要差不多，怎么链接的【保留音频】不起作用，
【全部任务里】点进去也看不了【原文】，其他的类似问题也要找出来修了。」

## 查出来的三处不对等

### ① 保留音频对链接完全无效

`media_available=bool(media_url)` —— 只看适配器解析出的直链。
而适配器里**只有抖音**返回 `extra["media"]`：

    $ grep -rn '"media":' app/adapters/*.py
    app/adapters/douyin.py:209:  "media": media,

B站/快手/小红书不返回直链 → `collect_audio and media_available` 永不成立
→ 用户勾了「保留音频」，什么都不会发生，而且**毫无提示**。

但 `asr_service.transcribe(url)` 本来就支持直接吃原始链接（走 yt-dlp）。
修法：已知视频站的原始链接也算可用媒体源。

### ② 任务状态页点进去看不到原文

`openItem()` 对缓存区条目只 `router.push('/workbench')`，**不选中那一条**
→ 用户点 A 看到 B 的原文。

修法：跳转前 `requestFocusItem(id)`，审阅区 `loadList()` 优先选中它。

### ③ 「粘贴文案」只在失败时可点

`v-if="item.state === 'fail'"` —— 但"正文太薄"（链接只抓到简介、
字幕是音乐符号）不是失败态，用户同样需要自己贴文案。

修法：失败 **或** 正文 < 200 字都可点。

### 附带修的隐患

`has_audio` 只看 `audio_path` 字段有值 → 文件被删后界面仍有「听音频」按钮，
点了 404。改成 `is_file()` 校验。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND = BACKEND_DIR.parent / "frontend" / "src"


# --------------------------------------------------------------------------
# ① 保留音频对链接生效
# --------------------------------------------------------------------------


def test_video_platform_url_counts_as_media_available() -> None:
    """视频站的原始链接必须被当作"有媒体源"。

    这是"保留音频对链接无效"的根因：只有抖音返回直链，
    而 `transcribe()` 明明支持直接吃原始链接（yt-dlp）。
    """
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    assert "url_playable" in src, "缺 url_playable 判定"
    assert "media_available = bool(media_url) or url_playable" in src, (
        "media_available 仍然只看直链 —— 链接的保留音频不会生效"
    )


def test_url_playable_covers_all_video_platforms() -> None:
    """`_MEDIA_REFERERS` 里的平台都该算"可播"（它们都有 Referer 配置）。"""
    from app.workers.pipeline import _MEDIA_REFERERS

    for p in ("bilibili", "douyin", "kuaishou", "xiaohongshu"):
        assert p in _MEDIA_REFERERS, f"{p} 不在 _MEDIA_REFERERS 里"


def test_collect_audio_with_video_url_still_archives_audio() -> None:
    """勾了保留音频 + 视频站链接 → 音频仍然要能归档。

    ## v71m（2026-11-30）改了实现方式，但**这条诉求不能退**

    原来这里断言的是「必须转写，否则音频归档不了」——因为那时归档音频
    只能靠 ASR 那条路捎带着做。代价是一旦勾选就把字幕扔掉、跑本地 CPU 转写。

    现在音频归档是独立的 `audio` 任务（`pipeline.handle_audio`），
    不再依赖转写。所以：
      · `should_transcribe` 返回 False（正文用字幕，不转写）
      · 但 `collect_audio and media_available` 时 pipeline 会排 audio 任务

    本用例护住**后半句**（链接的 audio 能归档），
    前半句由 `test_collect_audio_does_not_force_transcribe` 护住。
    """
    from app.core.recognition import should_transcribe

    # 不转写：正文用字幕
    got = should_transcribe(
        policy="subtitle_first",
        collect_audio=True,
        needs_asr=False,
        media_available=True,  # ← 链接也算 True（v70bd 的关键修复，不能退）
        thin_text=False,
        short_video=True,
    )
    assert got is False, "勾保留音频不该再强制转写（v71m）"

    # 但 pipeline 里必须排 audio 任务，否则音频真的归档不了
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    assert "_enqueue_audio(item_id)" in src, "字幕分支没有排 audio 任务 —— 音频永远不会归档"
    assert "if collect_audio and media_available:" in src, (
        "排 audio 的条件不对：纯文章链接（无媒体源）不该排，视频链接必须排"
    )


# --------------------------------------------------------------------------
# ② 任务状态页跳转要选中对应条目
# --------------------------------------------------------------------------


def test_status_view_requests_focus_before_nav() -> None:
    """`openItem()` 跳采集区前必须请求选中该条。"""
    src = (FRONTEND / "views" / "StatusView.vue").read_text(encoding="utf-8")
    assert "requestFocusItem" in src, "没请求选中 —— 用户点 A 看到 B"
    i = src.find("function openItem")
    assert i > 0
    block = src[i : i + 1200]
    assert "requestFocusItem(" in block, "openItem 里没调用 requestFocusItem"


def test_review_consumes_pending_focus() -> None:
    """审阅区 `loadList()` 必须消费这个意图，否则请求白写。"""
    src = (FRONTEND / "composables" / "review" / "useWorkbenchReview.js").read_text(
        encoding="utf-8"
    )
    assert "takePendingFocus" in src, "审阅区没消费 pending focus"
    i = src.find("async function loadList")
    assert i > 0
    block = src[i : i + 1800]
    assert "takePendingFocus()" in block, "loadList 里没取用，跳转后不会选中目标条目"


def test_focus_request_is_one_shot() -> None:
    """意图读后即清 —— 否则每次轮询都把用户拽回那条。"""
    src = (FRONTEND / "composables" / "review" / "focusRequest.js").read_text(
        encoding="utf-8"
    )
    assert "pendingFocusId.value = null" in src, "takePendingFocus 没清空"
    i = src.find("export function takePendingFocus")
    assert i > 0
    block = src[i : i + 400]
    assert "value = null" in block, "读后不清 → 轮询会反复拽回"


def test_focus_rejects_invalid_ids() -> None:
    """非正数/非数字的 id 不该被接受（防止 `undefined` 被当成有效值）。"""
    src = (FRONTEND / "composables" / "review" / "focusRequest.js").read_text(
        encoding="utf-8"
    )
    assert "Number.isFinite(n)" in src and "n > 0" in src


# --------------------------------------------------------------------------
# ③ 「粘贴文案」不再只在失败时可见
# --------------------------------------------------------------------------


#: v71j：「任务行」的渲染从 `views/StatusView.vue` 抽到了
#: `components/status/TaskRow.vue`（StatusView 到 719 行超 700 硬上限）。
#:
#: 这三条断言的本质是**同一件事**：按钮条件与面板条件必须同时放宽，
#: 否则"点了没反应"。它们关心的不是"代码在哪个文件"，而是"这两处条件同源"。
#:
#: 所以不把它们固定在一个路径上 —— 而是取**两处拼起来**再断言。
#: 这样无论以后这一行搬到哪个组件，只要两个条件仍在同一份代码里
#: 由同一个函数决定，断言就成立；一旦分家立刻红。
def _task_row_sources() -> str:
    """任务行相关的源码（列表页 + 行组件），拼起来查。"""
    parts = []
    for rel in (("views", "StatusView.vue"), ("components", "status", "TaskRow.vue")):
        f = FRONTEND.joinpath(*rel)
        if f.exists():
            parts.append(f.read_text(encoding="utf-8"))
    assert parts, "找不到任务行的源码（StatusView / TaskRow 都不存在）"
    return "\n".join(parts)


def test_fill_body_available_for_thin_content() -> None:
    """正文太薄（非失败态）也要能粘贴文案。"""
    src = _task_row_sources()
    assert "canFillBody" in src, "缺 canFillBody"
    # 按钮的 v-if 必须挂在 canFillBody 上。
    # v71j：这里不写死 `canFillBody(item)` —— 抽成子组件后它成了
    # 一个 computed（不带 `(item)` 参数）。要紧的是"按钮的显示条件
    # 由 canFillBody 决定"，不是它长什么样。
    hit = [ln for ln in src.splitlines() if "canFillBody" in ln and "v-if" in ln]
    assert hit, "粘贴文案按钮的 v-if 里没接 canFillBody —— 薄正文仍无入口"


def test_fill_body_panel_condition_matches_button() -> None:
    """**输入面板**的条件必须与按钮同步（v70bd 自查发现真 bug）。

    只放宽按钮、不放宽面板的后果：正文薄的非失败条目点了「粘贴文案」，
    `filling` 设了但面板 `v-if` 不成立 → 页面上什么都不出现，
    用户以为按钮坏了。比不放宽入口更糟（原来按钮根本不显示）。

    断言方式：定位 `class="fill-box"`，往回看 400 字符找它的 `v-if`，
    必须同时含 `canFillBody`。不这么查的话，只改按钮也能通过 ——
    上面那条 test_fill_body_available_for_thin_content 就是这么假绿的。
    """
    src = _task_row_sources()
    i = src.find('class="fill-box"')
    assert i > 0, "找不到 fill-box"
    head = src[max(0, i - 400) : i]
    # 同上：接受 `canFillBody(item)` 与 `canFillBody` 两种写法
    assert "canFillBody" in head, (
        "fill-box 面板的 v-if 没接 canFillBody —— 按钮能点但面板不出现"
    )


def test_fill_body_excludes_processing_states() -> None:
    """处理中的不给「粘贴文案」—— 那时正文没出来是正常的。"""
    src = _task_row_sources()
    i = src.find("canFillBody = computed(")
    assert i > 0, "找不到 canFillBody 的定义"
    assert i > 0
    block = src[i : i + 900]
    for st in ("queued", "extracting"):
        assert st in block, f"canFillBody 没排除 {st}"


# --------------------------------------------------------------------------
# 附带：has_audio 要判文件存在
# --------------------------------------------------------------------------


def test_has_audio_checks_file_existence() -> None:
    """`audio_path` 指向的文件不存在时，不能显示「听音频」（点了 404）。"""
    src = (BACKEND_DIR / "app" / "services" / "workbench_service.py").read_text(
        encoding="utf-8"
    )
    assert "_audio_exists" in src, "缺文件存在性判断"
    assert '"has_audio": _audio_exists(' in src, "has_audio 仍只看字段有值"


def test_audio_exists_helper() -> None:
    """`_audio_exists` 的三种输入：空 / 不存在 / 存在。"""
    import tempfile

    from app.services.workbench_service import _audio_exists

    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "a.mp3"
        f.write_bytes(b"x")
        assert _audio_exists(str(f)) is True
        assert _audio_exists("") is False
        assert _audio_exists(None) is False
        assert _audio_exists(str(Path(td) / "nope.mp3")) is False
