"""ASR 并发：配置值 vs 实际生效值，必须让用户看得见（v71o，2026-11-30）。

## 原来的问题

用户把 `asr.concurrency` 配成 2，程序每次启动都打一条 WARNING：

    asr.concurrency=2 被夹到 1（当前是 CPU-only）。实测：CPU-only 上
    并行 2 条转写只有 1.08x 加速，却让内存从峰值 1.1GB 涨到约 2.2GB

实测一天刷了 **102 条**。两个问题：

1. **这不是错误** —— 夹值行为是正确的（并行只会更慢更吃内存），
   却按 WARNING 反复刷，把真问题全盖住了。
2. **用户仍然不知道自己配的值去了哪** —— 日志要主动去翻，
   设置页那个输入框照样能填 2、照样保存成功。

## 现在的行为

- WARNING 进程内**只打一次**
- `asr-models` 接口返回 `concurrency: {requested, effective, clamped, reason}`
  → 设置页可以显示"本机固定为 1（已填 2 未采纳）"并把输入框置灰
- `JobQueue` 上有三个明确语义的属性，不再让人从 `asr_workers` 猜

## 本文件钉住什么

1. 夹值仍然生效（行为不能因为改日志而变）
2. WARNING 只打一次（不是每次 new JobQueue 都刷）
3. 三个属性值正确（requested / effective / clamped）
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_FRONTEND = BACKEND_DIR.parent / "frontend"
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


@pytest.fixture()
def fresh_db():  # noqa: ANN201
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71o-conc-"))
    for sub in ("data", "vault", "data/cache/review"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        for mod_name, attr in (
            ("app.core.db", "_db"),
            ("app.workers.queue", "_queue"),
        ):
            try:
                mod = importlib.import_module(mod_name)
                if hasattr(mod, attr):
                    setattr(mod, attr, None)
            except Exception:  # noqa: BLE001
                pass
        config_mod.store.reload()

        from app.core.db import get_db

        yield get_db()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _make_queue_with_concurrency(value: int, gpu: bool = False):  # noqa: ANN202
    """造一个指定并发配置的 JobQueue（不改全局配置，直接改 cfg 属性）。"""
    from app.core.config import get_config
    from app.workers.queue import JobQueue

    cfg = get_config()
    old_conc = getattr(cfg.asr, "concurrency", 1)
    old_gpu = getattr(cfg.asr, "gpu", False)
    try:
        cfg.asr.concurrency = value  # type: ignore[attr-defined]
        cfg.asr.gpu = gpu  # type: ignore[attr-defined]
        return JobQueue()
    finally:
        cfg.asr.concurrency = old_conc  # type: ignore[attr-defined]
        cfg.asr.gpu = old_gpu  # type: ignore[attr-defined]


def test_clamp_still_works(fresh_db) -> None:  # noqa: ANN001
    """核心行为不能因为改日志而变：CPU-only 上配 2 → 实际 1。"""
    q = _make_queue_with_concurrency(2, gpu=False)
    assert q.asr_workers == 1, f"CPU-only 上应夹到 1，实际 {q.asr_workers}"
    q.stop()


def test_gpu_allows_two(fresh_db) -> None:  # noqa: ANN001
    """开启 GPU 时允许 2 —— 别夹过头。"""
    q = _make_queue_with_concurrency(2, gpu=True)
    assert q.asr_workers == 2, f"启用 GPU 却夹到了 {q.asr_workers}"
    q.stop()


def test_attributes_expose_requested_and_effective(fresh_db) -> None:  # noqa: ANN001
    """三个属性必须反映真实情况（设置页靠它们显示）。"""
    q = _make_queue_with_concurrency(2, gpu=False)
    assert q.asr_concurrency_requested == 2, "requested 不对"
    assert q.asr_concurrency_effective == 1, "effective 不对"
    assert q.asr_concurrency_clamped is True, "clamped 应为 True"
    q.stop()


def test_not_clamped_when_equal(fresh_db) -> None:  # noqa: ANN001
    """配 1 → 不夹，clamped 必须是 False（别误报"被限制"）。"""
    q = _make_queue_with_concurrency(1, gpu=False)
    assert q.asr_concurrency_clamped is False, "配 1 却说被夹了"
    q.stop()


def test_warning_only_once(fresh_db, caplog) -> None:  # noqa: ANN001
    """**核心**：夹值 WARNING 进程内只打一次。

    这条对应用户的实际痛点：一天 102 条同一条 WARNING 把真问题盖住。

    做法：重置模块哨兵，连造两个 JobQueue（都触发夹值），
    断言只出现一条日志。
    """
    import app.workers.queue as q_mod

    old = q_mod._CONCURRENCY_WARNED
    q_mod._CONCURRENCY_WARNED = False
    try:
        with caplog.at_level(logging.WARNING, logger="app.workers.queue"):
            q1 = _make_queue_with_concurrency(2, gpu=False)
            q2 = _make_queue_with_concurrency(2, gpu=False)
            q1.stop()
            q2.stop()

        hits = [r for r in caplog.records if "被夹到" in r.getMessage()]
        assert len(hits) == 1, (
            f"夹值 WARNING 打了 {len(hits)} 条 —— 应该只打一次，"
            f"否则又会把日志刷满"
        )
    finally:
        q_mod._CONCURRENCY_WARNED = old


def test_api_exposes_concurrency(fresh_db) -> None:  # noqa: ANN001
    """`/api/settings/asr-models` 必须带上 concurrency 信息（设置页要读）。"""
    import asyncio

    from app.api.routes.settings import get_asr_models

    out = asyncio.run(get_asr_models())
    assert "concurrency" in out, "接口没有 concurrency 字段 —— 设置页看不到实际并发"
    conc = out["concurrency"]
    assert conc is not None, "concurrency 为 None（队列没初始化？）"
    assert set(conc) >= {"requested", "effective", "clamped", "reason"}, (
        f"字段不全：{sorted(conc)}"
    )
    assert isinstance(conc["effective"], int)
    assert conc["effective"] >= 1


def test_frontend_renders_concurrency() -> None:
    """设置页必须真的把 `concurrency` 渲染出来（v71o）。

    ## 为什么需要这条

    后端把值暴露到接口了，但**前端没人读**的话，用户在界面上仍然什么都看不到——
    那"配置没生效"这个痛点就只解决了一半。这类"后端做了、前端没接"的
    半吊子改动在本项目出过不止一次（采集链路的三条分支就是典型）。

    只查结构性事实（读源码），不启浏览器 —— 与 `frontend_contract_test.py`
    同一套做法。

    破坏性验证：删掉 `AsrModelPicker.vue` 里读取 `d.concurrency` 那行 → 本用例红。
    """
    picker = (
        REPO_FRONTEND / "src" / "components" / "settings" / "AsrModelPicker.vue"
    )
    assert picker.is_file(), f"找不到 {picker}"
    src = picker.read_text(encoding="utf-8")

    assert "concurrency" in src, (
        "AsrModelPicker 完全没有读 concurrency —— "
        "用户看不到自己配的并发为什么没生效"
    )
    # 必须来自接口返回，不能自己瞎猜
    assert "d.concurrency" in src or "concurrency.value" in src, (
        "没有从 getAsrModels() 的返回里取 concurrency"
    )
    # 必须真的渲染到模板里（只存进 ref 不显示等于没做）
    template = src.split("</script>", 1)[-1]
    assert "concurrency" in template, "concurrency 只存在 script 里，模板没有渲染"
    # 提示里要带上"你配的值"，否则用户还是不知道自己的配置去哪了
    assert "requested" in template and "effective" in template, (
        "渲染时没同时显示「配置值」和「实际值」—— 用户看不出差异在哪"
    )
