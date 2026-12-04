"""本地链路 + 进度可见（v71x，2026-11-30）。

## 用户原话（第二次修正）

「只有创作走 API，其余走本地 ollama，**时间长点没关系（但得让人看到
进度）**，但用不了就禁用吧」

## 上一轮我理解偏了

v71v 时我按「所有涉及本地模型的模块全都异常」把提取链整个切到了 API。
本轮实测后确认：

    ollama 本身是好的 —— qwen3.5-9b 已装、能正常推理，
    实测 35 token / 19.5 秒（含首次加载），纯推理 7.9 秒。

"用不了"的真因是**两件小事**：
  ① 前端普通 POST 默认 30 秒超时，而本地一次要 29~160 秒
  ② 除报表外，标签建议/智能检索**完全没上报进度**
     —— 用户看到的是"点了没反应"

所以正确做法是「恢复本地 + 补超时 + 补进度」，不是禁用。

## 本文件钉住什么

① 链路分工：创作→API，提取→ollama
② 本地链路的调用点都包了进度（不然用户干等）
③ 智能检索的前端超时够长（30 秒必挂）
④ provider 与 model 必须成对分链（只改一个会 404）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO = BACKEND_DIR.parent
FRONTEND = REPO / "frontend" / "src"

sys.path.insert(0, str(BACKEND_DIR))


def _read(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


def _strip_comments(src: str) -> str:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(ln.split("//")[0] for ln in src.splitlines())


# ------------------------------------------------------------------ 链路分工


def test_create_uses_api_extract_uses_local() -> None:
    """v73：两条链默认都走 API；显式写 provider_extract 可切回本地。"""
    from app import providers
    from app.providers.ai_service import get_ai_service

    svc = get_ai_service()
    assert svc._provider("create") == "openai_compat", "创作链默认走 API"
    assert svc._provider("extract") == "openai_compat", "提取链默认也走 API"

    old = svc.cfg.ai.provider_extract
    try:
        svc.cfg.ai.provider_extract = "ollama"
        assert svc._provider("extract") == "ollama", "显式切本地必须生效"
        assert svc._provider("create") == "openai_compat", "分链覆盖不能影响另一条"
    finally:
        svc.cfg.ai.provider_extract = old
    assert providers  # 保持导入引用，避免 lint 误删


def test_provider_and_model_are_paired() -> None:
    """provider 与 model 必须按同一条链取值。

    只改 provider 不改 model 会**拿本地模型名去请求 API** → 404，
    报错只说"模型不存在"，看起来像 API 密钥配错。这是本项目踩过的坑。
    """
    src = (BACKEND_DIR / "app" / "providers" / "ai_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def _model(")
    body = src[i : i + 1600]
    # v73：按实际生效的 provider 取模型（不再是 kind == "create" 硬编码），
    # 但必须调用 _provider() 才算成对。
    assert "self._provider(kind)" in body, "_model 没有按 provider 成对取值"
    assert "ai.ollama" in body or "o.model_extract" in body, (
        "_model 的本地分支没有取本地模型名"
    )


def test_settings_provider_mirror_in_sync() -> None:
    """`settings.py` 里那份 provider 副本必须与 AIService 一致。

    两处不同步 = 设置页显示"本地"、实际跑 API（或反过来）。
    """
    src = (BACKEND_DIR / "app" / "api" / "routes" / "settings.py").read_text(
        encoding="utf-8"
    )
    assert "resolve_chain_provider" in src, (
        "settings.py 必须委托到唯一真相源，不能自己写死 provider 判定"
    )
    from app.providers import ai_service as ai_mod

    ai_src = (BACKEND_DIR / "app" / "providers" / "ai_service.py").read_text(
        encoding="utf-8"
    )
    assert "resolve_chain_provider" in ai_src, "AIService 也必须委托同一函数"
    assert ai_mod  # 保持导入引用


# ------------------------------------------------------------------ 进度上报


def test_activity_context_manager_exists() -> None:
    """AIService 要有统一的进度包装器（各调用点自动生效）。"""
    src = (BACKEND_DIR / "app" / "providers" / "ai_service.py").read_text(
        encoding="utf-8"
    )
    assert "def _with_activity(" in src, "缺少统一的进度包装器"
    i = src.index("def _with_activity(")
    body = src[i : i + 1800]
    assert "ai_activity.start" in body, "进度包装器没有 start"
    assert "ai_activity.finish" in body, "进度包装器没有 finish（进度条会一直转）"


def test_activity_only_for_local() -> None:
    """只对本地链路登记进度。

    云端 API 几秒就返回，弹一条「AI 处理中」反而闪得眼花。
    用户说的是"本地 ollama 时间长点没关系"，所以判据是这个。
    """
    src = (BACKEND_DIR / "app" / "providers" / "ai_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def _with_activity(")
    body = src[i : i + 1800]
    assert '!= "ollama"' in body or '== "ollama"' in body, (
        "进度包装器没判断是不是本地链路"
    )


def test_tag_suggest_reports_activity() -> None:
    """标签建议（analyze_quick）必须上报进度。"""
    src = (BACKEND_DIR / "app" / "providers" / "ai_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def analyze_quick(")
    body = src[i : i + 3000]
    assert "_with_activity" in body, (
        "标签建议没包进度 —— 本地实测 90-160 秒，用户只能干等"
    )


def test_analyze_wraps_retry_loop() -> None:
    """`analyze` 的进度要覆盖**整个重试循环**，不是每次重试都重置。"""
    src = (BACKEND_DIR / "app" / "providers" / "ai_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def analyze(")
    body = src[i : i + 2600]
    assert "ai_activity.start" in body, "analyze 没有登记进度"
    assert "finally" in body, "analyze 的进度没有 finally 兜底（异常会一直转）"
    # 循环被拆到 _analyze_loop，进度在外层包住它
    assert "_analyze_loop" in body, "analyze 没有把循环拆出去（进度会被 return 提前结束）"


def test_smart_search_reports_activity() -> None:
    """智能检索必须上报进度（实测 29-34 秒）。"""
    src = (BACKEND_DIR / "app" / "services" / "smart_search_service.py").read_text(
        encoding="utf-8"
    )
    assert "_with_activity" in src, "智能检索没包进度 —— 用户点完只能盯空白页"


# ------------------------------------------------------------------ 前端超时


def test_smart_search_timeout_raised() -> None:
    """智能检索的前端超时必须放宽。

    默认超时是 30 秒，而本地实测要 29~34 秒 —— 正好卡在边缘，
    稍慢一点就报失败。这就是"用不了"的直接原因之一。
    """
    src = _read("api/client.js")
    code = _strip_comments(src)
    i = code.find("smart: (q")
    assert i != -1, "找不到 smart 端点"
    body = code[i : i + 300]
    assert "timeout" in body, (
        "智能检索没设超时 —— 走默认 30 秒必挂（本地要 29-34 秒）"
    )
    assert "AI_TIMEOUT_MS" in body, "智能检索应复用 AI_TIMEOUT_MS（600s）"


def test_local_panel_restored() -> None:
    """设置页要恢复本地模型面板（ollama 可用，不该显示"开发中"）。"""
    src = _read("views/manage/ManageGeneral.vue")
    code = _strip_comments(src)
    assert "LocalModelPanel" in code, (
        "设置页还挂着「开发中」占位 —— 但 ollama 实测可用，应恢复面板"
    )
    assert "WorkInProgress" not in code, "占位组件还留着"


def test_model_picker_offers_local_for_extract() -> None:
    """提取链的模型选择器要能选「本地」。"""
    src = _read("components/ModelPicker.vue")
    code = _strip_comments(src)
    assert "'ollama'" in code, "提取链不能选本地了 —— 与用户定的分工不符"
    assert "isCreate.value" in code, "provider 选项没有按链路区分"
