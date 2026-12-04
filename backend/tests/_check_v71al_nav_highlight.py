"""v71al：窄窗口导航只有一个高亮（真浏览器）。"""
from __future__ import annotations

import asyncio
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

STYLE = """(() => {
  const pick = (label) => [...document.querySelectorAll('.nav-item')]
    .find(e => (e.textContent || '').includes(label))
  const val = (el) => {
    if (!el) return null
    const s = getComputedStyle(el)
    return { bg: s.backgroundColor, shadow: s.boxShadow, active: el.classList.contains('router-link-active') }
  }
  return { active: val(pick('加工区')), hovered: val(pick('原创区')) }
})()"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def main() -> int:
    home = make_isolated_home("sb_nav_highlight_")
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
        async with Browser(width=390, height=844) as b:
            await b.goto(base + "/process", settle=3.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 20)
            before = await b.eval(STYLE) or {}
            point = await b.eval("""(() => {
              const el = [...document.querySelectorAll('.nav-item')]
                .find(e => (e.textContent || '').includes('原创区'))
              if (!el) return null
              const r = el.getBoundingClientRect()
              return {x: r.left + r.width / 2, y: r.top + r.height / 2}
            })()""")
            if point:
                await b.send("Input.dispatchMouseEvent", {
                    "type": "mouseMoved", "x": point["x"], "y": point["y"]
                })
                await asyncio.sleep(0.4)
            after = await b.eval(STYLE) or {}
            print("[样式]", {"before": before, "after": after})

            active = after.get("active") or {}
            hovered = after.get("hovered") or {}
            if active.get("active") and active.get("bg") not in ("transparent", "rgba(0, 0, 0, 0)"):
                ok.append("当前项保持实心高亮")
            else:
                fails.append(f"active 不高亮：{active}")
            if hovered.get("bg") == (before.get("hovered") or {}).get("bg"):
                ok.append("hover 邻项不再铺整块底色")
            else:
                fails.append(f"hover 改了底色：{before.get('hovered')} -> {hovered}")
            if hovered.get("shadow") != active.get("shadow"):
                ok.append("hover 与 active 指示线可区分")
            else:
                fails.append("hover 与 active 看起来一样")
            css = await b.eval("""(() => {
              const s = [...document.styleSheets].flatMap(x => {
                try { return [...x.cssRules].map(r => r.cssText) } catch { return [] }
              }).join(' ')
              return { media: s.includes('max-width: 720px'), hover: s.includes('hover: hover') }
            })()""")
            if css.get("media") and css.get("hover"):
                ok.append("窄屏折叠与 hover 媒体查询都还在")
            else:
                fails.append(f"响应式规则丢失：{css}")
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
