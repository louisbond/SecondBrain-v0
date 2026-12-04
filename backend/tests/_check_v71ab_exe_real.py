"""v71ab 终验：打包 exe + 真实库，点「85后全球AI新手傅梁文峰」必须显示正文。

自起 exe（--no-browser）并持有句柄，避免 GUI 进程被工具会话回收。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
# 安装目录由环境变量给（开发机路径不进版本库）。
REAL_HOME = Path(os.environ.get("SECOND_BRAIN_HOME", "D:/SecondBrain"))
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def main() -> int:
    port = free_port()
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(REAL_HOME)
    env["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")
    exe = REAL_HOME / "SecondBrain.exe"
    proc = subprocess.Popen(
        [str(exe), "--no-browser", "--port", str(port)],
        cwd=str(REAL_HOME),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    up = False
    for _ in range(180):
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    up = True
                    break
        except Exception:
            pass
        await asyncio.sleep(0.5)

    if not up:
        print("[FATAL] exe 起不来")
        proc.terminate()
        return 2

    print(f"[INFO] exe @ {port}")
    ok: list[str] = []
    fails: list[str] = []
    try:
        async with Browser(width=1364, height=900) as b:
            await b.goto(f"http://127.0.0.1:{port}/", settle=3.0)
            await b.wait_for("!!document.querySelector('.review-card')", 30)

            # 点那一条
            clicked = await b.eval(
                """(() => {
                  const el = Array.from(document.querySelectorAll('*')).find(
                    e => e.children.length===0 && (e.textContent||'').includes('85后全球AI新手傅梁文峰'))
                  if (!el) return null
                  el.click()
                  return (el.textContent||'').slice(0,40)
                })()"""
            )
            print("[UI] 点击:", clicked)
            await asyncio.sleep(2.5)

            state = await b.eval(
                """(() => {
                  const c = document.querySelector('.review-card')
                  const t = c ? c.innerText : ''
                  return {
                    empty: t.includes('还没有正文'),
                    name: t.includes('85后全球AI新手傅梁文峰'),
                    hasTranscript: t.includes('- [00:00] 85后全球AI新手傅梁文峰'),
                    size: (t.match(/(\\d+) 字/) || [])[1] || '0',
                    lines: (t.match(/查看全部（(\\d+) 行）/) || [])[1] || '0'
                  }
                })()"""
            )
            print("[UI] 状态:", state)
            if not clicked:
                fails.append("找不到「85后全球AI新手傅梁文峰」按钮")
            elif state["hasTranscript"]:
                ok.append(f"原文显示逐句转写（{state['size']} 字 / {state['lines']} 行）")
            elif state["empty"]:
                fails.append("原文框仍显示『还没有正文』")
            else:
                fails.append(f"原文框没显示转写内容：{state}")

            # 接口层也确认
            with opener.open(f"http://127.0.0.1:{port}/api/workbench/review-queue", timeout=8) as r:
                q = json.loads(r.read().decode())
            hit = [x for x in q.get("items", []) if "85后" in str(x.get("title") or "")]
            if hit and len(hit[0].get("raw_text") or "") >= 3000:
                ok.append(f"接口 raw_text = {len(hit[0]['raw_text'])} 字")
            else:
                fails.append("接口没返回正文")

            print("\n页面错误:", b.page_errors[:3])
            print("控制台错误:", b.console_errors[:3])
    finally:
        proc.terminate()

    print("\n通过:", len(ok))
    for x in ok:
        print("  ✓", x)
    print("失败:", len(fails))
    for x in fails:
        print("  ✗", x)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
