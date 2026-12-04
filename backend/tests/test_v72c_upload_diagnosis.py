"""v72c：上传 400 必须留下可诊断的证据。

真机反馈：POST /api/items/upload 收完 135MB 后 400（耗时 2–3 分钟），
日志只有状态码没有 detail —— 排查全靠猜。这里钉住两件事：
  ① access_log 把 4xx 响应体记进日志（覆盖框架层 400）
  ② filename 缺后缀时用 Content-Type 兜底，未知类型仍拒绝
"""
from __future__ import annotations

import logging
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "app" / "main.py"
ITEMS = ROOT / "app" / "api" / "routes" / "items.py"


def test_access_log_records_4xx_detail() -> None:
    src = MAIN.read_text(encoding="utf-8")
    start = src.index("async def access_log(")
    body = src[start : src.index("\n\n", start + 200)]
    assert "400 <= response.status_code < 500" in body, "只对 4xx 记响应体"
    assert "body_iterator" in body, "必须消费响应体才能拿到 detail"
    assert "detail=" in body, "日志必须带 detail="
    assert "content=raw" in body, "响应体必须原样还给客户端，不能截断"
    assert "Cache-Control" in MAIN.read_text(encoding="utf-8"), "no-store 头不能丢"


def test_access_log_masks_4xx_detail() -> None:
    """v73：4xx detail 里的 token/密钥不能原样落盘。"""
    from app.main import _redact_detail

    raw = '{"detail":"token=abcdefghijklmnop; 文件太大"}'
    masked = _redact_detail(raw)
    assert "abcdefghijklmnop" not in masked, f"token 没遮住：{masked}"
    assert "文件太大" in masked, "普通中文错误文案不能丢"

    bearer = "Authorization: Bearer sk-1234567890abcdef"
    assert "sk-1234567890abcdef" not in _redact_detail(bearer)

    plain = "只支持音视频文件：.mp4, .mov"
    assert _redact_detail(plain) == plain, "没有密钥时不能改动原文"


def test_upload_suffix_has_mime_fallback() -> None:
    src = ITEMS.read_text(encoding="utf-8")
    assert "def _upload_suffix(" in src
    assert '"video/mp4": ".mp4"' in src, "mp4 必须能兜底"
    start = src.index("def _upload_suffix(")
    body = src[start : start + 900]
    assert "content_type" in body, "缺后缀时必须看 Content-Type"
    assert "logger.warning" in body, "兜底与拒绝都要留日志"
    # 两个上传入口都用了统一函数（不能只修 upload 漏掉 upload-media）
    assert src.count("suffix = _upload_suffix(file)") == 2


def test_upload_suffix_fallback_behaviour() -> None:
    """真函数级验证：空后缀 + video/mp4 → .mp4；未知 MIME → 空串。"""
    from starlette.datastructures import Headers, UploadFile

    from app.api.routes.items import _upload_suffix

    good = UploadFile(
        filename="",
        file=_Bytes(),
        headers=Headers({"content-type": "video/mp4"}),
    )
    assert _upload_suffix(good) == ".mp4"

    unknown = UploadFile(
        filename="",
        file=_Bytes(),
        headers=Headers({"content-type": "application/x-weird"}),
    )
    assert _upload_suffix(unknown) == "", "未知类型不能裸放行"


class _Bytes:
    """最小可读文件对象；后缀检查在读取之前触发。"""

    def read(self, *_a, **_kw):
        return b""
