"""验证 v70i 五条修复。"""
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70i"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    base = f"http://127.0.0.1:{PORT}"
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    else:
        print("服务没起来")
        return 1

    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 50)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)

            # ---- 2. ASR 转写卡不再重复显示正文 ----
            print("\n【2】ASR 转写卡与正文框不再重复")
            probe = await b.eval(
                """JSON.stringify((() => {
                  const card = document.querySelector('.tcard');
                  const composer = document.querySelector('.rv-box');
                  return {
                    cardExists: !!card,
                    cardIsBar: card ? card.classList.contains('tcard--bar') : false,
                    // 卡片里不该再有正文预览（.tcard-peek / .tcard-peek-plain）
                    cardHasPreview: card
                      ? !!card.querySelector('.tcard-peek, .tcard-peek-plain') : false,
                    cardText: card ? (card.innerText || '').replace(/\\s+/g,' ').slice(0,60) : '',
                    hasComposer: !!composer
                  };
                })())"""
            )
            d = json.loads(str(probe))
            print("  卡片:", d)
            ok("没有正文预览了", not d["cardHasPreview"], str(d))
            ok("正文框还在（唯一的正文处）", d["hasComposer"], str(d))

            # ---- 3. 状态四分类 ----
            print("\n【3】状态四分类（转写完成归已完成）")
            await b.goto(f"{base}/status", settle=4.0)
            await asyncio.sleep(3.5)
            stats = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.stat'))
                   .map(s=>s.innerText.replace(/\\s+/g,' ').trim()))"""
            )
            st = json.loads(str(stats))
            print("  状态页:", st)
            # 找出「等待」和「已完成」的数字
            def num(label):
                for s in st:
                    if label in s:
                        dg = "".join(c for c in s.split(label)[0] if c.isdigit())
                        return int(dg) if dg else 0
                return -1
            waiting, done = num("等待"), num("已完成")
            print(f"  等待={waiting} 已完成={done}")
            ok("转写完成的不在「等待」里", waiting == 0, f"等待={waiting}")
            ok("转写完成的在「已完成」里", done >= 1, f"已完成={done}")

            # 点「等待」筛选，不该出现"转写完成"
            await b.eval(
                """(() => {const t=Array.from(document.querySelectorAll('.tabs button'))
                   .find(x=>x.textContent.trim()==='等待'); if(t) t.click()})()"""
            )
            await asyncio.sleep(1.5)
            waitRows = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.task-item'))
                   .map(x=>(x.innerText||'').replace(/\\s+/g,' ')))"""
            )
            wl = json.loads(str(waitRows))
            print("  「等待」筛选下的条目:", len(wl))
            ok(
                "「等待」里没有转写完成的",
                not any("转写完成" in x for x in wl),
                str(wl[:2]),
            )

            await b.screenshot(str(OUT / "01-状态四分类.png"))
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
