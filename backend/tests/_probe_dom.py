"""快速探测：原创区 / 设置页的真实 DOM 结构（供修正巡检假设）。

不猜按钮叫什么，直接打印出来。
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


async def main() -> int:
    base = f"http://127.0.0.1:{PORT}"
    proc = None
    alive = False
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
            alive = True
    except Exception:  # noqa: BLE001
        alive = False
    if not alive:
        proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                    alive = True
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
    if not alive:
        return 1

    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=8.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)

            for page in ("原创区", "设置"):
                await b.eval(
                    f"""(() => {{
                      const a = Array.from(document.querySelectorAll('.nav-item'))
                        .find(e => e.textContent.includes('{page}'));
                      if (a) a.click();
                    }})()"""
                )
                await asyncio.sleep(5.0)
                d = json.loads(str(await b.eval(
                    """JSON.stringify((() => {
                      const btns = Array.from(document.querySelectorAll('button'))
                        .map(x => (x.textContent || '').replace(/[ \\t\\n]+/g, ' ').trim())
                        .filter(t => t.length > 0 && t.length < 24);
                      const heads = Array.from(document.querySelectorAll(
                        '.sec-head, .card-head, h2, h3, .set-sec-title, .sec-title'
                      )).map(x => (x.textContent || '').trim().slice(0, 18));
                      return {
                        buttons: Array.from(new Set(btns)).slice(0, 26),
                        heads: Array.from(new Set(heads)).slice(0, 14),
                        className: (document.querySelector('.content') ? 'has-content' : 'no-content')
                      };
                    })())"""
                )))
                print(f"\n===== {page} =====")
                print(f"  标题/分区: {d['heads']}")
                print(f"  按钮({len(d['buttons'])}): {d['buttons']}")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except Exception:  # noqa: BLE001
                proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
