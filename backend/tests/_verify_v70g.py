"""验证 v70g：失败条目出现在审阅区 + 首次不误弹「采集完成」。"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402

DEPLOY = Path("D:/AllDocument666/Systems666/SecondBrain")
PORT = 7688
OUT = BACKEND_DIR.parent / "docs" / "shots-v70g"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    base = f"http://127.0.0.1:{PORT}"
    for _ in range(100):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    else:
        print("服务没起来")
        return 1

    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 45)

            print("\n【1】打开程序时不该弹「采集完成」")
            toasts = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.toast'))
                   .map(t=>t.textContent.trim()))"""
            )
            t_list = json.loads(str(toasts))
            ok("没有误弹采集完成", not any("采集完成" in t for t in t_list), str(t_list))
            ok("没有误弹转写完成", not any("转写完成" in t for t in t_list), str(t_list))

            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)

            print("\n【2】失败条目要出现在审阅区")
            probe = await b.eval(
                """JSON.stringify({
                  names: Array.from(document.querySelectorAll('.rv-name'))
                    .map(x=>x.textContent.trim()),
                  badge: (document.querySelector('.rv-meta .badge')||{}).textContent||'',
                  empty: (document.querySelector('.rtb-empty')||{}).textContent||'',
                  chips: Array.from(document.querySelectorAll('.gtb-cell'))
                    .filter(c=>/失败|待审阅/.test(c.textContent))
                    .map(c=>c.textContent.replace(/\\s+/g,'').trim())
                })"""
            )
            d = json.loads(str(probe))
            print("  胶囊:", d["names"][:6])
            print("  徽标:", d["badge"].strip())
            print("  空态:", d["empty"][:80])
            print("  任务栏:", d["chips"])
            ok("审阅区有 5 条", len(d["names"]) == 5, f"实际 {len(d['names'])}")
            ok(
                "失败状态可见（徽标或空态有说明）",
                "失败" in d["badge"] or "失败" in d["empty"],
                f"badge={d['badge']!r} empty={d['empty'][:60]!r}",
            )
            ok("任务栏失败数=4", any("4" in c and "失败" in c for c in d["chips"]), str(d["chips"]))
            await b.screenshot(str(OUT / "01-失败条目可见.png"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    if FAILS:
        print(f"✗ {len(FAILS)} 项失败：{FAILS}")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
