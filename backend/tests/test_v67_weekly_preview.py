"""周报预览接口（v67）的端到端行为。

**用户原话**：「每周回顾的生成本周周报点击时前端会跳出一个窗口，
窗口里会显示本周的工作详情……并把上周入库 b/c 层的所有文件做个总结
（由本地大模型驱动）……还会在 b/c 层分别随机抽 3 到 5 个文件显示」。

这组用例打的是**接口约定**（形状 + 边界），不验证 AI 文案好不好 ——
文案取决于当次模型输出，断言它只会让测试变成随机失败。

重点三条：
1. `with_digest=0` 必须**秒回**且不跑模型（弹窗要能先出数字）；
2. `digest` 失败时接口仍 200，且给出可读原因（不能整页白屏）；
3. `samples` 的 B/C 结构、篇数范围、以及"空库不报错"。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
# harness 在 tests/ 里，和 collect_chain_test.py 同样的导入方式
sys.path.insert(0, "tests")

from harness import IsolatedServer  # noqa: E402


def call(
    method: str,
    path: str,
    port: int,
    body: dict[str, Any] | None = None,
    timeout: int = 90,
) -> tuple[int, Any]:
    """打隔离实例的接口，返回 (状态码, 解析后的 JSON)。

    不复用 `edge_case_test.call`：那个读全局 `BASE`（默认 7688），
    而这里每家隔离实例端口都不一样；import 它还会带入一堆模块级状态。
    """
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def test_weekly_preview_without_digest_is_fast() -> None:
    """with_digest=0：不跑模型，必须快速返回（本地模型要几十秒）。"""
    with IsolatedServer(with_vault_seed=True) as srv:
        started = time.time()
        status, res = call("GET", "/api/recap/weekly-preview?with_digest=0", srv.port)
        elapsed = time.time() - started

        assert status == 200, f"HTTP {status}: {res}"
        assert isinstance(res, dict), res
        # 不跑模型 → 5 秒足够（模型一次 20–60s，这条能区分开）
        assert elapsed < 5, f"with_digest=0 居然用了 {elapsed:.1f}s，说明还是跑了模型"
        assert res.get("digest") is None, "with_digest=0 不该带 digest"

        # 三块结构必须在
        assert "week" in res and "stats" in res and "samples" in res, res
        assert set(res["stats"]) >= {"collected", "reviewed", "created"}, res["stats"]
        samples = res["samples"]
        assert set(samples) >= {"b", "c", "b_total", "c_total"}, samples
        assert isinstance(samples["b"], list) and isinstance(samples["c"], list)


def test_weekly_preview_shape_is_stable() -> None:
    """字段名是前端契约，改名等于悄悄打坏弹窗。"""
    with IsolatedServer(with_vault_seed=True) as srv:
        status, res = call("GET", "/api/recap/weekly-preview?with_digest=0", srv.port)
        assert status == 200, f"HTTP {status}: {res}"

        for key in (
            "ok",
            "week",
            "week_label",
            "period",
            "prev_week",
            "prev_period",
            "stats",
            "samples",
            "generated_at",
        ):
            assert key in res, f"缺少字段 {key}：{sorted(res)}"

        # period / prev_period 都是 [起, 止] 两个日期串
        for key in ("period", "prev_period"):
            assert isinstance(res[key], list) and len(res[key]) == 2, res[key]


def test_weekly_preview_empty_vault_does_not_crash() -> None:
    """空库也必须 200：新装用户点周报不能看到 500。"""
    with IsolatedServer(with_vault_seed=False) as srv:
        status, res = call("GET", "/api/recap/weekly-preview?with_digest=0", srv.port)
        assert status == 200, f"空库返回 HTTP {status}: {res}"
        assert res["samples"]["b"] == [] and res["samples"]["c"] == [], res["samples"]
        assert res["stats"]["collected"] == 0, res["stats"]


def test_weekly_digest_endpoint_returns_explained_failure_or_text() -> None:
    """AI 总结：要么有文字，要么有**能读懂的原因**，不能空手而归。

    隔离实例里 ollama 可能没跑（CI 常见），所以这里不断言成功，
    只断言"失败也要说人话"。
    """
    with IsolatedServer(with_vault_seed=True) as srv:
        status, res = call("POST", "/api/recap/weekly-digest", srv.port)
        assert status == 200, f"HTTP {status}: {res}"
        assert isinstance(res, dict), res
        assert "ok" in res and "text" in res, res
        if not res.get("ok"):
            assert res.get("error"), f"失败却没给原因：{res}"


def test_weekly_report_still_writes_file() -> None:
    """原来的 POST /weekly（写 D 层文件）不能因为加了预览就坏掉。"""
    with IsolatedServer(with_vault_seed=True) as srv:
        status, res = call("POST", "/api/recap/weekly", srv.port)
        assert status == 200, f"HTTP {status}: {res}"
        assert res.get("ok") is True, res
        assert res.get("path"), res
        path = Path(str(res["path"]))
        assert path.exists(), f"周报文件没有真的写出来：{path}"
        # 报告必须在 D 层
        assert "_reports" in path.as_posix(), path
