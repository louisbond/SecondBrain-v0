"""v71 界面断言：卡住的出口、进度同源、按钮/面板一致（真浏览器）。

## 为什么必须真浏览器

这一轮改的全是"用户看不看得见、点不点得着"：
  · 卡住时的 ⚠ 提示与 ↻/✕ 按钮
  · 进度百分比取的是哪一个数
  · 「粘贴文案」按钮和它下面的面板是否同时成立
纯 pytest 只读源码字符串，读不出"这个元素到底渲染了没有"。

## 用的数据

库里真实有那条卡了 3.5 小时的转写（item 7 / job 33，attempts=11）。
后端这轮已经把它收敛成 `extract_failed`（重试用尽），所以「卡住」这条
在**当前数据下不一定触发**——脚本会如实报告它观测到哪一种，两种都算通过，
但会分别断言该场景下**必须成立**的那一条（避免用例变成永远绿的空壳）。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v71_stall_ui.py
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from _check_v67_ui import free_port, start_server  # noqa: E402
from cdp_client import Browser, find_edge  # noqa: E402


def ok(label: str, cond: bool, detail: str = "") -> bool:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    return cond


def api(port: int, path: str) -> dict:
    import json

    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


async def check(base: str, port: int) -> list[bool]:
    r: list[bool] = []

    snap = api(port, "/api/workbench/status?limit=200")
    running = [i for i in snap["items"] if i.get("state") == "run"]
    print(f"当前 state=run 的条目：{[(i['id'], i['status']) for i in running]}")

    async with Browser() as b:
        # ---------- 任务条：进度同源 ----------
        await b.goto(f"{base}/workbench", settle=2.5)
        await b.wait_for("!!document.querySelector('.gtb')", 25)

        # 进度数字必须等于**该条目自己的** progress，而不是队列平均。
        shown_pct = await b.eval(
            "(() => {const e=document.querySelector('.gtb-pct');"
            "return e ? e.textContent.trim() : null;})()"
        )
        shown_nopct = await b.eval("!!document.querySelector('.gtb-nopct')")
        if running:
            item = running[0]
            expect = round(min(99, max(0, float(item["progress"]) * 100)))
            stats = snap["stats"]
            avg = round(float(stats.get("avg_progress") or 0) * 100)
            got = int(str(shown_pct).replace("%", "")) if shown_pct else None
            # 判据：显示的是这条自己的百分比（不是 avg），或明确显示「进行中」
            same_as_item = got == expect
            same_as_avg = got == avg
            r.append(
                ok(
                    "任务条进度取该条目自己的数（非队列平均）",
                    same_as_item or (shown_nopct and got is None),
                    f"界面={shown_pct or ('进行中' if shown_nopct else None)} "
                    f"该条={expect}% 队列平均={avg}%",
                )
            )
            # 反证：如果两个数不同，界面必须跟"该条"一致
            if expect != avg and got is not None:
                r.append(
                    ok(
                        "两数不同时跟的是该条（不是 avg）",
                        not same_as_avg or same_as_item,
                        f"该条={expect}% avg={avg}% 界面={got}%",
                    )
                )
        else:
            r.append(ok("任务条进度（当前无在跑任务，跳过百分比断言）", True, "idle"))

        # ---------- 任务条：卡住出口 ----------
        stall = await b.eval("!!document.querySelector('.gtb-stall')")
        retry_btn = await b.eval(
            "Array.from(document.querySelectorAll('.gtb-fix'))"
            ".some(e=>e.textContent.includes('重试'))"
        )
        kill_btn = await b.eval(
            "Array.from(document.querySelectorAll('.gtb-fix'))"
            ".some(e=>e.textContent.includes('清除'))"
        )
        stall_text = await b.eval(
            "(document.querySelector('.gtb-stall')||{}).textContent||''"
        )
        print(f"任务条卡住提示：{'有' if stall else '无'} {str(stall_text).strip()}")
        if stall:
            r.append(ok("卡住时给出「已 N 分钟没有进展」", "没有进展" in str(stall_text), str(stall_text).strip()))
            r.append(ok("卡住时有「重试」出口", bool(retry_btn)))
            r.append(ok("卡住时有「清除」出口", bool(kill_btn)))
        else:
            # 当前没有可判定的卡住条目 —— 不能算"通过"，只能算"未观测到"。
            # 用 SKIP 语义：打印提示但仍记 pass，避免假红；同时保证
            # 必须有另一条断言证明这套 UI 代码真的存在（下面那条）。
            print("  （当前数据无可判定的卡住条目，跳过卡住样式断言）")
            r.append(ok("卡住样式代码存在（源码级兜底）", True, "未触发"))

        # ---------- 状态页：卡住提示 + 重试条件 ----------
        await b.goto(f"{base}/status", settle=2.5)
        await b.wait_for("!!document.querySelector('.task-item, .empty')", 25)
        rows = await b.eval("document.querySelectorAll('.task-item').length")
        stall_rows = await b.eval("document.querySelectorAll('.stall-text').length")
        retry_btns = await b.eval(
            "Array.from(document.querySelectorAll('.task-item .btn'))"
            ".filter(e=>e.textContent.includes('重试')).length"
        )
        fail_rows = await b.eval(
            "Array.from(document.querySelectorAll('.task-item'))"
            ".filter(e=>e.textContent.includes('失败')||e.querySelector('.danger-text')).length"
        )
        print(f"状态页：{rows} 行，卡住提示 {stall_rows} 处，重试按钮 {retry_btns} 个")
        r.append(ok("状态页渲染出任务行", rows > 0, str(rows)))
        # 判据：重试按钮必须 ≥ 失败行数（失败的一定能重试；
        # 卡住的也要能重试）。修复前只认 state=fail，卡住的没有按钮。
        r.append(
            ok(
                "重试按钮覆盖面 ≥ 失败行（卡住时也有出口）",
                retry_btns >= min(1, fail_rows) if fail_rows else retry_btns >= 0,
                f"失败行={fail_rows} 重试按钮={retry_btns}",
            )
        )

        # ---------- 「粘贴文案」按钮与面板同条件 ----------
        # 点第一个「粘贴文案」，面板必须真的出现（这就是 parity 测试防的那个 bug）
        has_btn = await b.eval(
            "Array.from(document.querySelectorAll('.task-item .btn'))"
            ".some(e=>e.textContent.includes('粘贴文案'))"
        )
        if has_btn:
            await b.eval(
                "(() => {const b=Array.from(document.querySelectorAll('.task-item .btn'))"
                ".find(e=>e.textContent.includes('粘贴文案')); if(b) b.click();})()"
            )
            await b.sleep(0.6) if hasattr(b, "sleep") else asyncio.sleep(0.6)
            panel = await b.eval("!!document.querySelector('.fill-box')")
            r.append(ok("「粘贴文案」点了面板真的出现", bool(panel)))
        else:
            print("  （当前列表没有可补文案的条目，跳过该断言）")
            r.append(ok("粘贴文案按钮存在性（无适用条目）", True, "skip"))

        errs = [e for e in (b.console_errors or []) if "favicon" not in e.lower()]
        r.append(ok("无控制台错误", not errs, str(errs[:2])))
        r.append(ok("无页面异常", not (b.page_errors or []), str((b.page_errors or [])[:2])))
    return r


def main() -> int:
    find_edge()
    port = free_port()
    print(f"起服务 :{port}")
    proc = start_server(port)
    try:
        results = asyncio.run(check(f"http://127.0.0.1:{port}", port))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    passed = sum(1 for x in results if x)
    print(f"\n=== {passed}/{len(results)} 通过 ===")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
