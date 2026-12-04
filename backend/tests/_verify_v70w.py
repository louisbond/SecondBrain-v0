"""v70w 验证：加载中不显示 0 字 + 短内容有提示。"""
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70w"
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
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(7.0)

            # 遍历每一条，检查正文框是否真的显示了内容
            print("\n【1】每条都要能显示正文（不能只显示 0 字）")
            n = int(str(await b.eval("String(document.querySelectorAll('.rv-name').length)")))
            print(f"  列表共 {n} 条")
            for i in range(n):
                await b.eval(
                    f"""(() => {{
                      const ns = Array.from(document.querySelectorAll('.rv-name'));
                      if (ns[{i}]) ns[{i}].click();
                    }})()"""
                )
                await asyncio.sleep(2.2)
                d = json.loads(str(await b.eval(
                    """JSON.stringify({
                      name: (() => {
                        const on = document.querySelector('.rv-name.on');
                        return on ? on.textContent.trim().slice(0, 18) : '';
                      })(),
                      meta: (() => {
                        const el = document.querySelector('.rv-meta');
                        return el ? el.innerText.slice(0, 60) : ''; ///\\n/g, ' ') : '';
                      })(),
                      box: (() => {
                        const el = document.querySelector('.rv-box');
                        return el ? el.innerText.slice(0, 60) : ''; ///\\n/g, ' ') : '';
                      })(),
                      short: document.body.innerText.includes('内容较短')
                    })"""
                )))
                # 正文框头部应含真实字数（不是 0）
                head = d["box"]
                # 精确匹配"0 字"：不能把 "3710 字" 里的 "10 字" 当命中。
                import re as _re
                m = _re.search(r"(\d+)\s*字", head)
                chars = int(m.group(1)) if m else -1
                nonzero = chars > 0
                print(f"    [{i}] {d['name']!r}")
                print(f"        meta={d['meta']!r}")
                print(f"        box={head[:52]!r}")
                ok(f"第{i + 1}条正文非 0 字", nonzero, head[:40])
            await b.screenshot(str(OUT / "01-逐条检查.png"))

            # 【2】短内容提示：需要在**那条短素材选中时**检查
            print("\n【2】字数偏少时要有「内容较短」提示")
            found = False
            for i in range(n):
                await b.eval(
                    f"""(() => {{
                      const ns = Array.from(document.querySelectorAll('.rv-name'));
                      if (ns[{i}]) ns[{i}].click();
                    }})()"""
                )
                await asyncio.sleep(1.8)
                info = json.loads(str(await b.eval(
                    """JSON.stringify({
                      meta: (() => {
                        const el = document.querySelector('.rv-meta');
                        return el ? el.innerText : '';
                      })()
                    })"""
                )))
                import re as _re2
                mm = _re2.search(r"(\d+)\s*字", info["meta"])
                chars = int(mm.group(1)) if mm else -1
                has = "内容较短" in info["meta"]
                print(f"    第{i + 1}条 {chars} 字 → 有提示={has}")
                if 0 < chars < 500 and has:
                    found = True
                if chars >= 500 and has:
                    ok(f"第{i + 1}条({chars}字)不该有「内容较短」", False, "误标")
            ok("短内容（<500 字）有「内容较短」提示", found, "没找到任何提示")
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
