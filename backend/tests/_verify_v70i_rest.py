"""验证 v70i 的 ①单实例 ④文件数目 ⑤打开笔记 404。"""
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
    # ---- ① 单实例：连启两次，第二次必须立刻退出且不再起服务 ----
    print("\n【1】单实例锁")
    p1 = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    base = f"http://127.0.0.1:{PORT}"
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    else:
        print("第一个实例没起来")
        p1.terminate()
        return 1
    print("  第一个实例已就绪")

    # 第二个实例：应在几秒内自己退出（拿不到互斥量）
    t0 = time.time()
    p2 = subprocess.Popen(
        [str(DEPLOY / "SecondBrain.exe")],
        cwd=str(DEPLOY),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # 它可能弹一个 MessageBox 卡住，所以最多等 12 秒；超时就算"没退出"（也可能是弹窗等着）
    exited = False
    for _ in range(24):
        if p2.poll() is not None:
            exited = True
            break
        time.sleep(0.5)
    cost = time.time() - t0
    print(f"  第二个实例 {cost:.1f}s 内退出: {exited} (exit={p2.poll()})")
    ok("第二个实例没有常驻", exited, f"仍在运行，cost={cost:.1f}s")
    if not exited:
        p2.kill()

    # 服务仍然只有一个：再查一次健康检查
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=3):  # noqa: S310
            still_up = True
    except Exception:  # noqa: BLE001
        still_up = False
    ok("原实例仍正常服务", still_up)

    try:
        async with Browser() as b:
            # ---- ④ 文件数目 ----
            print("\n【4】文件数目口径")
            await b.goto(f"{base}/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 50)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)
            info = json.loads(
                str(
                    await b.eval(
                        """JSON.stringify((() => {
                          const chips = {};
                          document.querySelectorAll('.gtb-cell').forEach(c => {
                            const n = (c.querySelector('.gtb-num')||{}).textContent || '';
                            const l = (c.querySelector('.gtb-label')||{}).textContent || '';
                            if (l) chips[l] = parseInt(n) || 0;
                          });
                          const names = document.querySelectorAll('.rv-name').length;
                          const cntEl = document.querySelector('.rv-count, .review-count');
                          return {
                            chips,
                            reviewList: names,
                            cardCount: cntEl ? cntEl.textContent.trim() : ''
                          };
                        })())"""
                    )
                )
            )
            print("  任务栏:", info["chips"])
            print("  审阅区条数:", info["reviewList"])
            pend = info["chips"].get("待审阅", -1)
            ok("任务栏待审阅数 = 审阅区条数", pend == info["reviewList"],
               f"{pend} vs {info['reviewList']}")

            # ---- ⑤ 点任务行不再报「笔记不存在」 ----
            print("\n【5】状态页点击任务行")
            await b.goto(f"{base}/status", settle=4.0)
            await asyncio.sleep(3.0)
            await b.eval(
                """(() => {
                  const it = document.querySelector('.task-item .t-name, .task-item');
                  if (it) it.click();
                })()"""
            )
            await asyncio.sleep(3.0)
            toasts = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.toast'))
                   .map(t=>t.textContent.trim()))"""
            )
            tl = json.loads(str(toasts))
            url = await b.eval("location.hash || location.pathname")
            print("  跳转到:", url)
            print("  提示:", tl)
            ok("没有「笔记不存在」", not any("笔记不存在" in t for t in tl), str(tl))
    finally:
        p1.terminate()
        try:
            p1.wait(timeout=15)
        except Exception:  # noqa: BLE001
            p1.kill()

    print()
    if FAILS:
        print(f"✗ {len(FAILS)} 项失败：{FAILS}")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
