"""把 AI 调用失败翻译成「用户能照着做」的中文（v57）。

为什么需要：以前失败时把接口返回的原始 JSON 直接灌到界面上
（`{"error":{"code":"InvalidEndpointOrModel.NotFound","message":"The model
or endpoint doubao-1-5-pro-32b-250115 does not exist..."}}`），
用户看到一屏英文，既不知道错在哪，也不知道该改哪个设置。

现在的做法：**分类 → 一句中文建议**，原始错误保留在 `raw` 里，
界面折叠展示（排查用）。分类依据是 `ProviderError` 的语义标记
（auth_required / rate_limited / quota）优先，其次看状态码与关键字。
"""

from __future__ import annotations

from typing import Any

from app.providers.ai_providers import ProviderError

# 错误码 → 用户能照做的中文
MESSAGES: dict[str, str] = {
    "not_configured": (
        "还没有配置 AI 接口。点「创作模型 → 接口设置」添加接口地址、密钥和模型后再试。"
    ),
    "auth": "API Key 无效或已过期，请在「接口设置」里重新填写密钥。",
    "permission": "这个密钥没有该模型的权限，换一个模型或到平台申请权限后再试。",
    "not_found": "接口里找不到这个模型（或接口地址填错了），请在「接口设置」里重新选择模型。",
    "rate_limit": "接口限流了，等一会儿或换一个模型再试。",
    "quota": "接口额度不足，去平台充值或换一条接口。",
    "timeout": "接口响应超时（素材太长或模型太慢），可以缩短素材或换更快的模型。",
    "network": "连不上接口：检查网络，或确认接口地址有没有写错。",
    "empty": "接口返回了空内容，换个模型或把思考强度调低再试。",
    "unknown": "AI 调用失败，具体原因见下方原始错误。",
}

# 关键字 → 错误码（顺序敏感：先匹配更具体的）
_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("not_configured", ("未配置 base_url", "尚未配置 ai 接口")),
    ("auth", ("401", "invalid api key", "invalid_api_key", "authentication", "unauthorized")),
    ("permission", ("403", "forbidden", "permission", "没有该模型")),
    ("not_found", ("404", "not found", "does not exist", "invalidendpointormodel", "无此模型")),
    ("rate_limit", ("429", "rate limit", "too many requests")),
    ("quota", ("quota", "insufficient", "余额", "额度")),
    ("timeout", ("timeout", "timed out", "超时")),
    ("network", ("connection", "connect", "network", "name resolution", "getaddrinfo", "网络")),
    ("empty", ("内容为空", "缺少 choices", "响应内容为空")),
)


def classify(exc: BaseException | str) -> dict[str, Any]:
    """判断一次失败的类别，返回 {code, message, raw, hint}。

    `hint` 与 `message` 同义（旧字段名，前端不同地方各用过一种，保留兼容）。
    """
    text = str(exc or "")
    low = text.lower()
    code = "unknown"

    if isinstance(exc, ProviderError):
        is_auth = getattr(exc, "auth_required", False)
        if is_auth:
            code = "auth"
        elif getattr(exc, "rate_limited", False):
            code = "rate_limit"
        elif getattr(exc, "quota", False):
            code = "quota"

    if code == "unknown":
        for name, words in _KEYWORDS:
            if any(w in low for w in words):
                code = name
                break

    message = MESSAGES.get(code, MESSAGES["unknown"])
    return {"code": code, "message": message, "hint": message, "raw": text[:600]}


def not_configured() -> dict[str, Any]:
    """还没配接口时的标准结果（不发请求）。"""
    return {
        "code": "not_configured",
        "message": MESSAGES["not_configured"],
        "hint": MESSAGES["not_configured"],
        "raw": "",
    }
