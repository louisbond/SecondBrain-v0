"""用**部署产物 + 真实库**验证审阅区（不打隔离库，直接读你正在用的数据）。

用户报「审阅还是没改好」。上次发现他跑的是旧版前端。
这个脚本直接起部署目录的 exe、连真实数据库，验证审阅区能显示标题和正文。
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
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)
            probe = await b.eval(
                """JSON.stringify((() => {
                  const box = document.querySelector('.rv-box');
                  const lines = box ? Array.from(box.querySelectorAll('.rtb-lt'))
                    .map(x => x.textContent) : [];
                  return {
                    entry: (document.querySelector('script[src*="index-"]')||{}).src || '',
                    names: Array.from(document.querySelectorAll('.rv-name'))
                      .map(x => x.textContent.trim()),
                    hasBox: !!box,
                    lineCount: lines.length,
                    boxText: lines.slice(0, 5).join(' | ').slice(0, 180),
                    meta: (document.querySelector('.rv-meta')||{}).innerText || '',
                    errs: Array.from(document.querySelectorAll('.toast'))
                      .map(t => t.textContent.trim())
                  };
                })())"""
            )
            d = json.loads(str(probe))
            print("=== 部署产物 + 真实库 ===")
            print("  前端入口:", Path(d["entry"]).name if d["entry"] else "?")
            print("  审阅区胶囊:", d["names"])
            print("  正文框:", d["hasBox"], "行数:", d["lineCount"])
            print("  正文前几行:", repr(d["boxText"]))
            print("  元信息:", repr(d["meta"][:80]))
            print("  错误:", d["errs"])
            ok = (
                len(d["names"]) >= 1
                and d["hasBox"]
                and d["lineCount"] >= 3
                and not d["errs"]
            )
            print("\n结论:", "✓ 部署版审阅区正常" if ok else "✗ 仍有问题")
            await b.screenshot(str(BACKEND_DIR.parent / "docs" / "shots-v70e" / "02-部署版-去壳后.png"))
            return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except Exception:  # noqa: BLE001
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
