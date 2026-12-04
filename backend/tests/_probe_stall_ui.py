"""在**运行中的实例**上观察「卡住」UI（配合手工种的停滞数据）。

前置：已有一个实例跑在 --port 上，且库里有一条 `state=run` 但
`jobs.updated_at` 已 10+ 分钟没变的条目（种法见 _seed 段落注释）。

为什么要单独一个脚本而不是复用 _check_v71_stall_ui.py：
那个脚本自己起服务，而服务启动时 `_recover_stale()` 会把停滞 job
**自愈成失败态**（这是后端 v71 的正确行为），于是"卡住"这个场景
在自起服务里永远观测不到。要在**服务已经起来之后**再种数据。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_probe_stall_ui.py 7791
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from cdp_client import Browser, find_edge  # noqa: E402


def ok(label: str, cond: bool, detail: str = "") -> bool:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    return cond


async def check(base: str) -> list[bool]:
    r: list[bool] = []
    async with Browser() as b:
        await b.goto(f"{base}/workbench", settle=2.5)
        await b.wait_for("!!document.querySelector('.gtb')", 25)

        stall = await b.eval("!!document.querySelector('.gtb-stall')")
        stall_text = str(
            await b.eval("(document.querySelector('.gtb-stall')||{}).textContent||''")
        ).strip()
        retry_btn = await b.eval(
            "Array.from(document.querySelectorAll('.gtb-fix'))"
            ".some(e=>e.textContent.includes('重试'))"
        )
        kill_btn = await b.eval(
            "Array.from(document.querySelectorAll('.gtb-fix'))"
            ".some(e=>e.textContent.includes('清除'))"
        )
        pct = await b.eval(
            "(document.querySelector('.gtb-pct')||{}).textContent||''"
        )
        timer = await b.eval(
            "(document.querySelector('.gtb-timer')||{}).textContent||''"
        )
        print(f"任务条：进度={str(pct).strip()} 计时={str(timer).strip()}")
        print(f"       卡住提示={stall_text or '无'}")

        r.append(ok("卡住时出现「已 N 分钟没有进展」", stall and "没有进展" in stall_text, stall_text))
        r.append(ok("卡住时有「↻ 重试」出口", bool(retry_btn)))
        r.append(ok("卡住时有「✕ 清除」出口", bool(kill_btn)))
        r.append(ok("计时器仍在（区分「养了多久」与「多久没动」）", "⏱" in str(timer), str(timer).strip()))
        # 进度必须是这条自己的（0.451 → 45%），不能是队列平均值
        pct_val = str(pct).replace("%", "").strip()
        r.append(ok("进度显示该条目自己的百分比 45%", pct_val == "45", f"界面={pct_val}"))

        # 状态页同样要能看到
        await b.goto(f"{base}/status", settle=2.5)
        await b.wait_for("!!document.querySelector('.task-item')", 25)
        s_text = str(
            await b.eval("(document.querySelector('.stall-text')||{}).textContent||''")
        ).strip()
        s_retry = await b.eval(
            "Array.from(document.querySelectorAll('.task-item .btn'))"
            ".some(e=>e.textContent.includes('重试'))"
        )
        s_warn = await b.eval("!!document.querySelector('.stall-btn')")
        print(f"状态页：卡住提示={s_text or '无'}")
        r.append(ok("状态页也有卡住提示", "没有进展" in s_text, s_text))
        r.append(ok("状态页卡住行有「重试」按钮", bool(s_retry)))
        r.append(ok("该重试按钮用告警色（与失败态区分）", bool(s_warn)))

        await b.screenshot(str(BACKEND_DIR.parent / "_shot_v71_stall.png"))
        print(f"截图：{BACKEND_DIR.parent / '_shot_v71_stall.png'}")

        errs = [e for e in (b.console_errors or []) if "favicon" not in e.lower()]
        r.append(ok("无控制台错误", not errs, str(errs[:2])))
    return r


def main() -> int:
    port = sys.argv[1] if len(sys.argv) > 1 else "7791"
    find_edge()
    results = asyncio.run(check(f"http://127.0.0.1:{port}"))
    passed = sum(1 for x in results if x)
    print(f"\n=== {passed}/{len(results)} 通过 ===")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
