"""本地模型排队闸门（v61）。

用户要求（2026-11-20）：「外接的大模型运行时，本地模型只能再排队，防止吃太多内存」。

背景：本机 16GB 内存，ollama 跑 Qwen3.5-9B Q4 要占 6–7GB；如果同一时刻
AI 总结（外接 API 那条链，虽然推理在云端，但本地还要做长文本预处理、
前端轮询、以及并发的标签建议/排版请求）与本地推理叠在一起，用户机器会
明显卡顿甚至触发 OOM。

策略：
1. **本地任务串行**：同一时刻只允许一个 ollama 推理，避免两个 9B 模型实例。
2. **本地让外接**：外接 API 任务在跑（进行中计数 > 0）时，本地任务先等待，
   直到外接任务全部结束再开始。反向不阻塞——外接推理在云端，等它没有收益。
3. 等待有总上限（默认 1800s）；v73 起超时抛 `LocalGateBusy` 而**不再放行**，
   否则两个 9B 并发会撑爆 16GB 内存。调用方据此给用户友好提示。

这个模块是纯线程同步工具，不依赖 FastAPI：LLM 调用都跑在线程池里
（`asyncio.to_thread`），所以用 threading 而不是 asyncio。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

_log = logging.getLogger("sb.local_gate")

#: 外接 API 任务进行中计数（并发可能大于 1）
_external_active = 0
#: 本地推理是否正在跑（0/1，串行）
_local_busy = False
#: 本地串行锁：保证同一时刻只有一个 ollama 推理
_local_lock = threading.Lock()
#: 保护上面两个状态的条件变量
_state = threading.Condition()
#: 至今累计排队时长（秒），用于诊断
_waited_seconds = 0.0


class LocalGateBusy(RuntimeError):
    """本地模型排队超时，拿不到串行锁。

    v73：以前超时只打 WARNING 仍放行，两个 9B 并发直接吃掉 12–14GB，
    16GB 机器会 OOM —— 正是这个闸门要防的事。现在抛异常让调用方
    转成「本地模型忙，请稍后重试」，绝不裸跑。
    """


def _reset_for_tests() -> None:
    """测试用：清空计数（不要在生产代码里调用）。"""
    global _external_active, _local_busy, _waited_seconds
    with _state:
        _external_active = 0
        _local_busy = False
        _waited_seconds = 0.0


def stats() -> dict[str, float | int | bool]:
    """当前排队状态（顶栏/设置页可以展示）。"""
    with _state:
        return {
            "external_active": _external_active,
            "local_busy": _local_busy,
            "waited_seconds": round(_waited_seconds, 1),
        }


def external_begin(label: str = "") -> None:
    """外接 API 任务开始：登记进行中。"""
    global _external_active
    with _state:
        _external_active += 1
        _state.notify_all()
    if label:
        _log.debug("外接任务开始：%s（同时进行 %d 个）", label, _external_active)


def external_end() -> None:
    """外接 API 任务结束：递减并唤醒排队中的本地任务。"""
    global _external_active
    with _state:
        _external_active = max(0, _external_active - 1)
        left = _external_active
        _state.notify_all()
    if left == 0:
        _log.debug("外接任务已全部结束，本地模型可以开始")


def _wait_external_idle(label: str, timeout: float) -> float:
    """等所有外接任务结束，返回等待秒数（超时也返回）。"""
    global _waited_seconds
    started = time.monotonic()
    with _state:
        if _external_active <= 0:
            return 0.0
        _log.info(
            "本地模型排队中：外接大模型正在运行（%d 个任务），%s 等它们跑完",
            _external_active,
            label or "本地任务",
        )
        deadline = started + max(1.0, timeout)
        while _external_active > 0:
            remain = deadline - time.monotonic()
            if remain <= 0:
                _log.warning("本地任务等待外接模型超过 %.0fs，强制放行：%s", timeout, label)
                break
            # 每 5s 醒一次，避免长等待期间无法响应新的外接任务
            _state.wait(min(5.0, remain))
    waited = time.monotonic() - started
    if waited >= 1.0:
        with _state:
            _waited_seconds += waited
        _log.info("本地模型排队结束：等了 %.1fs，开始执行 %s", waited, label or "本地任务")
    return waited


@contextmanager
def model_slot(provider: str, label: str = "", timeout: float = 1800.0) -> Iterator[float]:
    """占用一次模型调用名额。

    用法：
        with model_slot("ollama", label="排版") as waited:
            router.complete(...)

    本地（provider == "ollama"）：先等外接任务清空，再拿本地串行锁；
    外接（其他 provider）：只是把进行中计数 +1，不阻塞任何人。
    ``yield`` 出等待秒数（0 表示没排队）。
    """
    if provider != "ollama":
        external_begin(label)
        try:
            yield 0.0
        finally:
            external_end()
        return

    # v73：两段等待合并为一个总 deadline（原来各 1800s，总上限 3600s）
    deadline = time.monotonic() + max(1.0, timeout)
    waited = _wait_external_idle(label, max(0.0, deadline - time.monotonic()))
    remain = deadline - time.monotonic()
    acquired = _local_lock.acquire(timeout=max(0.0, remain)) if remain > 0 else False
    if not acquired:
        # 绝不裸跑：拿不到锁就失败，保护 16GB 机器不被两个 9B 撑爆
        raise LocalGateBusy(f"本地模型排队超时（{timeout:.0f}s）：{label or '未标注'}")
    try:
        yield waited
    finally:
        _local_lock.release()
