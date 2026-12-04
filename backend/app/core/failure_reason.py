"""失败原因 → 人话（批次 8.2）。

## 为什么需要这个模块

`items.error_reason` 存的是机器码（`asr_failed` / `permission` / `thin_content` …），
`error_detail` 里是原始异常（可能是 `PermissionError: [WinError 5] 拒绝访问。
'D:\\...\\new_34882308.mp4'` 这种）。用户看到这些只会一头雾水 ——
他不知道**发生了什么**、**该做什么**，也不知道**点哪个按钮能救**。

所以统一在这里翻译成四段：

| 字段 | 含义 | 例子 |
|---|---|---|
| `title` | 一句话说发生了什么 | 文件写入被拒绝 |
| `detail` | 定位信息（路径/状态码/模型名） | 路径：data/cache/incoming/new_xxx.mp4 |
| `advice` | 该怎么办 | 检查磁盘空间，或该目录是否被其他程序占用 |
| `actions` | 可点的动作 | `["retry", "upload_media", "manual"]` |

## 设计约束

1. **未知原因必须有兜底**。新加的 error_reason 忘了登记时，界面不能空白 ——
   至少要把原始码和 detail 摆出来（`title = "处理失败"`，`detail` 带原码）。
2. **不能只靠 error_reason**。同一码在不同阶段含义不同：
   `extract_failed` 既可能是"网页抓不到"也可能是"文件写不进去"，
   要靠 `error_detail` 里的异常类型区分（`PermissionError` vs `HTTPError`）。
3. **不猜**。看不出具体原因就老实说"具体原因见详情"，不要编一个
   "网络问题"糊弄 —— 用户按错建议折腾一圈比什么提示都糟。
"""

from __future__ import annotations

import re
from typing import Any

#: 动作 → 前端按钮上的字。前端按这个表渲染，避免两边文案各说一套。
ACTION_LABELS = {
    "retry": "重试",
    "upload_media": "转写本地视频",
    "manual": "手动补正文",
    "reimport": "换个链接重导",
    "check_settings": "去设置检查",
    "open_log": "看日志",
}

#: 从 error_detail 里抠出文件路径（Windows 与 POSIX 都认）。
#: 引号里的优先 —— Python 异常的 repr 一定带引号，误判率最低。
_QUOTED_PATH_RE = re.compile(r"['\"]([A-Za-z]:[\\/][^'\"]+|/[^'\"]{4,})['\"]")
#: 常见异常类型 → 人话（detail 里出现就算数）
_EXC_HINTS = (
    ("PermissionError", "write_denied"),
    ("WinError 5", "write_denied"),
    ("WinError 32", "file_locked"),
    ("No space left", "disk_full"),
    ("Errno 28", "disk_full"),
    ("Timeout", "timeout"),
    ("timed out", "timeout"),
    ("ConnectionError", "network"),
    ("SSLError", "network"),
    ("502", "upstream"),
    ("503", "upstream"),
    ("504", "upstream"),
    ("UnicodeDecodeError", "encoding"),
    # v58：yt-dlp 下载失败是**网络/源站**问题，不是"视频没有人声"。
    # 原来这些 detail 落到 asr_failed 的通用文案「没读到人声」，
    # 建议用户"换一个文件" —— 指错了方向（文件没问题，是下载没成功）。
    ("yt-dlp", "download_failed"),
    ("ytdlp", "download_failed"),
    ("HTTP Error", "download_failed"),
    ("Video unavailable", "download_failed"),
    ("No such file", "missing_file"),
    ("FileNotFoundError", "missing_file"),
)


#: 登记过的原因码。**新增 error_reason 必须同时加到这张表和下面 `table`**
#: —— 只加一处的话，界面要么不显示、要么落进兜底说「处理失败」。
_KNOWN_REASONS = frozenset(
    {
        "no_adapter",
        "extract_failed",
        "thin_content",
        "transition_failed",
        "asr_failed",
        "asr_empty",
        "ocr_skipped",
        "ocr_failed",
        "layout_failed",
        "suggest_failed",
        "empty_content",
        "ai_internal_error",
        "ai_contract_failed",
        "parse_failed",
    }
)


def _kind_from_detail(detail: str) -> str:
    """从原始异常文本里猜出更具体的失败类型。

    这是 `error_reason` 之外的第二层判断 —— 同一个 `extract_failed`，
    「文件写不进去」和「网页 502」给的建议完全不同。
    """
    text = detail or ""
    for marker, kind in _EXC_HINTS:
        if marker in text:
            return kind
    return ""


