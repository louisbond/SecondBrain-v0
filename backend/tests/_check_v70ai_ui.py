"""批次 3 交付后的界面现场截图（跑的是运行目录里的真实 exe）。

只做一件事：启动部署好的 SecondBrain，截「采集区（审阅）」与「任务状态」
两页，确认部署没有把界面弄坏 —— 时间轴本身是 md 层的东西，界面不该变样。
"""

from __future__ import annotations

import asyncio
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
PORT = 7699
OUT = BACKEND_DIR.parent / "docs" / "shots-v70ai"


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [str(DEPLOY / "SecondBrain.exe"), "--no-browser", "--port", str(PORT)],
        cwd=str(DEPLOY),
    )
    base = f"http://127.0.0.1:{PORT}"
    ok = False
    for _ in range(150):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                ok = True
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    if not ok:
        print("服务没起来")
        proc.terminate()
        return 1

    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=4.0)
            await b.screenshot(str(OUT / "01-采集区.png"))
            print("✓ 采集区", await b.eval("document.querySelectorAll('.nav-item').length"))

            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('任务')); if(a) a.click()})()"""
            )
            await asyncio.sleep(2.5)
            await b.screenshot(str(OUT / "02-任务状态.png"))

            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('设置')); if(a) a.click()})()"""
            )
            await asyncio.sleep(2.0)
            await b.screenshot(str(OUT / "03-设置.png"))
    finally:
        proc.terminate()
    print(f"截图目录：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
