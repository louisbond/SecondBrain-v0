"""v71aq：转写完成、条目回归审阅队列后，原文自动出现（不用手点条目）。"""
from __future__ import annotations

import asyncio
import os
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
    home = make_isolated_home("sb_transcribe_autoshow_")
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
        vault = home / "vault"
        inbox = vault / "01_Inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        md = inbox / "autoshow.md"
        md.write_text(
            "---\ntitle: 自动回显测试\n---\n\n（尚未取到字幕/正文）\n", encoding="utf-8"
        )
        db = home / "data" / "secondbrain.db"
        conn = sqlite3.connect(str(db), timeout=10)
        conn.execute(
            "INSERT INTO items (id,title,raw_text,status,inbox_path) VALUES (1,?,?,?,?)",
            ("自动回显测试", "", "extracting", str(md)),
        )
        conn.commit()
        conn.close()

        async with Browser(width=1440, height=900) as b:
            await b.goto(base + "/status", settle=3.0)
            await b.wait_for("!!document.querySelector('.task-item')", 20)
            # 点条目：StatusView 会写 focusRequest 意图并跳到 workbench
            await b.eval("document.querySelector('.task-item')?.click()")
            await asyncio.sleep(0.3)
            # extracting 归属状态页本身，这里手动点侧栏「采集区」把 focus 意图带过去
            await b.eval("""(() => {
              const el = [...document.querySelectorAll('.nav-item')]
                .find(e => (e.textContent || '').includes('采集区'))
              if (el) el.click()
            })()""")
            await b.wait_for("!!document.querySelector('.review-section')", 20)
            await asyncio.sleep(1.0)

            # 模拟转写完成：状态回 extracted，md 写真正文
            body = "这是一段转写完成的真正文，用来验证审阅区自动回显。"
            md.write_text(
                f"---\ntitle: 自动回显测试\n---\n\n{body}\n", encoding="utf-8"
            )
            conn = sqlite3.connect(str(db), timeout=10)
            conn.execute(
                "UPDATE items SET status='extracted', raw_text=? WHERE id=1", (body,)
            )
            conn.commit()
            conn.close()

            shown = await b.wait_for(
                f"document.body.innerText.includes({body!r})", 12
            )
            if shown:
                ok.append("转写完成后正文自动出现，无需手动点条目")
            else:
                text = (await b.eval("document.body.innerText"))[:400]
                fails.append(f"正文没自动出现：{text}")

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
