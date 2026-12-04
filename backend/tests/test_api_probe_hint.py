"""API 探活错误提示（v71ah）。每条都能证伪。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.api.routes.settings import _probe_hint  # noqa: E402


@pytest.mark.parametrize(
    ("status", "detail", "expect"),
    [
        (400, "Access denied, please make sure your account is in good standing", "账号状态异常"),
        (400, "invalid model deepseek-v4-x", "模型名"),
        (400, "bad request", "请求参数有误"),
        (401, "", "密钥无效或已过期"),
        (403, "", "权限"),
        (404, "", "接口路径或模型名不存在"),
        (429, "", "额度 / 频率超限"),
        (500, "", "接口返回非 200"),
    ],
)
def test_probe_hint_is_actionable(status: int, detail: str, expect: str) -> None:
    assert expect in _probe_hint(status, detail)


def test_both_probe_endpoints_share_one_hint() -> None:
    """v58：旧的单接口探活已废弃，现在只有档案探活一个入口。

    原来断言"两处都要用同一映射"，现在 `/ai-key/test` 返回 410 壳，
    只剩 `/ai-profiles/test` 一个真实探活 —— 映射逻辑仍必须集中，
    不能内联展开。
    """
    src = (BACKEND_DIR / "app" / "api" / "routes" / "settings.py").read_text(encoding="utf-8")
    code = "\n".join(line for line in src.splitlines() if not line.strip().startswith("#"))
    assert code.count("hint = _probe_hint(r.status_code, detail)") == 1, "档案探活要用统一映射"
    assert "429: \"额度/频率超限\"" not in code, "旧的内联映射没删干净"
