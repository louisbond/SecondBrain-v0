"""「待审阅」计数必须与审阅区队列同源（v70ba，2026-11-27）。

## 用户两次报同一个现象

| 次数 | 任务栏 | 审阅区 | 原因 |
|---|---|---|---|
| 第一次（v70ay） | 1 待审阅 | 「还没有素材」 | 配置读错，库是空的 |
| 第二次（v70ba） | 8 待审阅 | 「3 篇」 | **两处计数算法不同** |

第二次是真 bug：

    # 任务栏
    "review": sum(1 for s in states if s["status"] == "extracted")
    # 审阅区
    statuses = _REVIEW_QUEUE_STATUSES   # 含 extracting / queued / *_failed

转写进行中时必然对不上：已转完的算进"待审阅"，而审阅区把**正在转的**
也列出来 —— 一个只数完成态、一个数全部。

现在 `_count_reviewable()` 直接复用 `_REVIEW_QUEUE_STATUSES`。
以后改白名单，两处自动一致。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def test_count_reviewable_matches_queue_whitelist() -> None:
    """计数集合必须**逐项等于**审阅队列的白名单。"""
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES
    from app.services.workbench_service import _count_reviewable

    # 每种状态各一条，计数应该等于白名单大小
    states = [{"status": s} for s in _REVIEW_QUEUE_STATUSES]
    assert _count_reviewable(states) == len(_REVIEW_QUEUE_STATUSES)


def test_count_reviewable_excludes_in_progress() -> None:
    """转写中/排队中**不算**待审阅 —— v71d 改了语义（用户 2026-11-28）。

    ## 这条断言以前是反的，改的原因是产品定义变了

    原断言（v70ba）要求「转写中必须算进待审阅」，理由是"审阅区会列出它，
    少数必然对不上"。那时审阅区确实把采集中/排队的也列出来。

    用户后来明确要求：「一般【采集中】完毕的任务再到【审阅】区和
    【待审阅】列表中显示比较好」—— 还没采完的没有内容可审。

    所以现在审阅区**不列**这两个状态，任务栏也**不数**它们，
    两边依然一致（一致性才是那条测试真正要守的东西）。
    采集中/排队的进度看任务栏「N 采集中」。
    """
    from app.services.workbench_service import _count_reviewable

    assert _count_reviewable([{"status": "extracting"}]) == 0, (
        "转写中被算进「待审阅」—— 但它还没采完，没有内容可审"
    )
    assert _count_reviewable([{"status": "queued"}]) == 0, (
        "排队中被算进「待审阅」—— 同上"
    )


def test_count_reviewable_excludes_reviewed_and_queued_after_approve() -> None:
    """已入库(reviewed) 不该算「待审阅」。"""
    from app.services.workbench_service import _count_reviewable

    assert _count_reviewable([{"status": "reviewed"}]) == 0


def test_count_reviewable_handles_empty() -> None:
    from app.services.workbench_service import _count_reviewable

    assert _count_reviewable([]) == 0


def test_count_reviewable_counts_all_queue_states_exactly() -> None:
    """混合状态：只数白名单里的那些。

    v71u（2026-11-30）调整：`pending_review` / `ai_failed` 不再计入 ——
    它们已在 A 层、属于加工区核准区（用户：「那核准区是干什么用的」）。
    """
    from app.services.workbench_service import _count_reviewable

    states = [
        {"status": "queued"},          # 不算（v71d：还没采完）
        {"status": "extracting"},      # 不算（v71d：还没采完）
        {"status": "extracted"},       # 算
        {"status": "pending_review"},  # 不算（v71u：已在 A 层，属核准区）
        {"status": "ai_failed"},       # 不算（v71u：已在 A 层，属核准区）
        {"status": "extract_failed"},  # 算
        {"status": "reviewed"},        # 不算
        {"status": "ai_processing"},   # 不算（还没到可审）
        {"status": ""},                # 不算
    ]
    assert _count_reviewable(states) == 2


def test_review_count_and_queue_agree_on_real_snapshot() -> None:
    """真跑一次 `status()`，`stats.review` 必须等于 `review-queue` 的条数。

    这条是端到端守：单测过不代表真实链路过（`states` 的构造、
    `by_status` 的口径、limit 切片都可能让它们分叉）。
    """
    from app.services.ingest_service import get_ingest_service
    from app.services.workbench_service import get_workbench_service

    queue = get_ingest_service().list_review_queue(limit=500)
    st = get_workbench_service().snapshot(limit=500)
    review = int((st.get("stats") or {}).get("review") or 0)
    assert review == len(queue), (
        f"任务栏「待审阅」{review} 条，审阅队列 {len(queue)} 条 —— 又对不上了"
    )
