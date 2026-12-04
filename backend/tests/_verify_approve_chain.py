"""验证 v70af：审阅通过后按钮能连续前进，不会卡死。

修复前：通过第 1 条后按钮永久灰掉，剩下 9 条永远卡在 extracted。
本脚本用真实 EXE + 真实库验证：连续点 N 次，能否通过 N 条。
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70af"
FAILS: list[str] = []
PASSES: list[str] = []


def ok(name, cond, detail=""):
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    (PASSES if cond else FAILS).append(name)


def api(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=240) as r:
        return json.loads(r.read())


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    for _ in range(240):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=2):
                break
        except Exception:
            time.sleep(0.5)
    else:
        print("服务没起来")
        proc.terminate()
        return 1
    print("服务就绪")

    try:
        st0 = api("/api/collect/stats").get("by_status", {})
        before = st0.get("extracted", 0)
        print(f"\n审查前：extracted={before} 条")
        if before < 2:
            print("extracted 不足 2 条，无法验证。请先导入素材。")
            proc.terminate()
            return 1

        async with Browser() as b:
            await b.goto(f"http://127.0.0.1:{PORT}/", settle=10.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 120)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(8.0)
            await b.eval("(() => {const n=document.querySelector('.rv-name'); if(n) n.click()})()")
            await asyncio.sleep(5.0)

            approved = 0
            streak = 0
            for attempt in range(before + 3):
                r = str(await b.eval(
                    """(() => {
                      const btn = Array.from(document.querySelectorAll('button'))
                        .find(x => x.textContent.includes('审阅通过'));
                      if (!btn) return 'gone';
                      if (btn.disabled) return 'disabled';
                      btn.click();
                      return 'clicked';
                    })()"""
                ))
                print(f"    第 {attempt + 1} 次点击: {r}")
                if r != "clicked":
                    streak += 1
                    if streak >= 3:
                        break
                    await asyncio.sleep(3.0)
                    continue
                streak = 0
                # 等这一条处理完。
                # **注意**：点下去后按钮文案会变成「处理中…」，
                # 按"包含审阅通过"去找会找不到 —— 那不是按钮消失，
                # 是它正在忙。必须按"有没有处理中"来判，不能判 gone。
                s = "unknown"
                for _ in range(30):
                    await asyncio.sleep(1.5)
                    s = str(await b.eval(
                        """(() => {
                          const busy = Array.from(document.querySelectorAll('button'))
                            .some(x => /处理中|排版中|生成中/.test(x.textContent));
                          const btn = Array.from(document.querySelectorAll('button'))
                            .find(x => x.textContent.includes('审阅通过'));
                          if (busy) return 'busy';
                          if (!btn) return 'no-button';   // 列表真空了
                          return btn.disabled ? 'disabled' : 'ready';
                        })()"""
                    ))
                    if s in ("ready", "no-button", "disabled"):
                        break
                approved += 1
                print(f"    -> 已通过 {approved} 条，按钮={s}")
                if s == "no-button":
                    print("    列表已空，全部通过完毕")
                    break

            st1 = api("/api/collect/stats").get("by_status", {})
            after = st1.get("extracted", 0)
            moved = before - after
            print(f"\n通过 {approved} 次，extracted: {before} -> {after}（减少 {moved}）")
            print(f"状态分布: {st1}")
            ok("连续通过多次（按钮未卡死）", approved >= 2, f"只通过 {approved} 次")
            ok("extracted 数量确实减少", moved >= 2, f"只减少 {moved} 条")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()

    print()
    print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
    for f in FAILS:
        print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
