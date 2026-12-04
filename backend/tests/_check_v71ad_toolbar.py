"""v71ad 批次 3 端到端验收：编辑器 20 项工具栏（真浏览器 + 隔离库）。

自起源码实例，原创区进入编辑态，逐项验证按钮渲染、点击不报错、
高亮写入、标签候选、移动端档位切换不丢内容。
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

EXPECTED = [
    "undo", "redo", "wikilink", "attach", "tag",
    "list", "ordered-list", "headings", "indent", "embed",
    "bold", "italic", "strike", "highlight", "code",
    "quote", "link", "check", "outdent", "mobile-tools",
]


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
    home = make_isolated_home("sb_toolbar_e2e_")
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    if os.environ.get("SB_USE_EXE") == "1":
        # 冻结产物：验用户双击的那个 exe 里的前端，源码绿不代表发布绿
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
        api(base, "/api/tags", "POST", {"name": "效率"})
        async with Browser(width=1440, height=900) as b:
            await b.goto(base + "/original", settle=2.5)
            clicked = await b.click_text("button", "✎ 编辑")
            if not clicked:
                fails.append("没找到原创区的「✎ 编辑」按钮")
                raise RuntimeError("editor button missing")
            ready = await b.wait_for("!!document.querySelector('.vditor-toolbar')", 15)
            if not ready:
                fails.append("Vditor 工具栏没渲染（可能构造时抛 TypeError）")
                raise RuntimeError("toolbar missing")

            types = await b.eval(
                "[...new Set([...document.querySelectorAll('.vditor-toolbar [data-type]')]"
                ".map(e=>e.dataset.type))]"
            ) or []
            missing = [t for t in EXPECTED if t not in types]
            print("[1] 工具栏按钮数:", len(types), "缺失:", missing)
            if missing:
                fails.append(f"工具栏缺项：{missing}")
            else:
                ok.append(f"20 项工具栏齐全（DOM 实测 {len(types)} 个 data-type）")

            before = len(b.page_errors)
            await b.eval("document.querySelector('.vditor-toolbar [data-type=\"ordered-list\"]')?.click()")
            await asyncio.sleep(0.5)
            if len(b.page_errors) == before:
                ok.append("有序列表按钮点击零 JS 错误（ordered-list 已修）")
            else:
                fails.append(f"有序列表按钮报错：{b.page_errors[before:before+2]}")

            before = len(b.page_errors)
            await b.eval("document.querySelector('.vditor-toolbar [data-type=\"highlight\"]')?.click()")
            await asyncio.sleep(0.6)
            body = await b.eval(
                "(() => {const e=document.querySelector('.vditor-ir')||document.querySelector('.vditor-sv');"
                "return {text:e?.textContent||'', html:e?.innerHTML||''}})()"
            ) or {}
            if "高亮" in str(body.get("text", "")) and (
                "mark" in str(body.get("html", "")) or "==" in str(body.get("html", ""))
            ):
                ok.append("高亮按钮写入了 ==高亮==（渲染/源码均可见）")
            else:
                fails.append(f"高亮没写入：{str(body)[:200]}")
            if len(b.page_errors) == before:
                ok.append("高亮按钮零 JS 错误")
            else:
                fails.append(f"高亮按钮报错：{b.page_errors[before:before+2]}")

            await b.eval("document.querySelector('.vditor-toolbar [data-type=\"tag\"]')?.click()")
            # 浮层先开、词表后到（useLinkPicker 有 140ms 防抖 + 一次 GET）。
            # 只等浮层出现就断言会读到空列表 —— 等真正的候选项出现。
            hit = await b.wait_for("!!document.querySelector('.sb-picker-item')", 8)
            picker = await b.eval("document.querySelector('.sb-picker')?.innerText || ''") if hit else ""
            print("[2] 标签候选:", repr(picker[:120]))
            if "添加标签" in picker and "效率" in picker:
                ok.append("添加标签按钮弹出词表候选（含刚造的「效率」）")
            else:
                fails.append(f"标签候选不对：{picker[:120]}")

            before = len(b.page_errors)
            await b.eval("document.querySelector('.vditor-toolbar [data-type=\"mobile-tools\"]')?.click()")
            slim = await b.wait_for(
                "(() => {const n=document.querySelectorAll('.vditor-toolbar [data-type]').length;"
                "return n > 0 && n <= 8})()", 12
            )
            slim_types = await b.eval(
                "[...new Set([...document.querySelectorAll('.vditor-toolbar [data-type]')]"
                ".map(e=>e.dataset.type))]"
            ) or []
            kept = await b.eval(
                "(document.querySelector('.vditor-ir')?.textContent||'').includes('高亮')"
            )
            if slim and "mobile-tools" in slim_types and kept:
                ok.append(f"切到精简工具栏成功（{len(slim_types)} 项），正文未丢")
            else:
                fails.append(f"精简切换失败：slim={slim} types={slim_types} kept={kept}")

            # 等新实例稳定再点：Vditor 的 destroy 是异步的，早点到的是正在销毁的旧 DOM
            await asyncio.sleep(1.2)
            await b.eval("document.querySelector('.vditor-toolbar [data-type=\"mobile-tools\"]')?.click()")
            full = await b.wait_for(
                "document.querySelectorAll('.vditor-toolbar [data-type=\"ordered-list\"]').length > 0", 12
            )
            if full:
                ok.append("切回完整 20 项工具栏成功")
            else:
                fails.append("切回完整工具栏失败")
            if len(b.page_errors) == before:
                ok.append("档位切换零 JS 错误")
            else:
                fails.append(f"档位切换报错：{b.page_errors[before:before+2]}")

            errs = [e for e in b.page_errors if "favicon" not in e.lower()]
            if errs:
                fails.append(f"页面出现 JS 错误：{errs[:3]}")
            else:
                ok.append("全程零未捕获 JS 错误")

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