def _extract_path(detail: str) -> str:
    """从异常文本里抠出文件路径（Windows 与 POSIX 都认）。

    只保留**末三级**：完整路径动辄 80 字符，界面上必然被省略号吃掉，
    而用户真正需要认的是 `incoming/new_xxx.mp4` 这一段。
    前缀用 `…` 表示被省略，不假装是完整路径。
    """
    match = _QUOTED_PATH_RE.search(detail or "")
    if not match:
        return ""
    raw = match.group(1).replace("\\\\", "\\")
    parts = [p for p in re.split(r"[\\/]", raw) if p]
    if len(parts) <= 3:
        return raw
    sep = "\\" if "\\" in raw else "/"
    return "…" + sep + sep.join(parts[-3:])


def _short_detail(detail: str, limit: int = 200) -> str:
    """把 traceback 压成一行可读的摘要。

    用户不需要看调用栈；但他需要看到**最后那句异常**。
    Python 的 traceback 最后一行恰好是 `ExcType: message`。
    """
    text = (detail or "").strip()
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    # 优先取"异常类型: 消息"那种行（traceback 的末行）
    for ln in reversed(lines):
        if re.match(r"^[A-Za-z_][\w.]*(Error|Exception|Warning)\b", ln) or ": " in ln:
            return ln[:limit]
    return lines[-1][:limit]


def _mk(
    title: str,
    advice: str,
    actions: list[str],
    detail: str = "",
    retryable: bool = True,
) -> dict[str, Any]:
    return {
        "title": title,
        "detail": detail,
        "advice": advice,
        "actions": actions,
        "action_labels": {a: ACTION_LABELS.get(a, a) for a in actions},
        "retryable": retryable,
    }


