"""v71ar：前后端状态/计数/注释一致性契约。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT.parent / "frontend" / "src"


def test_ready_to_parse_can_go_extracting() -> None:
    from app.services.ingest_service import VALID_TRANSITIONS

    assert "extracting" in VALID_TRANSITIONS["ready_to_parse"]


def test_waiting_review_uses_review_queue_source() -> None:
    src = (ROOT / "app" / "services" / "workbench_service.py").read_text(encoding="utf-8")
    start = src.index("def _count_waiting_review(")
    end = src.index("\ndef ", start + 10)
    body = src[start:end]
    assert "return _count_reviewable(states)" in body, "待审阅必须与审阅区同源"


def test_frontend_stages_have_no_ai_processing_chip() -> None:
    src = (FE / "composables" / "taskStages.js").read_text(encoding="utf-8")
    assert "key: 'ai_processing'" not in src, "前端六组不应恢复常年 0 的加工中组"


def test_queue_view_shares_global_stages() -> None:
    """v73：QueueView 不能自己再维护一份分组副本（曾漂移成 7 组/"空闲"）。"""
    src = (FE / "views" / "QueueView.vue").read_text(encoding="utf-8")
    assert "STAGE_GROUPS" in src, "必须 import 全局分组"
    assert "const GROUPS = [" not in src, "本地 GROUPS 副本必须删掉"
    for stale in ("'ai_processing'", "'asr'", "空闲"):
        assert stale not in src, f"残留旧分组口径：{stale}"

    stages = (FE / "composables" / "taskStages.js").read_text(encoding="utf-8")
    assert stages.count("key: '") == 6, "全局分组必须是 6 组"
    assert "label: '等待'" in stages, "首组标签应是'等待'而非'空闲'"


def test_stale_comments_are_fixed() -> None:
    taxonomy = (FE / "api" / "taxonomy.js").read_text(encoding="utf-8")
    assert "只**返回" not in taxonomy, "tree() 与 list() 同形，旧注释已失效"
    client = (FE / "api" / "client.js").read_text(encoding="utf-8")
    assert "给足 180 秒" not in client, "超时实际是 AI_TIMEOUT_MS=600000"


def test_pending_stage_matches_reviewable_whitelist() -> None:
    """v73：待审阅 chip/浮层/队列页三处口径必须一致。

    原来 taskStages 的 pending.states 只有 extracted，而 chip 数字用
    后端 waiting_review（含 extract_failed），浮层用 REVIEWABLE ——
    点「查看全部 5 条」进队列页只剩 3 条，用户以为丢了数据。
    """
    stages = (FE / "composables" / "taskStages.js").read_text(encoding="utf-8")
    review = (FE / "composables" / "review" / "stages.js").read_text(encoding="utf-8")
    assert "states: REVIEWABLE" in stages, "待审阅分组没用统一白名单"
    assert "import { REVIEWABLE } from './review/stages'" in stages
    # REVIEWABLE 本身必须含两类，不能只靠导入名字对
    seg = review[review.index("export const REVIEWABLE") :]
    seg = seg[: seg.index("]")]
    assert "'extracted'" in seg and "'extract_failed'" in seg


def test_task_pop_registers_focus_intent() -> None:
    """v73：任务条浮层点具体条目，必须登记 focus 意图（点 A 看到 B 的修复）。"""
    pop = (FE / "components" / "TaskGroupPop.vue").read_text(encoding="utf-8")
    i = pop.index("function openItem(it)")
    body = pop[i : pop.index("\n}", i) + 2]
    assert "requestFocusItem(it.id)" in body, "点条目没登记选中意图"
    assert "path: '/queue'" in body, "队列页定位不能丢"
    assert "import { requestFocusItem }" in pop


def test_files_page_has_visible_entrypoint() -> None:
    """v73：/files 不能再只靠隐藏 chip 进入。"""
    tree = (FE / "components" / "FileTreeFourLayers.vue").read_text(encoding="utf-8")
    assert "文件管理 ↗" in tree, "整合区文件树没有常驻文件管理入口"
    assert "router.push('/files')" in tree
    # 原来的隐藏入口保留（多个入口不冲突）
    chip = (FE / "components" / "UncategorizedChip.vue").read_text(encoding="utf-8")
    assert "router.push('/files')" in chip
