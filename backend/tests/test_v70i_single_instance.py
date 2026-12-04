"""单实例锁与状态四分类的单元测试（v70i）。"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


# ---------------------------------------------------------------- 单实例锁
def test_single_instance_second_acquire_fails() -> None:
    """同一进程里拿两次不该都成功 —— 第二次代表"已经有实例在跑"。

    注意：Windows 命名互斥量是**进程级**的，同进程重复 CreateMutex 会
    返回 ERROR_ALREADY_EXISTS，所以这里能测出「第二次失败」。
    POSIX 用 flock 在**同一进程的两次 open** 上也算两个独立描述符，
    同样会失败（flock 按 fd 计，不按进程）。
    """
    from app.core.single_instance import SingleInstance

    a = SingleInstance("Global\\SecondBrain-Test-{uuid}")
    b = SingleInstance("Global\\SecondBrain-Test-{uuid}")
    try:
        assert a.acquire() is True, "第一次应该拿到锁"
        assert b.acquire() is False, "第二次不该拿到锁（已有实例）"
    finally:
        b.release()
        a.release()


def test_single_instance_release_allows_reacquire() -> None:
    """释放后能重新拿到 —— 否则退出一次就再也起不来。"""
    from app.core.single_instance import SingleInstance

    a = SingleInstance("Global\\SecondBrain-Test-release")
    assert a.acquire() is True
    a.release()
    b = SingleInstance("Global\\SecondBrain-Test-release")
    try:
        assert b.acquire() is True, "释放后应该可以再拿到"
    finally:
        b.release()


# ---------------------------------------------------------------- 状态四分类
def test_state_categories_follow_user_semantics() -> None:
    """用户 2026-11-23 定死的语义：

    等待=所有正在排队；进行中=所有正在进行中；
    已完成=进行中成功结束；失败=任意环节中断。

    所以 `extracted`（转写完成）必须是 done —— 用户原话
    「转写完成的应该和 AI 总结完成的一样放在【已完成】，而不是【等待】」。
    """
    from app.services.workbench_service import STAGE_MAP

    assert STAGE_MAP["queued"][2] == "wait", "queued 是排队 → 等待"
    assert STAGE_MAP["extracting"][2] == "run", "extracting 在跑 → 进行中"
    assert STAGE_MAP["extracted"][2] == "done", "转写完成 → 已完成（用户明确要求）"
    assert STAGE_MAP["raw_ready"][2] == "done"
    assert STAGE_MAP["pending_review"][2] == "done"
    assert STAGE_MAP["reviewed"][2] == "done"
    assert STAGE_MAP["extract_failed"][2] == "fail"
    assert STAGE_MAP["ai_failed"][2] == "fail"