def explain(
    error_reason: str,
    error_detail: str = "",
    status: str = "",
    extractor: str = "",
    has_audio: bool = False,
) -> dict[str, Any] | None:
    """把失败原因翻成人话。**不是失败态时返回 None**（界面据此不显示任何东西）。

    `has_audio=True` 时建议里会去掉"转写本地视频" —— 音频已经在本地了，
    再传一遍只会覆盖正文。
    """
    reason = str(error_reason or "").strip()
    detail_raw = str(error_detail or "")
    kind = _kind_from_detail(detail_raw)
    path = _extract_path(detail_raw)
    short = _short_detail(detail_raw)
    # 判断"这是不是失败态"。三种任一即可：
    #   ① 状态本身是失败态（extract_failed / ai_failed）
    #   ② 原因码在表里登记过（有些码在条目仍是 extracted 时也会挂着：
    #      采集"成功"但没内容、或后处理失败 —— 用户看到的是一条正常条目
    #      配一个红徽标却没有任何说明）
    #   ③ **detail 里的异常类型能认出具体故障**（写不进去/磁盘满/被占用）
    #
    # ③ 是测试逮出来的：`explain("extract_failed", "PermissionError …")`
    # 不传 status 时曾返回 None —— 因为 extract_failed 不在 ② 的白名单里，
    # 而调用方（诊断页、脚本）不一定知道状态。既然能从 detail 认出
    # "文件写入被拒绝"，那它无论如何都该给出一句人话。
    is_failed = (
        status in ("extract_failed", "ai_failed")
        or bool(kind)
        or reason in _KNOWN_REASONS
        # 有原始异常且明显是报错（不是空串/占位）时也认：宁可多解释一次，
        # 也别让用户面对一个红点却没有说明。
        or bool(short and re.search(r"(Error|Exception|失败|错误)", short))
    )
    if not is_failed:
        return None

    # ---- ① 先按"具体异常类型"给（比 error_reason 更准确）----
    if kind == "write_denied":
        return _mk(
            "文件写入被拒绝",
            "检查磁盘空间是否够用，以及该目录是否被其他程序占用"
            "（杀毒软件的实时扫描偶尔会短暂锁住新文件）",
            ["retry", "open_log"],
            detail=f"路径：{path}" if path else short,
        )
    if kind == "file_locked":
        return _mk(
            "文件被占用",
            "该文件正被别的程序打开。关掉播放器/编辑器后再重试",
            ["retry"],
            detail=f"路径：{path}" if path else short,
        )
    if kind == "disk_full":
        return _mk(
            "磁盘空间不足",
            "清理一下磁盘再重试；视频转写需要临时空间（约文件大小的 2 倍）",
            ["retry", "open_log"],
            detail=short,
        )
    if kind == "upstream":
        return _mk(
            "接口返回了错误",
            "上游接口临时不可用（502/503/504）。等几分钟重试；"
            "如果一直失败，去设置里换一个接口",
            ["retry", "check_settings"],
            detail=short,
        )
    if kind == "network":
        return _mk(
            "网络连接失败",
            "检查网络或代理设置后重试。国内访问境外服务可能需要代理",
            ["retry", "check_settings"],
            detail=short,
        )
    if kind == "timeout":
        return _mk(
            "请求超时",
            "网络慢或服务端响应太慢。稍后重试；频繁超时可在设置里调大超时时间",
            ["retry", "check_settings"],
            detail=short,
        )
    if kind == "download_failed":
        return _mk(
            "视频下载失败",
            "源站链接失效、需要登录、或网络/代理不通。可稍后重试；"
            "反复失败就把视频下载到本地，用「转写本地视频」导入",
            ["retry", "upload_media"],
            detail=short,
        )
    if kind == "missing_file":
        return _mk(
            "源文件不在了",
            "文件可能在清理缓存时被删。重新导入一次，或改用「转写本地视频」",
            ["retry", "upload_media"],
            detail=f"路径：{path}" if path else short,
            retryable=True,
        )
    if kind == "encoding":
        return _mk(
            "文件编码无法识别",
            "可能不是文本文件，或者文件已损坏。换个来源重试",
            ["retry"],
            detail=short,
        )

    # ---- ② 再按 error_reason 给（业务语义）----
    table: dict[str, dict[str, Any]] = {
        "asr_failed": _mk(
            "没读到人声",
            "纯音乐 / 纯画面 / 全程外语的视频属正常情况。"
            "可改用「转写本地视频」换一个文件，或手动补正文",
            ["upload_media", "manual", "retry"],
            detail=short or "本地转写没识别出任何语音",
        ),
        "asr_empty": _mk(
            "转写结果为空",
            "音频里没有说话内容。若画面有文字，可在设置里把 OCR 触发改成 always",
            ["upload_media", "manual", "check_settings"],
            detail=short or "本地转写结果为 0 字",
        ),
        "thin_content": _mk(
            "正文太短，可能没抓全",
            "页面可能需要登录、或者是图片型内容。可以手动粘贴正文，或改用本地视频转写",
            ["manual", "upload_media"],
            detail=short,
        ),
        "no_adapter": _mk(
            "这个链接没有对应的解析器",
            "该平台还不支持自动采集。把视频存到本地后用「转写本地视频」导入",
            ["upload_media", "reimport"],
            detail=short,
        ),
        "ocr_failed": _mk(
            "画面文字识别失败",
            "OCR 是可选组件。可在设置 → 能力 里确认它是否可用；不可用不影响语音转写",
            ["retry", "check_settings"],
            detail=short,
        ),
        "ocr_skipped": _mk(
            "跳过了画面文字识别",
            "没有可用的视频来源，或判定画面上没有文字。不是错误，正文照样可用",
            ["check_settings"],
            detail=short,
            retryable=False,
        ),
        "parse_failed": _mk(
            "加工失败",
            "AI 处理这一步没走通。可直接手写内容，或稍后重试",
            ["retry", "manual"],
            detail=short,
        ),
        "layout_failed": _mk(
            "排版失败",
            "AI 排版这一步没走通，原文不受影响。可重试或保持原文",
            ["retry"],
            detail=short,
        ),
        "suggest_failed": _mk(
            "归档建议生成失败",
            "只影响标签/分区建议，正文和入库都不受影响。可随时重新生成",
            ["retry"],
            detail=short,
            retryable=True,
        ),
        "empty_content": _mk(
            "没有可加工的内容",
            "正文是空的，AI 无从下手。先补正文（手动粘贴或转写视频）",
            ["manual", "upload_media"],
            detail=short,
        ),
        "ai_internal_error": _mk(
            "AI 调用出错了",
            "接口报错或返回格式不对。可在设置里确认接口和密钥；也可以先手写内容",
            ["retry", "check_settings", "manual"],
            detail=short,
        ),
        "ai_contract_failed": _mk(
            "AI 返回的内容不合格式",
            "模型没按要求的 JSON 结构返回。换个模型或重试通常能过",
            ["retry", "check_settings"],
            detail=short,
        ),
        "transition_failed": _mk(
            "状态切换失败",
            "条目当前状态不允许这个操作。刷新后再试；一直不行请重新采集",
            ["retry"],
            detail=short,
        ),
        "extract_failed": _mk(
            "采集失败",
            "链接可能失效、需要登录，或平台限制了抓取。"
            "可以先手动补正文，或把视频存到本地再转写",
            ["retry", "upload_media", "manual", "reimport"],
            detail=short,
        ),
    }
    hit = table.get(reason)
    if hit is not None:
        if has_audio and "upload_media" in hit["actions"]:
            # 音频已在本地，再传一次只会覆盖正文 —— 去掉这个建议
            hit["actions"] = [a for a in hit["actions"] if a != "upload_media"]
            hit["action_labels"].pop("upload_media", None)
        return hit

    # ---- ③ 兜底：不认识的码也要说清楚，不能空白 ----
    return _mk(
        "处理失败",
        "具体原因见下方详情。可以先重试一次；反复失败请打开日志",
        ["retry", "open_log"],
        detail=("原因码 " + reason + "：" + short) if reason else (short or "没有更多信息"),
    )
