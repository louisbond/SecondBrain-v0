"""v71ah 窄窗口加工区布局实测（真浏览器）。

用户截图：窗口缩到约 900px 时「创作要求」里的字数下拉被挤成一条缝。
桌面保持 nowrap；中等宽度（≤1180px）允许整块折行，控件不互相挤压。
"""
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

MEASURE = """(() => {
  const row = document.querySelector('.parse-row')
  if (!row) return null
  const r = row.getBoundingClientRect()
  const req = row.querySelector('.create-req')
  const run = row.querySelector('.parse-run')
  const triggers = [...row.querySelectorAll('.ps-trigger')]
  const box = (el) => { if (!el) return null; const b = el.getBoundingClientRect()
    return {x: b.x, y: b.y, w: b.width, h: b.height} }
  const a = box(req), b = box(run)
  const overlap = a && b && a.x < b.x + b.w && b.x < a.x + a.w &&
                  a.y < b.y + b.h && b.y < a.y + a.h
  return {
    wrap: getComputedStyle(row).flexWrap,
    scrollW: row.scrollWidth, clientW: row.clientWidth,
    reqW: a ? Math.round(a.w) : 0,
    minTriggerW: triggers.length ? Math.round(Math.min(...triggers.map(e => e.getBoundingClientRect().width))) : 0,
    overlap: !!overlap, rowY: Math.round(r.y)
  }
})()"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def measure_at(base: str, width: int) -> dict:
    async with Browser(width=width, height=860) as b:
        await b.goto(base + "/process", settle=3.0)
        await b.wait_for("!!document.querySelector('.parse-row')", 20)
        state = await b.eval(MEASURE) or {}
        state["errors"] = [e for e in b.page_errors if "favicon" not in e.lower()]
        return state


async def main() -> int:
    home = make_isolated_home("sb_narrow_layout_")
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
        narrow = await measure_at(base, 900)
        wide = await measure_at(base, 1440)
        print("[900px]", {k: v for k, v in narrow.items() if k != "errors"})
        print("[1440px]", {k: v for k, v in wide.items() if k != "errors"})

        if narrow.get("wrap") == "wrap":
            ok.append("窄窗口允许整块折行")
        else:
            fails.append(f"窄窗口仍是 nowrap：{narrow.get('wrap')}")
        if narrow.get("scrollW", 9999) <= narrow.get("clientW", 0) + 2:
            ok.append("窄窗口没有横向溢出")
        else:
            fails.append(f"窄窗口横向溢出：{narrow.get('scrollW')} > {narrow.get('clientW')}")
        # 判据是「窄屏不比宽屏更窄」——这个触发器本来就是紧凑档（约 46px），
        # 拿绝对宽度 60px 当红线会假红。
        nw, ww = narrow.get("minTriggerW", 0), wide.get("minTriggerW", 0)
        if nw >= 40 and nw >= ww - 1:
            ok.append(f"字数下拉没被窄屏进一步压扁（{ww}px → {nw}px）")
        else:
            fails.append(f"窄屏把下拉压得更小：{ww}px → {nw}px")
        if not narrow.get("overlap"):
            ok.append("创作要求与 AI 总结按钮不重叠")
        else:
            fails.append("创作要求与 AI 总结按钮重叠")
        if wide.get("wrap") == "nowrap":
            ok.append("宽屏保持单行布局（没被响应式改坏）")
        else:
            fails.append(f"宽屏布局被改：{wide.get('wrap')}")
        errs = (narrow.get("errors") or []) + (wide.get("errors") or [])
        if not errs:
            ok.append("两种宽度零 JS 错误")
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
