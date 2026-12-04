"""v71ae 设置页 VAULT 区精简验收（真浏览器 + 隔离库）。

用户反馈「同一路径显示三遍，完全可以精简一点」：
现在只保留一个组合框（可下拉历史库 / 可手输）+ 一个「添加文件夹」按钮，
手动粘贴路径用 Enter 提交（v71al）。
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


def api(base: str, path: str, method: str = "GET", body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30) as r:
        return json.loads(r.read().decode())


async def main() -> int:
    home = make_isolated_home("sb_vault_ui_")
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
        print("模式：打包产物 exe")
    else:
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
               "--port", str(port), "--log-level", "warning"]
        cwd = str(BACKEND_DIR)
        print("模式：源码 uvicorn")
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
        # 造两条历史库，确认 datalist 真的能拉开多个候选
        for name in ("库A", "库B"):
            p = home / name
            p.mkdir(exist_ok=True)
            api(base, "/api/settings/vault", "POST", {"path": str(p)})
        current = api(base, "/api/settings")["vault"]["path"]

        async with Browser(width=1440, height=900) as b:
            await b.goto(base + "/manage", settle=3.0)
            if not await b.eval("!!document.querySelector('.vault-combo')"):
                await b.click_text("button", "常规设置")
            ready = await b.wait_for("!!document.querySelector('.vault-combo')", 20)
            if not ready:
                fails.append("没有找到精简后的 Vault 组合框")
                raise RuntimeError("vault combo missing")

            state = await b.eval("""(() => {
              const el = document.querySelector('.vault-combo')
              const card = el.closest('.card')
              return {
                combos: document.querySelectorAll('.vault-combo').length,
                value: el.value,
                cardText: (card.innerText || '').trim(),
                buttons: Array.from(card.querySelectorAll('button')).map(e => e.textContent.trim())
              }
            })()""")
            print("[1] Vault 区:", json.dumps(state, ensure_ascii=False)[:300])
            if state["combos"] == 1:
                ok.append("路径控件只剩一个组合框（不再三处重复）")
            else:
                fails.append(f"组合框数量不对：{state['combos']}")
            if state["value"] == current:
                ok.append("组合框显示当前库路径")
            else:
                fails.append(f"当前值不对：{state['value']} != {current}")

            # v71af：datalist 会按当前输入值过滤，切到新库后旧库看不见。
            # 自绘菜单必须无视输入框当前值，把所有历史库都列出来。
            await b.eval("document.querySelector('.vault-caret')?.click()")
            opened = await b.wait_for("!!document.querySelector('.vault-menu')", 5)
            items = await b.eval(
                "[...document.querySelectorAll('.vault-menu-item')].map(e=>e.textContent.trim())"
            ) if opened else []
            print("[2] 历史库菜单:", items)
            if opened and len(items) >= 2 and current in items:
                ok.append(f"历史库全部列出（{len(items)} 项，含当前库与旧库）")
            else:
                fails.append(f"历史库菜单不完整：{items}")

            # 点另一个库：必须真的切过去，不能只是改输入框文本
            target = next((p for p in items if p != current), None)
            if target:
                await b.eval(
                    "(() => {const el = [...document.querySelectorAll('.vault-menu-item')]"
                    f".find(e => e.textContent.trim() === {json.dumps(target)});"
                    "if (el) el.click()})()"
                )
                await asyncio.sleep(1.2)
                switched = await b.eval("document.querySelector('.vault-combo').value")
                if switched == target:
                    ok.append("点历史库直接切换生效")
                else:
                    fails.append(f"点历史库没切换：{switched} != {target}")
            if state["cardText"].count(current) == 0:
                ok.append("卡片里没有第二份路径文本")
            else:
                fails.append("路径仍在卡片里重复显示")
            labels = " ".join(state["buttons"])
            if "添加文件夹" in labels and "切换" not in labels:
                ok.append("只留「添加文件夹」按钮，「切换」已删")
            else:
                fails.append(f"按钮不对：{labels}")

            # v71al：手动粘贴路径按 Enter 必须真的切换（不再依赖按钮）
            current2 = api(base, "/api/settings")["vault"]["path"]
            manual = next((p for p in items if p != current2), None)
            if manual:
                await b.eval(
                    "(() => {const el=document.querySelector('.vault-combo');"
                    f"el.value={json.dumps(manual)};"
                    "el.dispatchEvent(new Event('input',{bubbles:true}));"
                    "el.dispatchEvent(new KeyboardEvent('keydown',"
                    "{key:'Enter',bubbles:true,cancelable:true}))})()"
                )
                await asyncio.sleep(1.2)
                after = api(base, "/api/settings")["vault"]["path"]
                shown = await b.eval("document.querySelector('.vault-combo').value")
                if after == manual and shown == manual:
                    ok.append("手动粘贴路径按 Enter 提交生效")
                else:
                    fails.append(f"Enter 提交失败：后端={after} 输入框={shown} 期望={manual}")
            errs = [e for e in b.page_errors if "favicon" not in e.lower()]
            if not errs:
                ok.append("设置页零 JS 错误")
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
