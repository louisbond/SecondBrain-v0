"""v73 第二批：刷新只读 + 手机点 chip 能开浮层。

隔离实例；用真实 click（不 dispatch mouseenter）验触屏路径。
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

HOME = make_isolated_home("sb_tbclick_")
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
        async with Browser(width=390, height=844) as b:
            await b.goto(base + "/", settle=5.0)
            await b.wait_for("!!document.querySelector('.gtb-chip')", 60)

            # 记录所有 /api/workbench/refresh 请求
            await b.eval("""(() => {
              window.__refreshCalls = 0
              const orig = window.fetch
              window.fetch = async (...args) => {
                const u = String(args[0]?.url || args[0] || '')
                if (u.includes('/api/workbench/refresh')) window.__refreshCalls++
                return orig(...args)
              }
            })()""")

            # 点刷新按钮
            await b.eval("""(() => {
              const btn = document.querySelector('.gtb-refresh')
              if (btn) btn.click()
            })()""")
            await asyncio.sleep(1.2)
            n = await b.eval("window.__refreshCalls")
            check("刷新不发 requeue 请求", n == 0, f"calls={n}")

            # 真点击 chip（不是 dispatchEvent mouseenter）
            url_before = await b.eval("location.pathname")
            chip = await b.eval("""(() => {
              const btn = document.querySelector('.gtb-chip')
              if (!btn) return ''
              btn.click()
              return (btn.innerText||'').trim()
            })()""")
            await asyncio.sleep(0.6)
            pop = await b.eval("""(() => ({
              pop: !!document.querySelector('.pop'),
              url: location.pathname
            }))()""")
            print("[点击芯片]", chip, pop)
            check("点 chip 打开浮层", pop["pop"], str(pop))
            check("点 chip 不跳页", pop["url"] == url_before,
                  f"{url_before} -> {pop['url']}")

            # 再点一次关闭
            await b.eval("""(() => document.querySelector('.gtb-chip')?.click())()""")
            await asyncio.sleep(0.5)
            closed = await b.eval("!document.querySelector('.pop')")
            check("再点一次关闭浮层", closed)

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
