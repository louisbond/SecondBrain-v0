"""v71aj 接口设置浮层不闪（真浏览器 + 隔离库）。

用户反馈「浮层弹出来后会闪」：旧代码每次打开都把列表换成「读取中…」，
数据回来再弹回列表；面板高度和文字连续跳变。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402


def api(base: str, path: str, body: dict) -> dict:
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=20) as r:
        return json.loads(r.read().decode())


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def main() -> int:
    home = make_isolated_home("sb_profile_panel_")
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    if os.environ.get("SB_USE_EXE") == "1":
        deploy = Path(os.environ.get("SB_EXE_DIR") or "D:/AllDocument666/Systems666/SecondBrain")
        cmd = [str(deploy / "SecondBrain.exe"), "--no-browser", "--port", str(port)]
        cwd = str(deploy)
    else:
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
               "--port", str(port), "--log-level", "warning"]
        cwd = str(BACKEND_DIR)
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(180):
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                base + "/api/health", timeout=2
            ) as r:
                if r.status == 200:
                    break
        except Exception:
            pass
        await asyncio.sleep(0.5)

    ok, fails = [], []
    try:
        api(base, "/api/settings/ai-profiles/save", {
            "name": "测试接口", "base_url": "https://example.com/v1",
            "models": ["test-model"], "default_model": "test-model",
            "api_key": "test-key", "activate": True,
        })
        async with Browser(width=1440, height=900) as b:
            await b.goto(base + "/process", settle=3.0)
            opened = await b.wait_for(
                "[...document.querySelectorAll('button')].some(e=>e.textContent.includes('接口设置'))",
                20,
            )
            if not opened:
                fails.append("没找到「接口设置」入口")
                raise RuntimeError("no profile button")
            # 用真实 mousePressed/mouseReleased，而不是 el.click()：
            # 真实鼠标会触发 mousedown/focus/冒泡，之前只派 click 的测试会漏掉
            # 「按下开、抬起又被全局监听关掉」这类只在真人操作下出现的闪烁。
            rect = await b.eval("""(() => {
              const el = [...document.querySelectorAll('button')]
                .find(e => e.textContent.includes('接口设置'))
              if (!el) return null
              const r = el.getBoundingClientRect()
              return {x: r.left + r.width / 2, y: r.top + r.height / 2}
            })()""")
            if rect:
                for kind in ("mousePressed", "mouseReleased"):
                    await b.send("Input.dispatchMouseEvent", {
                        "type": kind, "x": rect["x"], "y": rect["y"],
                        "button": "left", "clickCount": 1,
                    })

            # 打开后连续采样：浮层是否在开/关之间抖、是否出现加载态、面板高度是否跳
            samples = []
            for _ in range(16):
                samples.append(await b.eval("""(() => {
                  const mask = document.querySelector('.ap-mask')
                  const panel = document.querySelector('.ap-panel')
                  const empty = document.querySelector('.ap-empty')?.textContent || ''
                  return {
                    mask: document.querySelectorAll('.ap-mask').length,
                    h: panel ? Math.round(panel.getBoundingClientRect().height) : 0,
                    loading: empty.includes('读取中')
                  }
                })()"""))
                await asyncio.sleep(0.06)
            print("[采样]", samples[:4], "...", samples[-2:])
            masks = [s["mask"] for s in samples]
            heights = [s["h"] for s in samples if s["h"] > 0]

            if masks and all(m == 1 for m in masks):
                ok.append("浮层始终存在（没有开了又关的闪烁）")
            else:
                fails.append(f"浮层数量抖动：{masks}")
            if not any(s["loading"] for s in samples):
                ok.append("打开后不再出现「读取中…」加载态")
            else:
                fails.append("打开后仍闪出加载态")
            if heights and max(heights) - min(heights) <= 12:
                ok.append(f"面板高度稳定（{min(heights)}~{max(heights)}px）")
            else:
                fails.append(f"面板高度跳动：{heights}")
            errs = [e for e in b.page_errors if "favicon" not in e.lower()]
            if not errs:
                ok.append("零 JS 错误")
            else:
                fails.append(f"页面报错：{errs[:3]}")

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
