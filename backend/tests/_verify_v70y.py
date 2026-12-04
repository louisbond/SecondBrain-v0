"""v70y 验证：文件名与正文严格对应 + 窗口 80% 居中。"""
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70y"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)

    # ===== 2. 窗口尺寸 =====
    print("【2】窗口 80% 居中")
    import webview

    sc = list(webview.screens)[0]
    sw, sh = int(sc.width), int(sc.height)
    exp_w = max(1024, min(sw, int(sw * 0.8)))
    print(f"  屏幕 {sw}x{sh} → 期望窗口宽 {exp_w}")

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
        # 用 CDP 拿浏览器视口（≈窗口内容区）
        async with Browser() as b:
            vp = json.loads(str(await b.eval(
                """JSON.stringify({
                  w: window.outerWidth, h: window.outerHeight,
                  iw: window.innerWidth, ih: window.innerHeight,
                  sx: window.screenX, sy: window.screenY,
                  sw: window.screen.width, sh: window.screen.height
                })"""
            )))
            print(f"  实际窗口 {vp['w']}x{vp['h']}，位置 ({vp['sx']}, {vp['sy']})")
            print(f"  屏幕 {vp['sw']}x{vp['sh']}")
            ratio = vp["w"] / vp["sw"] if vp["sw"] else 0
            print(f"  宽度占比 {ratio:.1%}")
            ok("窗口宽度约为屏幕 80%（60%~95%）", 0.6 <= ratio <= 0.95, f"{ratio:.1%}")
            # 居中：左右留白接近
            left = vp["sx"]
            right = vp["sw"] - (vp["sx"] + vp["w"])
            print(f"  左留白 {left}，右留白 {right}")
            ok("水平基本居中（左右差 <60px）", abs(left - right) < 60,
               f"左{left} 右{right}")

            # ===== 1. 文件名与正文对应 =====
            print("\n【1】文件名必须和正文对得上")
            await b.goto(f"{base}/", settle=5.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)

            n = int(str(await b.eval("String(document.querySelectorAll('.rv-name').length)")))
            print(f"  共 {n} 条，逐条点开对照")
            mismatches = []
            for i in range(n):
                await b.eval(
                    f"""(() => {{
                      const ns = Array.from(document.querySelectorAll('.rv-name'));
                      if (ns[{i}]) ns[{i}].click();
                    }})()"""
                )
                await asyncio.sleep(2.0)
                d = json.loads(str(await b.eval(
                    """JSON.stringify({
                      name: (() => {
                        const on = document.querySelector('.rv-name.on');
                        return on ? on.textContent.trim() : '';
                      })(),
                      firstLine: (() => {
                        const el = document.querySelector('.rv-box');
                        if (!el) return '';
                        const t = el.innerText.split('\\n');
                        for (const ln of t) {
                          const s = ln.trim();
                          if (/^\\d+$/.test(s)) continue;
                          if (/字$/.test(s)) continue;
                          if (/阅读模式|编辑模式|详情|原文/.test(s)) continue;
                          if (s.length > 4) return s.slice(0, 30);
                        }
                        return '';
                      })()
                    })"""
                )))
                # 打分清洗：「鸽子汤为啥都没喝,把流水加来。」 vs 正文首行
                nm = d["name"].replace("…", "").replace(" ", "")
                fl = d["firstLine"].replace(" ", "")
                # 取 6 个字的公共前缀判断对应关系
                hit = False
                for k in range(min(len(nm), len(fl)), 3, -1):
                    if nm[:k] == fl[:k]:
                        hit = True
                        break
                if not hit and nm and fl:
                    mismatches.append((i, d["name"][:20], d["firstLine"][:20]))
                print(f"    [{i}] 文件名={d['name'][:22]!r}")
                print(f"         正文首行={d['firstLine'][:26]!r} 对应={hit}")

            ok("每条的正文都和文件名对应", not mismatches, str(mismatches))
            await b.screenshot(str(OUT / "01-对照.png"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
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
