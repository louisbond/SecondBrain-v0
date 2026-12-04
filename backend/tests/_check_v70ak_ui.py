"""批次 8 界面截图：设置 → 常规设置里的「能力」卡（v70ak）。

用**部署目录里的真实 exe**跑（`_internal/frontend` 里才是用户看到的界面），
HOME 用真实目录 —— 能力卡要显示的是"这台机器实际装了什么"，
换成隔离库反而会看到 embedding 降级之类的假象。
只读，不改任何数据。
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
PORT = 7698
OUT = BACKEND_DIR.parent / "docs" / "shots-v70ak"


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [str(DEPLOY / "SecondBrain.exe"), "--no-browser", "--port", str(PORT)],
        cwd=str(DEPLOY),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{PORT}"
    ready = False
    for _ in range(150):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                ready = True
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    if not ready:
        print("服务没起来")
        proc.terminate()
        return 1

    try:
        # 先确认接口本身是通的（截图前先把数据拿到，避免"截图好看但接口 500"）
        with urllib.request.urlopen(f"{base}/api/capabilities", timeout=30) as r:  # noqa: S310
            caps = json.loads(r.read().decode())
        print("接口 OK：", {k: caps[k].get("available", caps[k].get("configured"))
                          for k in ("asr", "ocr", "embedding", "llm")})

        async with Browser() as b:
            await b.goto(f"{base}/manage", settle=4.0)
            found = await b.eval(
                """(() => {
                  const titles = Array.from(document.querySelectorAll('.card-title'));
                  const hit = titles.find(e => e.textContent.includes('能力'));
                  if (!hit) return false;
                  hit.closest('.card').scrollIntoView({ block: 'center' });
                  return true;
                })()"""
            )
            print("找到能力卡：", found)
            await asyncio.sleep(1.2)
            rows = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.cap-row'))
                   .map(r => r.innerText.replace(/\\n/g, ' ')))"""
            )
            print("卡片内容：", rows)
            await b.screenshot(str(OUT / "01-能力卡.png"))
    finally:
        proc.terminate()

    print(f"截图目录：{OUT}")
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
