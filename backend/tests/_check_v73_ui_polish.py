"""v73 遗留项 #19/#21：创作要求栏不被压扁 + 任务条最多 4 组。

隔离实例，只读界面；不写真实库。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

import _check_v67_ui as m  # noqa: E402
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_uipolish_")
m.REAL_HOME = HOME


async def main() -> int:
    port = m.free_port()
    proc = m.start_server(port)
    base = f"http://127.0.0.1:{port}"
    passed: list[str] = []
    failed: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        (passed if cond else failed).append(label)
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))

    try:
        async with Browser(width=1440, height=900) as b:
            for width in (900, 720, 390):
                await b.send("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": 900, "deviceScaleFactor": 1, "mobile": False
                })
                await b.goto(f"{base}/process", settle=4.0)
                await b.wait_for("!!document.querySelector('.create-req')", 40)
                await asyncio.sleep(1.0)
                d = await b.eval("""(() => {
                  const box = document.querySelector('.create-req')
                  const sels = [...box.querySelectorAll('.ps, select')]
                  const run = document.querySelector('.parse-run')
                  return {
                    boxW: Math.round(box.getBoundingClientRect().width),
                    scrollW: box.scrollWidth,
                    clientW: box.clientWidth,
                    selW: sels.map(e => Math.round(e.getBoundingClientRect().width)),
                    runW: run ? Math.round(run.getBoundingClientRect().width) : -1,
                    overflow: document.documentElement.scrollWidth > innerWidth + 2
                  }
                })()""")
                print(f"[{width}px]", d)
                check(f"{width}px 创作要求栏不裁切", d["scrollW"] <= d["clientW"] + 2,
                      f"scroll={d['scrollW']} client={d['clientW']}")
                check(f"{width}px 控件宽度达标", all(w >= 80 for w in d["selW"]),
                      f"selW={d['selW']}")
                check(f"{width}px 无横向溢出", not d["overflow"])

            # 任务条最多 4 组（全 0 时也截 4）
            await b.send("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False
            })
            await b.goto(base + "/", settle=4.0)
            await b.wait_for("!!document.querySelector('.gtb-chips')", 40)
            bar = await b.eval("""(() => {
              const chips = [...document.querySelectorAll('.gtb-chip')]
              return { count: chips.length, labels: chips.map(e => e.textContent.trim()) }
            })()""")
            print("[任务条]", bar)
            check("任务条可见分组 ≤4", bar["count"] <= 4, f"count={bar['count']}")
            errs = b.page_errors + b.console_errors
            check("无页面错误", not errs, str(errs[:2])[:200])
    except Exception as exc:  # noqa: BLE001
        check("脚本执行无异常", False, f"{type(exc).__name__}: {exc}")
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()

    print(f"\n=== {len(passed)} 通过，{len(failed)} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
