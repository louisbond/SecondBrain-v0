"""v70c 的三处修正（用户 2026-11-23 第二次反馈）。

对应用户原话：

1. 「改了多少次了，【审阅】区域的文本框还是没有显示」
   「文件采集完了，审阅中根本显示不出任务标题和内容」
   —— 查完是两件事：正文其实有（转写 751 字），但
      · 采集当时还在 `extracting`，审阅区**只收 extracted** → 列表空白；
      · 标题是 32 位哈希（源文件名本身是哈希）→ 一排胶囊看不懂。

2. 「不是说多任务不是并行的吗，至少不是 5 个并行的吧，怎么没有任务在【空闲】排队」
   —— `extracting` 在 STAGE_MAP 里恒为 `run`，而 `item_state` 只认
      `job.state == 'running'` 算在跑。于是**排队等 ASR 的条目也画成进行中**，
      5 条全是「进行中」，永远没有「等待」。

3. 「[登录态 cookie] 的样式和全局不统一」→ 前端样式改动，见 CookiePanel.vue。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.title_hint import looks_like_hash, title_hint  # noqa: E402


# ---------------------------------------------------------------- 哈希判定
def test_looks_like_hash_recognizes_md5() -> None:
    assert looks_like_hash("3de65a1abd713232bf40d81caceccf94") is True


def test_looks_like_hash_recognizes_hash_with_extension() -> None:
    """用户库里就是这种：`<hash>.mp4`。"""
    assert looks_like_hash("3de65a1abd713232bf40d81caceccf94.mp4") is True
    assert looks_like_hash("deadbeef.mkv") is True


def test_looks_like_hash_keeps_human_titles() -> None:
    """真人起的名字一律不动 —— 宁可漏判，不可误改。"""
    for name in (
        "如何做鸽子汤",
        "Obsidian 入门教程",
        "v1.2 版本说明",
        "2026-11-23 会议记录",
        "报告",
    ):
        assert looks_like_hash(name) is False, name


def test_looks_like_hash_rejects_short_hex() -> None:
    """太短的十六进制不当哈希（`abc123` 可能是人写的编号）。"""
    assert looks_like_hash("abc123") is False


# ---------------------------------------------------------------- 标题兜底
def test_title_hint_keeps_readable_title() -> None:
    """标题本来可读就别动。"""
    assert title_hint("如何做鸽子汤", "正文随便写", "x.mp4") == "如何做鸽子汤"


def test_title_hint_uses_source_name_when_readable() -> None:
    """标题是哈希但原始文件名可读 → 用文件名。"""
    got = title_hint("3de65a1abd713232bf40d81caceccf94", "正文", "鸽子汤教程.mp4")
    assert got == "鸽子汤教程"


def test_title_hint_falls_back_to_first_body_line() -> None:
    """两边都是哈希 → 从正文摘第一句有意义的话。"""
    body = (
        "# 原始内容：3de65a1abd713232bf40d81caceccf94\n\n"
        "## 字幕/正文全文\n\n"
        "![[3de65a1abd713232bf40d81caceccf94.mp3]]\n\n"
        "鸽子汤为啥都没喝，把流水加来。客人走后，老板审查包箱。\n"
    )
    got = title_hint("3de65a1abd713232bf40d81caceccf94", body, "3de65a1abd.mp4")
    # 必须跳过 # 标题行与 ![[...]] 音频嵌入，拿到真正的内容句
    assert got.startswith("鸽子汤为啥都没喝")
    assert "![[ " not in got and "原始内容" not in got


def test_title_hint_never_returns_empty() -> None:
    """全空也不能给空串（界面会显示成一格空白）。"""
    assert title_hint("", "", "") == "（未命名）"


def test_title_hint_truncates_long_body_line() -> None:
    body = "这是一句非常非常长的话，" * 10
    got = title_hint("aabbccddeeff0011", body, "")
    assert len(got) <= 41  # 40 字 + 省略号
    assert got.endswith("…")


# ---------------------------------------------------------------- 排队状态
def test_pending_job_maps_to_wait_state() -> None:
    """排队等 ASR 的条目必须是 wait，不能是 run。

    这是用户第 2 条抱怨的根因：5 个视频导入，ASR 池只有 1 个 worker，
    另外 4 个 job 是 pending（排队），但界面把 5 条全画成「进行中」。
    """
    from app.services.workbench_service import WorkbenchService

    svc = WorkbenchService.__new__(WorkbenchService)  # 不连库
    svc.db = None  # type: ignore[assignment]

    item = {
        "id": 1,
        "title": "x",
        "status": "extracting",
        "asr": 0,
        "raw_text": "",
        "ai_summary": "",
    }
    # 猴补：模拟一个 pending 的 asr job
    svc._latest_job = lambda _i: {  # type: ignore[method-assign]
        "id": 1,
        "kind": "asr",
        "state": "pending",
        "progress": 0.0,
        "message": "",
        "updated_at": "",
        "created_at": "",
        "attempts": 0,
        "last_error": "",
    }
    st = svc.item_state(item)
    assert st["state"] == "wait", f"排队中应该是 wait，实际 {st['state']}"
    assert "等待" in st["stage"], f"阶段文案应说明在等，实际 {st['stage']}"
    # 排队时不该显示"已经跑了多久"
    assert st["elapsed_s"] is None


def test_running_job_maps_to_run_state() -> None:
    """真正在跑的那一条仍是 run。"""
    from app.services.workbench_service import WorkbenchService

    svc = WorkbenchService.__new__(WorkbenchService)
    svc.db = None  # type: ignore[assignment]
    item = {
        "id": 1,
        "title": "x",
        "status": "extracting",
        "asr": 0,
        "raw_text": "",
        "ai_summary": "",
    }
    svc._latest_job = lambda _i: {  # type: ignore[method-assign]
        "id": 1,
        "kind": "asr",
        "state": "running",
        "progress": 0.5,
        "message": "识别语音 27 段",
        "updated_at": "",
        "created_at": "",
        "attempts": 1,
        "last_error": "",
    }
    st = svc.item_state(item)
    assert st["state"] == "run"
    assert st["stage"] == "语音转写"

def test_title_hint_skips_transcribe_placeholder() -> None:
    """转写占位句不能被当成标题。

    v70d 实际翻车：哈希标题的条目 + 正文只有 `（等待本地视频转写）`，
    于是审阅区出现 4 个胶囊全写着这句话 —— 用户看到的还是"没有标题"。
    """
    body = "# 原始内容：abcdef0123456789\n\n## 字幕/正文全文\n\n（等待本地视频转写）"
    got = title_hint("abcdef0123456789abcdef0123456789", body, "abcdef0123456789.mp4")
    assert "等待本地视频转写" not in got, f"占位句被当成标题了：{got}"
    # 什么可读信息都没有 → 明说在转写，比显示哈希有用
    assert got.startswith("（转写中")
    # 必须带点区分信息，否则 4 条转写中的条目胶囊完全一样、分不清
    assert got != title_hint("1111222233334444", body, "1111222233334444.mp4")


def test_title_hint_still_works_after_transcribe_done() -> None:
    """转写完成后同一批数据要能拿到真标题（不能一直卡在"转写中"）。"""
    body = (
        "# 原始内容：abcdef0123456789\n\n## 字幕/正文全文\n\n"
        "（等待本地视频转写）\n\n鸽子汤为啥都没喝，把流水加来。"
    )
    got = title_hint("abcdef0123456789abcdef0123456789", body, "abcdef0123456789.mp4")
    assert got.startswith("鸽子汤为啥都没喝"), got

# ------------------------------------------------ 状态口径（v70f）
def test_extracted_is_done() -> None:
    """`extracted`（转写完成）必须归 done（已完成）。

    v70i（用户 2026-11-23 第三次强调，语义定死）：
    等待=所有正在排队，进行中=所有正在进行中，
    已完成=进行中成功结束后，失败=任意过程中断。

    原话：「转写完成的应该和 AI 总结完成的一样放在【已完成】，而不是【等待】」。
    它确实跑完了，"还要点审阅"是**业务待办**，不能让它在"等待"筛选里冒充排队任务。
    """
    from app.services.workbench_service import STAGE_MAP

    assert STAGE_MAP["extracted"][2] == "done", "extracted 是成功结束 → done"
    assert STAGE_MAP["raw_ready"][2] == "done"
    assert STAGE_MAP["reviewed"][2] == "done"
    # 真正的中断才是 fail
    assert STAGE_MAP["extract_failed"][2] == "fail"


def test_extracted_with_asr_is_done() -> None:
    """转写完的 extracted：文案带「待审阅」提醒，但 state 是 done。"""
    from app.services.workbench_service import WorkbenchService

    svc = WorkbenchService.__new__(WorkbenchService)
    svc.db = None  # type: ignore[assignment]
    svc._latest_job = lambda _i: None  # type: ignore[method-assign]
    st = svc.item_state(
        {
            "id": 1,
            "title": "x",
            "status": "extracted",
            "asr": 1,
            "raw_text": "正文",
            "ai_summary": "",
        }
    )
    assert st["state"] == "done", f"应归 done，实际 {st['state']}"
    assert "待审阅" in st["stage"], st["stage"]
    assert st["progress"] == 1.0


def test_title_hint_wording_follows_status() -> None:
    """失败的条目不能显示「转写中」—— 用户会以为还在跑。

    v70g 实测：4 条 extract_failed 的胶囊全叫「（转写中 0000）」，
    而它们其实早就失败了。
    """
    h = "deadbeef1234"
    body = "（等待本地视频转写）"
    assert "转写中" in title_hint(h, body, h + ".mp4", "extracting")
    assert "失败" in title_hint(h, body, h + ".mp4", "extract_failed")
    assert "失败" in title_hint(h, body, h + ".mp4", "ai_failed")
    # 不传状态时保持旧行为（转写中），避免调用方漏改就崩
    assert "转写中" in title_hint(h, body, h + ".mp4")

# ------------------------------------------------ 残留 job 不能改已完成条目的文案（v70h）
def test_extracted_with_pending_job_keeps_review_label() -> None:
    """`extracted` 挂着 pending 的 embed/layout 时，不能被写成「等待转写」。

    v70h 用户截图里的自相矛盾：统计栏「待审阅 4」，列表却写
    「（转写中 aeca）」+「等待转写」。那 4 条其实早就转写完、正等审阅，
    只是采集收尾排的 embed/layout job 还在队列里。
    """
    from app.services.workbench_service import WorkbenchService

    svc = WorkbenchService.__new__(WorkbenchService)
    svc.db = None  # type: ignore[assignment]
    svc._latest_job = lambda _i: {  # type: ignore[method-assign]
        "id": 1,
        "kind": "embed",
        "state": "pending",
        "progress": 0.0,
        "message": "",
        "updated_at": "",
        "created_at": "",
        "attempts": 0,
        "last_error": "",
    }
    st = svc.item_state(
        {
            "id": 1,
            "title": "x",
            "status": "extracted",
            "asr": 1,
            "raw_text": "正文",
            "ai_summary": "",
        }
    )
    assert "等待转写" not in st["stage"], f"文案被残留 job 覆盖了：{st['stage']}"
    assert "待审阅" in st["stage"], st["stage"]
    assert st["state"] == "wait"


def test_extracting_with_pending_job_is_wait() -> None:
    """真的还在采集的条目，排队时必须是「等待转写」。"""
    from app.services.workbench_service import WorkbenchService

    svc = WorkbenchService.__new__(WorkbenchService)
    svc.db = None  # type: ignore[assignment]
    svc._latest_job = lambda _i: {  # type: ignore[method-assign]
        "id": 1,
        "kind": "asr",
        "state": "pending",
        "progress": 0.0,
        "message": "",
        "updated_at": "",
        "created_at": "",
        "attempts": 0,
        "last_error": "",
    }
    st = svc.item_state(
        {
            "id": 1,
            "title": "x",
            "status": "extracting",
            "asr": 0,
            "raw_text": "",
            "ai_summary": "",
        }
    )
    assert st["state"] == "wait"
    assert "等待转写" in st["stage"], st["stage"]
