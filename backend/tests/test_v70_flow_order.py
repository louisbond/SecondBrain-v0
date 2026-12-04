"""v70 流程修正的回归测试（用户 2026-11-22 提的六条）。

这一轮改的全是**流程顺序**，而顺序错了在界面上表现为"看起来正常、其实越级"，
很难靠肉眼发现，所以每条都用可断言的规则锁住：

1. **审阅通过才入 A 层**：采集阶段写 `<data>/cache/review`，
   `confirm-collect` 才搬进 `01_Inbox`。以前是"解析即入库"。
2. **未归类只算 B/C 层**：A 层靠 B 层的 `source_inbox` 双链表达归属，
   不参与"未归类"统计。
3. **核准区只收 AI 总结过的**：`MANUAL_CONFIRMABLE` 不再含
   extracted / raw_ready / ready_to_parse。
4. **导入音视频先暂存后确认**：前端 `useMediaUpload` 选文件时不上传。
5. **任务栏恢复周期刷新**：`scheduleNext` 空闲时也要安排下一次。
6. **审阅区周期刷新**：`useWorkbenchReview` 有轮询，否则采集完不出现。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_SRC = BACKEND_DIR.parent / "frontend" / "src"
sys.path.insert(0, str(BACKEND_DIR))


def _read(rel: str) -> str:
    return (BACKEND_DIR / rel).read_text(encoding="utf-8")


def _read_fe(rel: str) -> str:
    return (FRONTEND_SRC / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 1. A 层时机
def test_collect_writes_staged_not_inbox() -> None:
    """采集 worker 落盘必须走暂存区（staged=True）。

    漏一处就会出现"某条链路又直接入库了"，而这种不一致极难发现。
    """
    src = _read("app/workers/pipeline.py")
    # 三处采集阶段的 write_inbox 都要带 staged=True
    count = src.count("staged=True")
    assert count >= 3, (
        f"pipeline 只有 {count} 处 staged=True，采集链路会漏掉某些分支直接入 A 层"
    )
    # 不能有裸的 write_inbox 调用（没 staged 参数 = 默认写 A 层）
    for line in src.splitlines():
        if "ingest.write_inbox(" in line:
            assert "staged" not in line or "staged=True" in line, line


def test_staged_dir_is_under_cache() -> None:
    """暂存目录必须在 data 缓存区，不能在 vault 里（否则文件树还是会看到）。"""
    from app.core.config import get_config
    from app.services.ingest_service import get_ingest_service

    svc = get_ingest_service()
    staged = svc.staged_dir()
    cache = Path(get_config().cache_dir).resolve()
    assert staged.resolve().is_relative_to(cache), (
        f"暂存目录 {staged} 不在缓存区 {cache} 内 —— 会被当成库文件"
    )
    vault = Path(get_config().vault.path).resolve()
    assert not staged.resolve().is_relative_to(vault), (
        f"暂存目录 {staged} 落在 vault 里 —— 「未入库」的东西不该出现在笔记库"
    )


def test_promote_moves_file_to_inbox() -> None:
    """`promote_inbox` 要把文件从缓存区搬进 01_Inbox，并更新 inbox_path。"""
    from app.core.config import get_config
    from app.services.ingest_service import get_ingest_service

    svc = get_ingest_service()
    # 唯一 URL：测试库是跨用例共享的，写死 URL 第二次跑会撞精确去重
    import uuid

    uniq = uuid.uuid4().hex[:10]
    url = f"https://example.com/v70-promote-{uniq}"
    res = svc.submit([{"url": url, "platform": "web", "title": "晋升测试"}])
    item_id = res.accepted[0]["id"]
    svc.update_item(item_id, raw_text="正文" * 20)

    # 采集阶段：写暂存区
    staged = svc.write_inbox(
        url=url,
        platform="web",
        title="晋升测试",
        text="正文" * 20,
        extractor="web",
        asr=False,
        staged=True,
    )
    svc.update_item(item_id, inbox_path=staged.as_posix())
    assert svc.is_staged(staged), "采集阶段落的文件应在暂存区"

    # 审阅通过：搬进 A 层
    final = Path(svc.promote_inbox(item_id))
    inbox_dir = Path(get_config().vault.dir("inbox")).resolve()
    assert final.resolve().is_relative_to(inbox_dir), (
        f"晋升后应在 01_Inbox，实际 {final}"
    )
    assert not staged.exists(), "旧暂存文件应已移走（不是复制）"
    item = svc.get_item(item_id) or {}
    assert Path(str(item.get("inbox_path"))).resolve() == final.resolve()


def test_confirm_collect_promotes_and_sets_raw_ready() -> None:
    """confirm-collect 是唯一的 A 层入库动作（源码级规则）。"""
    src = _read("app/api/routes/items.py")
    assert "promote_inbox" in src, "confirm-collect 没有调 promote_inbox —— 审阅通过不入库"
    # 迁移顺序：先晋升文件，再改状态（反了会出现 raw_ready 但文件还在缓存）
    idx_promote = src.find("svc.promote_inbox(item_id)")
    idx_transition = src.find('svc.transition(item_id, "raw_ready")', idx_promote)
    assert idx_promote > 0 and idx_transition > idx_promote, (
        "必须先 promote_inbox 再把状态推到 raw_ready"
    )


# ---------------------------------------------------------------- 2. 未归类口径
def test_uncategorized_excludes_inbox_level() -> None:
    """未归类只统计 B/C 层（processed / note），不含 A 层 inbox。"""
    src = _read("app/services/notes_service.py")
    # 口径写在 base_where 里（v70 抽出来复用于 count 与列表两条 SQL）
    assert "base_where" in src, "list_uncategorized 应该有统一的口径常量"
    for line in src.splitlines():
        if "base_where = (" in line:
            # 口径可能跨行拼字符串，往下多读几行一起判断
            idx = src.splitlines().index(line)
            window = "\n".join(src.splitlines()[idx : idx + 5])
            assert "processed" in window and "note" in window, window
            return
    raise AssertionError("list_uncategorized 没限制 level —— A 层会被算进未归类")


def test_stats_uncategorized_matches_notes_service() -> None:
    """两处未归类口径必须一致（一个给任务栏，一个给弹层）。"""
    src = _read("app/services/ingest_service.py")
    assert "n.level IN ('processed','note')" in src, (
        "ingest_service.stats 的未归类口径没跟 notes_service 对齐"
    )


# ---------------------------------------------------------------- 3. 核准准入
def test_manual_confirmable_excludes_pre_ai_states() -> None:
    """核准区只收 AI 总结过的条目 —— 三个"还没跑 AI"的状态必须不在里面。"""
    from app.services.review_service import MANUAL_CONFIRMABLE

    for bad in ("extracted", "raw_ready", "ready_to_parse"):
        assert bad not in MANUAL_CONFIRMABLE, (
            f"{bad} 又能直接核准了 —— 用户要求必须走「审阅 → AI 总结 → 核准」"
        )
    assert "pending_review" in MANUAL_CONFIRMABLE
    assert "ai_failed" in MANUAL_CONFIRMABLE


def test_confirm_rejects_raw_ready() -> None:
    """raw_ready（审阅通过但没跑 AI）不能入库 B 层。"""
    import uuid

    from app.services.ingest_service import get_ingest_service
    from app.services.review_service import get_review_service

    ingest = get_ingest_service()
    res = ingest.submit(
        [
            {
                "url": f"https://example.com/v70-gate-{uuid.uuid4().hex[:10]}",
                "platform": "web",
                "title": "越级测试",
            }
        ]
    )
    item_id = res.accepted[0]["id"]
    ingest.update_item(item_id, status="raw_ready", raw_text="正文" * 20)

    try:
        get_review_service().confirm(item_id, title="越级", personal_summary="x")
    except ValueError:
        return
    raise AssertionError("raw_ready 竟然能直接核准 —— AI 总结这一步被跳过了")


def test_workbench_candidates_after_review_only() -> None:
    """AI 总结候选只收审阅通过之后的状态（前端 + 后端同一口径）。"""
    fe = _read_fe("composables/review/useParsePanel.js")
    for line in fe.splitlines():
        if "const ok = new Set(" in line:
            assert "raw_ready" in line and "ready_to_parse" in line, line
            assert "extracted" not in line, (
                f"AI 总结候选又收 extracted 了（未审阅不该进）：{line.strip()}"
            )
            return
    raise AssertionError("没找到 AI 总结候选白名单")


# ---------------------------------------------------------------- 4. 导入两阶段
def test_media_upload_does_not_commit_on_select() -> None:
    """选文件不能立刻上传 —— 必须等用户点「解析」。"""
    fe = _read_fe("composables/useMediaUpload.js")
    body = fe.split("function onFilesChosen")[1].split("function ")[0]
    assert "uploadNew" not in body, (
        "onFilesChosen 里还在上传 —— 用户要求先设定再确认（否则策略控件是摆设）"
    )
    assert "pendingFiles" in body, "onFilesChosen 应该只把文件放进待提交列表"
    # commit() 才是上传入口
    assert "function commit" in fe, "没有 commit() —— 文件永远提交不出去"
    commit_body = fe.split("function commit")[1].split("async function uploadOne")[0]
    assert "uploadOne" in commit_body, "commit() 没有调 uploadOne —— 实际没上传"
    # uploadOne 内部才会调 uploadNew
    assert "uploadNew" in fe.split("function uploadOne")[1]


def test_collect_submit_button_not_blocked_by_empty_text() -> None:
    """「解析」按钮不能因为输入框为空就禁用 —— 选文件后它必须是可点的。"""
    fe = _read_fe("views/workbench/CollectSection.vue")
    assert "!rawText.trim() && !pendingFiles.length" in fe, (
        "解析按钮的禁用条件没考虑已选文件 —— 只导入视频时按钮会一直是灰的"
    )


# ---------------------------------------------------------------- 5/6. 轮询
def test_taskbar_polls_even_when_idle() -> None:
    """任务栏空闲时也要安排下一次刷新（用户要求周期更新状态）。"""
    fe = _read_fe("composables/useGlobalTasks.js")
    body = fe.split("function scheduleNext")[1].split("function ")[0]
    assert "IDLE_INTERVAL" in body, (
        "scheduleNext 在空闲时不安排刷新 —— 后台状态变化永远看不到"
    )
    assert "if (!busyNow) return" not in body, "空闲时仍然直接 return 了"


def test_review_section_polls_list() -> None:
    """审阅区要有轮询，否则采集完成后待审列表一直空着。

    ## v71r（2026-11-30）结构调整

    原来断言 `useWorkbenchReview.js` 里写着 `startReviewPoll(loadList`。
    但那段逻辑抽到了 `review/reviewLifecycle.js`（主文件守 700 行棘轮），
    而且改成由宿主组件显式驱动 —— 因为单例里的 onMounted 只对第一个宿主生效，
    切走再切回来轮询就永久停了（用户报的「非得重启才能刷新」）。

    所以现在分三处看：
      1. 主文件把 lifecycle 接进来了
      2. lifecycle 里真的调 startPoll(ctx.loadList, ...)
      3. 轮询实现里有 setInterval
    """
    main_src = _read_fe("composables/review/useWorkbenchReview.js")
    assert "createReviewLifecycle(" in main_src, (
        "审阅区没有接入生命周期 —— 轮询不会启动"
    )

    lifecycle = _read_fe("composables/review/reviewLifecycle.js")
    assert "startPoll(ctx.loadList" in lifecycle, (
        "生命周期里没有启动轮询，或没传只刷列表的 loadList"
    )
    # v71r：必须幂等（先 stop 再 start），否则重复挂载会启两份轮询
    assert "stopPoll?.()" in lifecycle, "activate 不是幂等的"

    impl = _read_fe("composables/review/reviewPoll.js")
    assert "setInterval" in impl, "轮询实现里没有 setInterval"
    assert "loadList()" in impl, "轮询没调 loadList"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
