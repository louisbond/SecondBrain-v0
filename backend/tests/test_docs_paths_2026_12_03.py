"""v73：文档与实现不能漂移 —— 禁用已删除的页面名/路径/配置。

用户按说明书找「维护与系统 → 网络」，而设置页只有三个页签，
这正是反复发生的"文档说一套、界面做一套"。这里钉住最关键的过时串。

注意：README 里合法的「workbuddy 已删除」历史叙述要保留，
所以只查**确切的过时用法**（如 `provider = "workbuddy"`），不查裸词。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DOC_FILES = {
    "使用说明.md": [
        "### 首页",
        "维护与系统",
        "在首页文件树",
    ],
    "README.md": [
        "全套 14 项",
        "全套检查（14 项",
        "| `python scripts/user_journey_test.py`",
        "views/SettingsView.vue",
        "≤ 500 行",
        "最大 471",
        'provider = "workbuddy"',
        "`.github/workflows/e2e-windows.yml` 把",
    ],
    "config/config.example.toml": [
        '# workbuddy / ollama / openai_compat',
    ],
    "frontend/src/api/client.js": [
        "设置 → 维护与系统",
    ],
}


def test_no_stale_doc_paths() -> None:
    for rel, banned in DOC_FILES.items():
        path = ROOT / rel
        assert path.exists(), f"文档不存在：{rel}"
        text = path.read_text(encoding="utf-8")
        for needle in banned:
            assert needle not in text, f"{rel} 仍有过时表述：{needle}"


def test_current_nav_names_are_documented() -> None:
    """正向断言：说明书必须用当前导航名，不能只把旧词删掉。"""
    text = (ROOT / "使用说明.md").read_text(encoding="utf-8")
    assert "整合区" in text, "说明书应写明当前导航名「整合区」"
    assert "常规设置" in text, "说明书应写明当前设置页签名"
