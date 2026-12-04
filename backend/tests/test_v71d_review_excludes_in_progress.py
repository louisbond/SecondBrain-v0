"""审阅区只放**采集完成**的素材（v71d，用户 2026-11-28）。

## 用户原话

「【解析】操作-等待-采集中-待审阅-【审阅通过】操作-待加工-【ai总结】操作
-待手核。一般【采集中】完毕的任务再到【审阅】区和【待审阅】列表中显示比较好」

## 为什么这是对的

`queued`（等待）和 `extracting`（采集中）**没有可审的内容**。把它们混进
待审列表有两个坏处：

1. 用户会以为"还没审过的也算待审"，分不清「在跑」和「等我动手」
2. 「审阅通过」按钮会对着空正文 —— 点了要么报错，要么把占位文案入库

它们的进度在任务栏「N 采集中」可见，不需要挤进审阅区。

## 三处白名单必须同步（这条测试就是那个"兜着"的东西）

  · 后端 `_REVIEW_QUEUE_STATUSES`
  · 前端 `stages.REVIEWABLE`（列表可见性）
  · 前端 `emptyDiag.REVIEW_QUEUE_STATES`（空态诊断的比对口径）

任何一处漏改，就会出现「任务栏 5 条、审阅区 3 条」那类上下对不上 ——
这个 bug 在本项目反复出现过至少三次。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

FRONTEND_SRC = BACKEND_DIR.parent / "frontend" / "src"


def test_in_progress_states_not_in_backend_whitelist() -> None:
    """`queued` / `extracting` 不在后端审阅白名单里。

    ## v71u（2026-11-30）调整

    用户：「你全放审阅区，那核准区是干什么用的」。

    `pending_review` / `ai_failed` 也移出了 —— 它们**已在 A 层、AI 已总结**，
    属于加工区核准区（核准 → 写 B 层）。审阅区只认「还没入 A 层」的：
    `extracted` 与 `extract_failed`。

    这条用例守的仍然是"别让状态静默消失"：`extract_failed` 必须在里面
    （失败素材最需要被看到），而越界的那两个必须在外面。
    """
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    assert "extracted" in _REVIEW_QUEUE_STATUSES
    assert "extract_failed" in _REVIEW_QUEUE_STATUSES, (
        "失败素材必须留在审阅区 —— 用户要能就地重试/补正文/删除"
    )
    for st in ("queued", "extracting"):
        assert st not in _REVIEW_QUEUE_STATUSES, (
            f"{st} 还没采完，不该进审阅区（v71d）"
        )
    # v71u：已在 A 层、属于核准区的状态，不能出现在审阅区
    for st in ("pending_review", "ai_failed"):
        assert st not in _REVIEW_QUEUE_STATUSES, (
            f"{st} 已经通过审阅、写进 A 层并跑过 AI —— 它属于加工区核准区（v71u）"
        )


def test_frontend_reviewable_matches_backend() -> None:
    """前端 `REVIEWABLE` 必须和后端白名单一致（单一事实来源）。

    v71u：判据收敛为**两侧都必须等于**「还没入 A 层」的两个状态。
    直接在两边取集合比对，而不是各自维护一份期望值 ——
    否则"期望值写错"和"实现写错"看起来一样。
    """
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    src = (FRONTEND_SRC / "composables/review/stages.js").read_text(encoding="utf-8")
    idx = src.index("export const REVIEWABLE = [")
    body = src[idx : src.index("]", idx)]

    # 前端数组项（只认被引号包住且后跟逗号/换行的，避免注释误命中）
    import re as _re

    fe = set(_re.findall(r"'([a-z_]+)'\s*[,\n]", body))
    be = set(_REVIEW_QUEUE_STATUSES)
    assert fe == be, (
        f"前端 REVIEWABLE {sorted(fe)} 与后端白名单 {sorted(be)} 不一致 —— "
        "两处各自维护同一概念必然分家（本项目已踩过多次）"
    )
    for st in ("queued", "extracting", "pending_review", "ai_failed"):
        assert st not in fe, f"REVIEWABLE 不该含 {st}"


def test_frontend_diag_states_match_backend() -> None:
    """前端空态诊断的比对口径也必须一致。

    ## v71o（2026-11-30）：这里原来查的是**数组字面量**

    ```python
    idx = src.index("export const REVIEW_QUEUE_STATES = [")
    ```

    现在 `emptyDiag.js` 改成从 `stages.js` 派生（`= REVIEWABLE`），
    不再有字面量数组 —— 于是这条 `index()` 直接 ValueError。

    这不是功能退化，恰恰相反：**物理上不可能再不一致**。
    所以判据改成"必须是派生，且不能出现被排除的状态"。
    完整的四方比对由 `test_v71o_status_single_source.py` 负责。
    """
    src = (FRONTEND_SRC / "composables/review/emptyDiag.js").read_text(encoding="utf-8")
    assert "REVIEW_QUEUE_STATES = REVIEWABLE" in src, (
        "emptyDiag.js 应该从 REVIEWABLE 派生，而不是自己维护一份数组"
    )
    assert "from './stages.js'" in src or 'from "./stages.js"' in src, (
        "没有从 stages.js 引入 REVIEWABLE"
    )
    # 被排除的状态不许在代码里硬编码出现（注释里提到不算）
    import re as _re

    code = _re.sub(r"/\*.*?\*/", "", src, flags=_re.S)
    code = _re.sub(r"//[^\n]*", "", code)
    for st in ("queued", "extracting"):
        assert f"'{st}'" not in code, f"emptyDiag.js 里又出现了 {st}"


def test_review_queue_and_stats_agree() -> None:
    """端到端：造 3 条不同状态，队列只返回采完的，任务栏数字跟着一致。

    这条是真正的守门员 —— 前面三条是源码级检查，这条跑真查询。
    少了它，"白名单改了但两个接口各算各的"仍然可能发生。
    """
    import importlib
    import os
    import tempfile

    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71d-"))
    for sub in ("data", "data/cache/review", "vault"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        for mod_name, attr in (
            ("app.core.db", "_db"),
            ("app.services.ingest_service", "_ingest"),
            ("app.services.workbench_service", "_wb"),
        ):
            try:
                mod = importlib.import_module(mod_name)
                if hasattr(mod, attr):
                    setattr(mod, attr, None)
            except Exception:  # noqa: BLE001
                pass
        config_mod.store.reload()

        from app.core.db import get_db
        from app.services.ingest_service import get_ingest_service
        from app.services.workbench_service import get_workbench_service

        db = get_db()
        svc_ingest = get_ingest_service()
        svc_wb = get_workbench_service()
        _run_case(db, svc_ingest, svc_wb)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _run_case(db, svc_ingest, svc_wb) -> None:  # noqa: ANN001
    for status, title in (
        ("queued", "排队中素材"),
        ("extracting", "采集中素材"),
        ("extracted", "已采集待审"),
    ):
        db.write(
            lambda c, s=status, t=title: c.execute(
                "INSERT INTO items(status,title,source_url,platform,raw_text,"
                "extractor,created_at) VALUES(?,?,?,?,?,?,?)",
                (s, t, f"u-{s}", "bilibili", "正文" if s != "queued" else "",
                 "x", "2026-11-28T00:00:00"),
            )
        )

    items = svc_ingest.list_review_queue(500)
    assert len(items) == 1, f"队列应只有 1 条（extracted），实际 {len(items)}"
    assert items[0]["status"] == "extracted"

    snap = svc_wb.snapshot(50)
    assert snap["stats"]["review"] == 1, (
        "任务栏「待审阅」应与队列同数 —— 否则又会出现上下对不上"
    )
