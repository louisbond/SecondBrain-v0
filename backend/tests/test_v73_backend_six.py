"""v73：审查报告剩余六条后端真 bug 的回归测试。每条都能证伪。"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ---- 1. 开机自启工作目录 ----


def test_autostart_passes_working_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.autostart_service as mod

    captured: list[list[str]] = []
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod, "_run", lambda cmd: (captured.append(cmd), (0, "", ""))[1])

    mod.enable_autostart()
    assert captured, "没调用 schtasks"
    cmd = captured[0]
    assert "/WD" in cmd, "缺工作目录 —— 任务在 System32 启动必然 No module named app"
    wd = Path(cmd[cmd.index("/WD") + 1])
    assert wd.name == "backend", f"/WD 指错目录：{wd}"


# ---- 2. 删除笔记清 graph_edges ----
# 真正的行为测试在 test_v71aa_cascade_delete.py::test_delete_note_clears_graph_edges
# （那里有现成 fixture）；本文件只做静态守卫，避免两处重复建库。


def test_delete_note_cleans_graph_edges_in_code() -> None:
    src = _src("app/services/notes_service.py")
    i = src.index("def delete_note(")
    end = src.index("\n    def ", i + 10)
    body = src[i:end]
    assert "DELETE FROM graph_edges" in body, "删笔记不清手动关系边"
    assert "relative_to(self._vault_root())" in body, "只清绝对形态，相对形态仍悬空"


# ---- 3. 单条 parse 状态机 ----


def test_single_parse_enters_ai_processing() -> None:
    src = _src("app/api/routes/workbench.py")
    i = src.index("async def parse_with_template(")
    end = src.index("\n@router", i + 10)
    body = src[i:end]
    assert "ai_activity.start(\n        \"AI 总结\"" in body, "测试定位错位置"
    at = body.index("ai_activity.start(")
    before = body[:at]
    assert "ingest.transition(req.item_id, \"ai_processing\")" in before, (
        "单条 parse 没切 ai_processing —— 任务栏「加工中」永远 0"
    )
    assert "_st in _PARSED_FROM" in before, "迁移没有白名单守卫"


# ---- 4. cancelled 死状态 ----


def test_cancelled_can_return_to_queue() -> None:
    from app.services.ingest_service import VALID_TRANSITIONS

    assert "queued" in VALID_TRANSITIONS.get("cancelled", set()), (
        "cancelled 仍是死状态 —— 老库条目无法恢复"
    )


# ---- 5. 启动日志用 logger 而非 print ----


def test_boot_logging_not_print() -> None:
    src = _src("app/main.py")
    assert 'logging.getLogger("sb.app")' in src
    for marker in (
        "启动自动刷新索引",
        "续跑 %s 条未完成的 AI 任务",
        "空索引，已自动扫描 vault",
        "启动刷新线程未启动",
        "端口 %s 被占用",
    ):
        i = src.index(marker)
        # 该行所在的语句必须是 _boot_logger，不能是 print
        line_start = src.rfind("\n", 0, i) + 1
        line_end = src.index("\n", i)
        line = src[line_start:line_end]
        assert "print(" not in line, f"启动日志仍是 print：{line}"
        assert "_boot_logger." in line, f"启动日志没走 logger：{line}"


# ---- 6. 周报失败不误标记 ----


def test_failed_weekly_not_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.workers import scheduler as sched_mod

    s = sched_mod.Scheduler()
    marked: list[int] = []
    failed = {"ok": False, "path": ""}

    class FakeRecap:
        def should_generate_weekly(self) -> bool:
            return True

        def weekly_report(self) -> dict:
            return failed

        def mark_weekly_generated(self) -> None:
            marked.append(1)

    monkeypatch.setattr("app.services.recap_service.get_recap_service", lambda: FakeRecap())
    monkeypatch.setattr(s, "_purge_trash", lambda: None)

    s._tick()
    assert marked == [], "失败却标记已生成 —— 当天再也不重试"

    # 成功分支仍要标记
    failed["ok"] = True
    s._tick()
    assert len(marked) == 1, "成功时反而没标记"
