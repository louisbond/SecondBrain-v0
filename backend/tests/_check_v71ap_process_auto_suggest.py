"""v71ap：加工区建议独占行 + 复选框控制自动建议（真浏览器）。"""
from __future__ import annotations

import asyncio
import os
import re
import socket
import sqlite3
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


async def main() -> int:
    home = make_isolated_home("sb_process_auto_")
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
        # 服务起来后再写库：两件都有摘要的待加工条目，验证后端放宽重算
        db = home / "data" / "secondbrain.db"
        conn = sqlite3.connect(str(db), timeout=10)
        long_text = "这是一段足够长的测试正文" * 8
        for i, title in enumerate(("素材甲", "素材乙"), start=1):
            conn.execute(
                "INSERT OR IGNORE INTO items (id, title, raw_text, status, ai_summary) "
                "VALUES (?, ?, ?, 'pending_review', '已有摘要')",
                (i, title, long_text),
            )
        conn.commit()
        conn.close()

        async with Browser(width=1440, height=900) as b:
            await b.goto(base + "/process", settle=3.0)
            await b.wait_for("!!document.querySelector('.tx-suggest-row')", 20)

            before = await b.eval("""(() => ({
              boxes: document.querySelectorAll('.tx-suggest-row input[type=checkbox]').length,
              buttons: [...document.querySelectorAll('.tx-suggest-row button')]
                .filter(e => (e.textContent || '').includes('生成建议')).length,
              disabled: document.querySelector('.tx-suggest-row button')?.disabled,
              genInTags: [...document.querySelectorAll('.tx-row:not(.tx-suggest-row) button')]
                .filter(e => (e.textContent || '').includes('生成建议')).length,
              labels: [...document.querySelectorAll('.tx-label')]
                .slice(0, 2).map(e => e.textContent.trim())
            }))()""")
            print("[布局]", before)
            if before["boxes"] == 1 and before["buttons"] == 1 and before["genInTags"] == 0:
                ok.append("建议独占一行，复选框与按钮都在建议行")
            else:
                fails.append(f"建议行不对：{before}")
            if before["disabled"] is True:
                ok.append("未勾选时按钮禁用")
            else:
                fails.append(f"按钮未禁用：{before['disabled']}")

            # 桩：POST suggest 计数；GET review 立刻带建议，避免 8×5s 轮询
            await b.eval("""(() => {
              window.__autoCalls = 0
              const orig = window.fetch
              window.fetch = async (input, init) => {
                const url = String(input && input.url ? input.url : input)
                const method = (init && init.method) || (input && input.method) || 'GET'
                if (url.includes('/api/review/') && method.toUpperCase() === 'POST') {
                  window.__autoCalls += 1
                  return new Response(JSON.stringify({ ok: true, message: 'ok' }),
                    { status: 200, headers: { 'Content-Type': 'application/json' } })
                }
                const re = url.match(/\\/api\\/review\\/(\\d+)/)
                if (re) {
                  return new Response(JSON.stringify({
                    id: Number(re[1]), item: { id: Number(re[1]), title: '桩条目' },
                    suggested_tags: ['桩建议'], ai_summary: '已有摘要'
                  }), { status: 200, headers: { 'Content-Type': 'application/json' } })
                }
                return orig(input, init)
              }
            })()""")

            await b.eval("document.querySelector('.tx-suggest-row input[type=checkbox]')?.click()")
            await asyncio.sleep(0.8)
            first = await b.eval("""(() => ({
              calls: window.__autoCalls,
              disabled: document.querySelector('.tx-suggest-row button')?.disabled,
              key: localStorage.getItem('sb:ui:process.auto-suggest'),
              names: document.querySelectorAll('.rv-name').length,
              active: document.querySelector('.rv-name.on')?.textContent?.trim() || ''
            }))()""")
            if first["calls"] == 1 and first["disabled"] is False and first["key"] == "true":
                ok.append("勾选后当前条立即生成建议并持久化")
            else:
                fails.append(f"勾选触发失败：{first}")

            # 切到下一条：再派一条
            await b.eval("""(() => {
              const names = [...document.querySelectorAll('.rv-name')]
              if (names.length > 1) names[1].click()
            })()""")
            await asyncio.sleep(1.0)
            second = await b.eval("window.__autoCalls")
            if second == 2:
                ok.append("切换到下一条自动给建议")
            else:
                fails.append(f"切条没触发：calls={second}")

            # 取消勾选：再切条不再生成
            await b.eval("document.querySelector('.tx-suggest-row input[type=checkbox]')?.click()")
            await asyncio.sleep(0.3)
            await b.eval("""(() => {
              const names = [...document.querySelectorAll('.rv-name')]
              if (names.length > 1) names[0].click()
            })()""")
            await asyncio.sleep(0.8)
            third = await b.eval("""(() => ({
              calls: window.__autoCalls,
              disabled: document.querySelector('.tx-suggest-row button')?.disabled,
              key: localStorage.getItem('sb:ui:process.auto-suggest')
            }))()""")
            if third["calls"] == second and third["disabled"] is True and third["key"] == "false":
                ok.append("取消勾选后切条不再生成，按钮禁用")
            else:
                fails.append(f"关闭态失败：{third}")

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
