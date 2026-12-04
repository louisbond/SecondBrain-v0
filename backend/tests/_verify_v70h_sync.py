"""验证「删除同步」：在任务栏浮层删一条，审阅区必须立刻跟着少一条。

这个脚本只管一件事，把 UI 交互做扎实：
  1. 悬停「待审阅」分组打开浮层
  2. 读到浮层里第一条的名字
  3. 点 ✕ 两次（第一次进确认态，第二次执行）
  4. 立刻检查审阅区列表是否少了它
"""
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
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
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
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(4.0)

            before = json.loads(
                str(
                    await b.eval(
                        """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                           .map(x=>x.textContent.trim()))"""
                    )
                )
            )
            print("删除前审阅区:", len(before), "条")

            # 悬停待审阅分组
            opened = await b.eval(
                """(() => {
                  const cells=Array.from(document.querySelectorAll('.gtb-cell'));
                  const t=cells.find(c => (c.querySelector('.gtb-label')||{}).textContent === '待审阅');
                  if(!t) return 'no-cell';
                  t.dispatchEvent(new MouseEvent('mouseenter',{bubbles:true}));
                  return 'ok';
                })()"""
            )
            print("悬停:", opened)
            await asyncio.sleep(1.5)

            info = json.loads(
                str(
                    await b.eval(
                        """JSON.stringify((() => {
                          const rows=Array.from(document.querySelectorAll('.pop-row'));
                          return {
                            n: rows.length,
                            names: rows.map(r=>(r.querySelector('.pop-name')||{}).textContent||'').map(s=>s.trim()),
                            btns: rows.length ? rows[0].querySelectorAll('.pop-btn').length : 0
                          };
                        })())"""
                    )
                )
            )
            print("浮层:", info)
            ok("浮层打开了", info["n"] > 0, str(info))
            if info["n"] == 0:
                print("浮层没打开，后续跳过")
                return 1

            target = info["names"][0]
            print("将删除:", target)

            # 点两次（第一次进确认态）
            for i in range(2):
                await b.eval(
                    """(() => {
                      const r=document.querySelector('.pop-row');
                      const btn=r ? r.querySelector('.pop-btn') : null;
                      if(btn) btn.click();
                    })()"""
                )
                await asyncio.sleep(1.5)
                print(f"  第 {i+1} 次点击后，浮层行数:",
                      await b.eval("document.querySelectorAll('.pop-row').length"))

            await asyncio.sleep(3.0)
            after = json.loads(
                str(
                    await b.eval(
                        """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                           .map(x=>x.textContent.trim()))"""
                    )
                )
            )
            print("删除后审阅区:", len(after), "条")
            ok("审阅区少了一条", len(after) == len(before) - 1, f"{len(before)} → {len(after)}")
            ok("被删的那条已消失", target not in after, str(after[:3]))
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
    print("✓ 删除同步正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
