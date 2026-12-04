"""批次 8.2：失败原因翻人话（`core/failure_reason.py`）。

这组用例锁的是**用户能看懂**这件事本身 ——
`PermissionError: [WinError 5] 拒绝访问。'D:\\...\\new_xxx.mp4'` 这种原文
是给人看日志的，不是给用户看界面的。

三个必须成立的约束：
1. 每个 false（失败态）都必须有 title + advice，不能只给机器码；
2. 不认识的码也要有兜底（新加的 error_reason 忘了登记时界面不能空白）；
3. **同一个码在不同阶段含义不同** —— `extract_failed` 是"网页抓不到"
   还是"文件写不进去"，要靠 error_detail 里的异常类型区分。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.failure_reason import ACTION_LABELS, explain  # noqa: E402

#: backend 里真实出现过的全部 error_reason（grep 出来逐个登记）。
REAL_REASONS = [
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
]


def test_not_failed_returns_none() -> None:
    """正常条目不能挂失败说明 —— 否则界面上会一直有个红块。"""
    assert explain("", "", status="extracted") is None
    assert explain("", "", status="reviewed") is None
    assert explain("", "", status="extracting") is None


def test_every_real_reason_is_explained() -> None:
    """每个真实码都要有人话，且不能落到兜底。"""
    for reason in REAL_REASONS:
        out = explain(reason, "some detail", status="extract_failed")
        assert out is not None, reason
        assert out["title"], f"{reason} 没有标题"
        assert out["advice"], f"{reason} 没有建议"
        assert out["title"] != "处理失败", f"{reason} 落到了兜底（说明没登记）"


def test_permission_error_beats_generic_reason() -> None:
    """`extract_failed` + PermissionError → 说的是"写不进去"，不是"网页抓不到"。

    这是最容易糊弄过去的一处：按 error_reason 查表会说"链接失效、需要登录"，
    而真实原因是磁盘/权限 —— 用户按错误建议折腾一圈还是失败。
    """
    detail = (
        "PermissionError: [WinError 5] 拒绝访问。: "
        "'D:\\AllDocument666\\SecondBrain\\data\\cache\\incoming\\new_34882308.mp4'"
    )
    out = explain("extract_failed", detail)
    assert out is not None
    assert out["title"] == "文件写入被拒绝"
    assert "磁盘空间" in out["advice"]
    # 路径要带出来，且只留末三级（完整路径在界面上必被省略号吃掉）
    assert "new_34882308.mp4" in out["detail"]
    assert len(out["detail"]) < 60


def test_disk_full_and_locked_are_distinguished() -> None:
    full = explain("extract_failed", "OSError: [Errno 28] No space left on device")
    assert full is not None and full["title"] == "磁盘空间不足"
    locked = explain("extract_failed", "OSError: [WinError 32] 另一个程序正在使用此文件")
    assert locked is not None and locked["title"] == "文件被占用"


def test_upstream_5xx_is_not_blamed_on_user() -> None:
    out = explain("ai_internal_error", "HTTPError: 502 Bad Gateway", status="ai_failed")
    assert out is not None
    assert out["title"] == "接口返回了错误"
    assert "设置" in "".join(out["action_labels"].values())


def test_unknown_reason_falls_back_with_code() -> None:
    """新加的码忘了登记 → 兜底里必须带原码，否则排查时无从下手。"""
    out = explain("brand_new_reason", "boom", status="extract_failed")
    assert out is not None
    assert out["title"] == "处理失败"
    assert "brand_new_reason" in out["detail"]


def test_actions_are_known_keys() -> None:
    """`actions` 里不能出现前端不认识的 key（否则按钮显示成英文变量名）。"""
    for reason in REAL_REASONS:
        out = explain(reason, "detail")
        assert out is not None
        for action in out["actions"]:
            assert action in ACTION_LABELS, f"{reason} 用了未登记的动作 {action}"
            assert out["action_labels"][action] == ACTION_LABELS[action]


def test_no_upload_media_when_audio_exists() -> None:
    """音频已在本地时不该建议「转写本地视频」—— 再传一遍只会覆盖正文。"""
    out = explain("asr_failed", "无语音", status="extracted", has_audio=True)
    assert out is not None
    assert "upload_media" not in out["actions"]
    # 手动补正文仍然要留着
    assert "manual" in out["actions"]


def test_detail_is_compressed_to_one_line() -> None:
    """traceback 要压成一行 —— 界面不可能显示 20 行栈。"""
    detail = (
        "Traceback (most recent call last):\n"
        '  File "app/workers/pipeline.py", line 900, in handle_asr\n'
        "    raise ValueError('模型加载失败')\n"
        "ValueError: 模型加载失败"
    )
    out = explain("asr_failed", detail, status="extracted")
    assert out is not None
    assert "\n" not in out["detail"]
    assert len(out["detail"]) <= 200


def test_empty_detail_does_not_break() -> None:
    """没 detail 时不能出现「详情：（空）」这种空洞提示。"""
    out = explain("asr_failed", "", status="extracted")
    assert out is not None
    assert out["detail"]  # 有兜底文案，不是空串


def test_ocr_skipped_is_not_an_error() -> None:
    """`ocr_skipped` 是"跳过了"，不是失败 —— 不能给"重试"按钮。"""
    out = explain("ocr_skipped", "画面上没有文字")
    assert out is not None
    assert out["retryable"] is False
    assert "retry" not in out["actions"]
