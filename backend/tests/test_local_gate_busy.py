"""v73：本地模型排队超时必须失败，绝不能放行（OOM 保护）。

本机 16GB，两个 9B 并发会撑爆内存。以前拿不到锁只打 WARNING
仍 yield —— 这个测试钉住新行为。
"""
from __future__ import annotations

from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent


def test_busy_raises_and_does_not_enter_inference(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.providers.local_gate as gate

    released = []

    class FakeLock:
        def acquire(self, timeout=0) -> bool:
            return False

        def release(self) -> None:
            released.append(True)

    monkeypatch.setattr(gate, "_local_lock", FakeLock())
    monkeypatch.setattr(gate, "_wait_external_idle", lambda *_a, **_kw: 0.0)

    entered = False
    with pytest.raises(gate.LocalGateBusy, match="排队超时"), gate.model_slot("ollama", label="测试"):
        entered = True

    assert not entered, "拿不到锁绝不能进入推理"
    assert not released, "没拿到锁就不该 release"


def test_non_ollama_still_yields(monkeypatch: pytest.MonkeyPatch) -> None:
    """外接 API 不受本地锁影响（不能因为 OOM 保护把正常链路堵死）。"""
    import app.providers.local_gate as gate

    entered = False
    with gate.model_slot("openai_compat", label="测试API"):
        entered = True
    assert entered


def test_provider_error_marks_busy() -> None:
    """ProviderError 必须能标记 busy，供降级逻辑排除。"""
    from app.providers.ai_providers import ProviderError

    e = ProviderError("本地模型忙", busy=True)
    assert e.busy is True
    assert ProviderError("其它错误").busy is False
