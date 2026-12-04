"""v71ar：报表阅读视图渲染表格 / Mermaid / 代码高亮（真浏览器）。"""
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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


REPORT = """# 测试周报

> 周期：`2026-12-01` ~ `2026-12-07`

| 指标 | 数量 |
| --- | ---: |
| 采集 | 5 |
| 核准入库 | 3 |

## 趋势

```mermaid
xychart-beta
    title "每日采集量"
    x-axis ["12-01", "12-02"]
    y-axis "篇" 0 --> 5
    bar [2, 5]
```

## 代码

```python
print("hello")
```
"""


async def main() -> int:
    home = make_isolated_home("sb_report_render_")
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
        # 侧栏统计为 0 时会隐藏「生成报表」按钮，先造一条素材让它出现
        import sqlite3

        conn = sqlite3.connect(str(home / "data" / "secondbrain.db"), timeout=10)
        conn.execute(
            "INSERT INTO items (id,title,raw_text,status) VALUES (1,?,?, 'extracted')",
            ("报表渲染测试", "正文" * 30),
        )
        conn.commit()
        conn.close()

        async with Browser(width=1440, height=900) as b:
            await b.goto(base + "/", settle=3.0)
            await b.wait_for("!!document.querySelector('.sidebar-weekly-btn')", 20)
            rect = await b.eval("""(() => {
              const r = document.querySelector('.sidebar-weekly-btn')?.getBoundingClientRect()
              return r ? { x: r.left + r.width / 2, y: r.top + r.height / 2 } : null
            })()""")
            if rect:
                await b.send("Input.dispatchMouseEvent", {
                    "type": "mousePressed", "x": rect["x"], "y": rect["y"],
                    "button": "left", "clickCount": 1
                })
                await b.send("Input.dispatchMouseEvent", {
                    "type": "mouseReleased", "x": rect["x"], "y": rect["y"],
                    "button": "left", "clickCount": 1
                })
            await b.wait_for("!!document.querySelector('.rp-modal')", 10)

            await b.eval("""(() => {
              const orig = window.fetch
              window.fetch = async (input, init) => {
                const url = String(input && input.url ? input.url : input)
                if (url.includes('/api/recap/report?')) {
                  return new Response(JSON.stringify({
                    ok: true, label: '测试周报',
                    period: ['2026-12-01', '2026-12-07'],
                    counts: { b: 3, c: 2 }, body: BODY
                  }), { status: 200, headers: { 'Content-Type': 'application/json' } })
                }
                return orig(input, init)
              }
            })()""".replace("BODY", __import__("json").dumps(REPORT)))

            await b.eval("""(() => {
              const btn = [...document.querySelectorAll('.rp-actions button')]
                .find(e => (e.textContent || '').trim() === '生成')
              if (btn) btn.click()
            })()""")
            table = await b.wait_for("!!document.querySelector('.rp-scroll table')", 15)
            if table:
                ok.append("阅读视图渲染 Markdown 表格")
            else:
                fails.append("表格没渲染")

            svg = await b.eval("!!document.querySelector('.rp-mermaid svg')")
            if svg:
                ok.append("Mermaid 趋势图渲染为 SVG")
            else:
                fails.append("Mermaid 没渲染")

            hl = await b.eval("!!document.querySelector('.rp-scroll pre.hljs code')")
            if hl:
                ok.append("代码块走高亮渲染")
            else:
                fails.append("代码高亮缺失")

            raw = await b.eval("document.querySelector('.rp-scroll')?.innerText || ''")
            if "```mermaid" not in raw and "| 指标 | 数量 |" not in raw:
                ok.append("阅读视图不再裸露 Markdown 符号")
            else:
                fails.append(f"仍有裸符号：{raw[:200]}")

            # 源码视图保留
            await b.eval("""(() => {
              const btn = [...document.querySelectorAll('.rp-result-h button')]
                .find(e => (e.textContent || '').trim() === '源码')
              if (btn) btn.click()
            })()""")
            await asyncio.sleep(0.3)
            source = await b.eval("!!document.querySelector('.rp-body')")
            if source:
                ok.append("源码视图保留")
            else:
                fails.append("源码视图没了")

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
