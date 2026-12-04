"""v71af 文件夹操作按钮实测（真浏览器 + 隔离库）。

用户反馈「这里的文件夹怎么不能像文件一样处理」：
根因有两层 —— 目录行是 <button> 里套 <button>（浏览器拆 DOM），
且 CSS 只给 .ft4-file:hover 显示动作按钮，目录的永远 display:none。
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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def api(base: str, path: str, body: dict) -> dict:
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=20) as r:
        return json.loads(r.read().decode())


async def main() -> int:
    home = make_isolated_home("sb_folder_actions_")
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
        # 空库没有子目录可测，先造一个（隔离库，不碰用户数据）
        api(base, "/api/folders", {"name": "方法论", "parent": "03_Notes", "source": "new"})
        async with Browser(width=1440, height=900) as b:
            await b.goto(base + "/?full=1", settle=3.5)
            await b.wait_for("!!document.querySelector('.ft4')", 30)
            # 选一个非层根的目录（层根是 A/B/C/D，不应被 CRUD）
            point = await b.eval("""(() => {
              const els = [...document.querySelectorAll('.ft4-dir')]
                .filter(e => !e.classList.contains('lv'))
              if (!els.length) return null
              const el = els[0]
              el.scrollIntoView({block:'center'})
              const r = el.getBoundingClientRect()
              return {x: r.left + Math.min(r.width / 2, 160), y: r.top + r.height / 2,
                      name: el.textContent.trim().slice(0, 30)}
            })()""")
            if not point:
                fails.append("树里没有可操作的子目录")
                raise RuntimeError("no dir node")
            print("[1] 目标目录:", point)

            # 真 hover（合成 mouseover 不会触发 CSS :hover）
            await b.send("Input.dispatchMouseEvent", {
                "type": "mouseMoved", "x": point["x"], "y": point["y"]
            })
            await asyncio.sleep(0.3)
            acts = await b.eval("""(() => {
              const els = [...document.querySelectorAll('.ft4-dir')]
                .filter(e => !e.classList.contains('lv'))
              const el = els[0]
              const box = el && el.querySelector('.ft4-acts')
              return {
                count: box ? box.querySelectorAll('button').length : 0,
                display: box ? getComputedStyle(box).display : 'NO-BOX',
                nestedButtons: document.querySelectorAll('.ft4-dir button button').length
              }
            })()""")
            print("[2] 目录动作按钮:", acts)
            if acts["count"] == 4 and acts["display"] != "none":
                ok.append("目录 hover 后露出 ＋✎⇄✕ 四个按钮")
            else:
                fails.append(f"目录动作按钮不可用：{acts}")
            if acts["nestedButtons"] == 0:
                ok.append("目录行不再是 button 套 button（DOM 合法）")
            else:
                fails.append(f"仍有嵌套按钮：{acts['nestedButtons']}")

            # 点重命名：必须弹出对应对话框，而不是整行折叠/选中
            clicked = await b.eval("""(() => {
              const el = [...document.querySelectorAll('.ft4-dir')]
                .filter(e => !e.classList.contains('lv'))[0]
              const btn = el && el.querySelector('.ft4-acts button[title="重命名文件夹"]')
              if (btn) { btn.click(); return true }
              return false
            })()""")
            await asyncio.sleep(0.5)
            modal = await b.eval("document.querySelector('.ft4-mtitle')?.textContent || ''")
            print("[3] 点重命名后对话框:", repr(modal))
            if clicked and "重命名文件夹" in modal:
                ok.append("点目录 ✎ 打开重命名对话框（动作真的能用）")
            else:
                fails.append(f"重命名没打开：clicked={clicked} modal={modal}")

            errs = [e for e in b.page_errors if "favicon" not in e.lower()]
            if not errs:
                ok.append("全程零 JS 错误")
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
