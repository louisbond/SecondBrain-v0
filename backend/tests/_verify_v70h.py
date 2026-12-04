"""验证 v70h：删除同步 + 任务栏单叉号 + 任务栏与全部任务口径一致。"""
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70h"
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
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)

            # ---- 1. 任务栏浮层：只有一个按钮（✕）----
            print("\n【1】任务栏浮层只留一个叉号")
            await b.eval(
                """(() => {const c=Array.from(document.querySelectorAll('.gtb-cell'))
                   .find(x=>x.textContent.includes('待审阅'));
                   if(c) c.dispatchEvent(new MouseEvent('mouseenter',{bubbles:true}))})()"""
            )
            await asyncio.sleep(1.5)
            btns = await b.eval(
                """JSON.stringify((() => {
                  const rows=Array.from(document.querySelectorAll('.pop-row'));
                  return rows.length ? Array.from(rows[0].querySelectorAll('.pop-btn'))
                    .map(x=>({t:x.textContent.trim(), title:(x.title||'').slice(0,20)})) : [];
                })())"""
            )
            bl = json.loads(str(btns))
            print("  行内按钮:", bl)
            ok("每行只有 1 个按钮", len(bl) == 1, str(bl))
            ok("按钮是 ✕", bl and bl[0]["t"] == "✕", str(bl))
            ok("title 说明是清除", bl and "清除" in bl[0]["title"], str(bl))

            # ---- 2. 删除同步：从任务栏删一条，审阅区立刻少一条 ----
            print("\n【2】任务栏删除后审阅区同步")
            before = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                   .map(x=>x.textContent.trim()))"""
            )
            bl_before = json.loads(str(before))
            print("  删除前审阅区:", len(bl_before), bl_before)

            # 找到「删除测试A」并点两次 ✕（第一次进确认态）
            target = "删除测试A"
            for _ in range(2):
                await b.eval(
                    f"""(() => {{
                      const rows=Array.from(document.querySelectorAll('.pop-row'));
                      const r=rows.find(x=>x.textContent.includes('{target}'));
                      if(r){{ const btn=r.querySelector('.pop-btn'); if(btn) btn.click(); }}
                    }})()"""
                )
                await asyncio.sleep(1.2)

            await asyncio.sleep(2.5)
            after = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                   .map(x=>x.textContent.trim()))"""
            )
            al = json.loads(str(after))
            print("  删除后审阅区:", len(al), al)
            ok(
                "审阅区少了一条（同步删除生效）",
                len(al) == len(bl_before) - 1,
                f"{len(bl_before)} → {len(al)}",
            )
            ok(f"「{target}」已从审阅区消失", target not in al, str(al))

            # ---- 3. 任务栏与全部任务口径一致 ----
            print("\n【3】任务栏 ↔ 全部任务 口径")
            # 浮层还开着，gtb-cell 的文本会混进浮层内容（"4待审阅待审阅5条…"），
            # 取数字前必须先移开鼠标让浮层收起
            await b.eval(
                """(() => {
                  document.body.dispatchEvent(new MouseEvent('mousemove',{bubbles:true}));
                  document.querySelectorAll('.pop').forEach(p=>p.remove());
                })()"""
            )
            await asyncio.sleep(1.0)
            chips = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.gtb-cell'))
                   .map(c => {
                     const n = (c.querySelector('.gtb-num')||{}).textContent || '';
                     const l = (c.querySelector('.gtb-label')||{}).textContent || '';
                     return (n + l).replace(/\\s+/g,'').trim();
                   }))"""
            )
            await b.goto(f"{base}/status", settle=3.5)
            await asyncio.sleep(3.0)
            stats = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.stat'))
                   .map(s=>s.innerText.replace(/\\s+/g,' ').trim()))"""
            )
            cl = json.loads(str(chips))
            st = json.loads(str(stats))
            print("  任务栏:", cl)
            print("  状态页:", st)

            def num_in(chip_list, label):
                for c in chip_list:
                    if label in c:
                        digits = "".join(ch for ch in c if ch.isdigit())
                        return int(digits) if digits else 0
                return -1

            for label in ("待审阅", "失败"):
                a = num_in(cl, label)
                bnum = num_in(st, label)
                ok(f"{label} 两处一致（任务栏 {a} / 状态页 {bnum}）", a == bnum, f"{a} vs {bnum}")

            await b.screenshot(str(OUT / "01-删除同步后.png"))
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
