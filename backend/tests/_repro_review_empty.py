"""复现用户场景：采集完成后，审阅区是否立刻出现条目。

用户 2026-11-23 第三次报：「5 个待审阅的，在审阅区域却找不到」。
截图显示任务栏「5 待审阅」+ 「✓ 采集完成 5 条」，但审阅区空了。

这个脚本按用户的真实路径走：
  1. 起部署版 exe（连真实库）
  2. 打开采集区
  3. **等 10 秒**（模拟用户看着任务栏在跑）
  4. 连续采样审阅区胶囊数量，看它什么时候变成非空
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v70_flow_ui import free_port  # noqa: E402
from cdp_client import Browser  # noqa: E402

DEPLOY = Path("D:/AllDocument666/Systems666/SecondBrain")


async def main() -> int:
    port = free_port()
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(DEPLOY)
    env["SECOND_BRAIN_CONFIG"] = str(DEPLOY / "config" / "config.toml")
    proc = subprocess.Popen(
        [str(DEPLOY / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
        cwd=str(DEPLOY),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        async with Browser() as b:
            await b.goto(f"http://127.0.0.1:{port}/", settle=5.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 45)
            # 点采集区（用户路径）
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            print("已点采集区，开始每 2 秒采样一次（共 6 次）")
            for i in range(6):
                await asyncio.sleep(2.0)
                probe = await b.eval(
                    """JSON.stringify((() => {
                      const names = Array.from(document.querySelectorAll('.rv-name'))
                        .map(x => x.textContent.trim());
                      const emptyEl = document.querySelector('.rv-names .dim');
                      const chips = Array.from(document.querySelectorAll('.gtb-cell'))
                        .map(c => c.textContent.replace(/\\s+/g,' ').trim());
                      return {
                        names: names.length,
                        firstFew: names.slice(0,2),
                        emptyText: emptyEl ? emptyEl.textContent.trim().slice(0,50) : '',
                        chips: chips.filter(t => /待审阅|采集中/.test(t)),
                        errs: Array.from(document.querySelectorAll('.toast'))
                          .map(t => t.textContent.trim())
                      };
                    })())"""
                )
                d = json.loads(str(probe))
                print(
                    f"  #{i+1} 胶囊={d['names']} 空态={d['emptyText']!r} "
                    f"任务栏={d['chips']} 错误={d['errs']}"
                )
            return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except Exception:  # noqa: BLE001
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
