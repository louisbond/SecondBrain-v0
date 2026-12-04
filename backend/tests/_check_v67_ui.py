"""v67 界面验证（自包含：自己起服务 + 自己驱动 CDP + 自己收尾）。

为什么不能直接连 7688：会话结束时后台进程会被清理，CDP 过去就是
`ERR_CONNECTION_REFUSED`（踩过一次，全部用例假红）。

所以这里用 uvicorn 在**子进程**里起一个实例（绑定随机空闲端口），
验证完就 terminate。这样验证和被验证对象在同一个进程生命周期里。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v67_ui.py
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from cdp_client import Browser, find_edge  # noqa: E402

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_server(port: int, use_exe: bool = False) -> subprocess.Popen:
    """起一个真实后端。

    use_exe=True 时直接跑**打包产物里的 exe**（`--no-browser` 模式），
    这样才能验证"用户双击的那个东西"；否则验的是源码，
    打包漏文件的坑（zhconv 字典、rs 的 .pyd）就查不出来。
    """
    env = os.environ.copy()
    # v71b：**本脚本可以指向真实库，但前提是它只读**。
    #
    # 它验证的是"用户双击的那个 exe 能不能看到真实内容"——换成空库会
    # 四层树全空、周报 0 篇，验不出任何东西。所以必须连真实数据。
    #
    # 铁律：**这个文件里不许出现任何写操作**（POST/PUT/DELETE/upload）。
    # 需要写数据的验证（上传、转写、删除）必须另建脚本，并像
    # `_check_v71_upload_block.py` 那样用 `make_isolated_home()` ——
    # 否则就会像 22:xx 那次，把 25MB 测试音频写进用户的素材库。
    env["SECOND_BRAIN_HOME"] = str(REAL_HOME)
    # **必须**显式指定配置：源码树里只有 config.example.toml，没有真实 config.toml，
    # 不指定就会回退到 PROJECT_ROOT/data/vault（一个空目录）→ 四层树全空、
    # 周报抽样 0 篇，看起来像功能坏了，其实是连错了库。
    env["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    if use_exe:
        exe = REAL_HOME / "SecondBrain.exe"
        cmd = [str(exe), "--no-browser", "--port", str(port)]
    else:
        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(REAL_HOME if use_exe else BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 90
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.6)
    proc.terminate()
    raise RuntimeError("后端 90 秒内没起来")


def ok(label: str, cond: bool, detail: str = "") -> bool:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    return cond


async def check(base: str) -> list[bool]:
    r: list[bool] = []
    async with Browser() as b:
        # ---------- 采集区 ----------
        await b.goto(f"{base}/workbench", settle=2.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 20)

        nav = await b.eval(
            "Array.from(document.querySelectorAll('.nav-item')).map(e=>e.textContent.trim())"
        )
        labels = [str(x).strip() for x in (nav or [])]
        print("导航:", labels)
        r.append(ok("导航有「整合区」", any("整合区" in x for x in labels)))
        r.append(ok("导航无「首页」", not any("首页" in x for x in labels)))
        if all(k in labels for k in ("原创区", "看板")) and any("整合区" in x for x in labels):
            i_o = labels.index("原创区")
            i_h = next(i for i, x in enumerate(labels) if "整合区" in x)
            i_s = next(i for i, x in enumerate(labels) if "看板" in x)
            r.append(ok("整合区在原创区与看板之间", i_o < i_h < i_s, f"{i_o}<{i_h}<{i_s}"))

        tick = str(await b.eval("(document.querySelector('.gtb-tick')||{}).textContent||''"))
        r.append(ok("任务栏无读秒", "⟳" not in tick or "s" not in tick, tick.strip()))
        r.append(ok("任务栏有「⟳ 刷新」", bool(await b.eval("!!document.querySelector('.gtb-refresh')"))))

        imp = await b.eval(
            "Array.from(document.querySelectorAll('.wb-scroll .btn')).some(e=>e.textContent.includes('导入视频/音频'))"
        )
        r.append(ok("采集区有「导入视频/音频」", bool(imp)))

        r.append(ok("配图工具栏无「第 n 段」", not bool(await b.eval("!!document.querySelector('.shot-pos')"))))

        # ---------- 原创区：插入文件按钮 ----------
        await b.goto(f"{base}/original", settle=2.5)
        # 原创区默认是**阅读态**（带行号的只读框）——要先进编辑模式才有工具栏。
        # 以前这里直接找 .sb-icon，必然找不到，属于测试写错而不是功能没做。
        await b.wait_for("!!document.querySelector('.ce-edit, .btn')", 20)
        await b.eval(
            "(() => {const b=Array.from(document.querySelectorAll('button'))"
            ".find(e=>e.textContent.includes('✎ 编辑')); if(b) b.click();})()"
        )
        await b.wait_for("!!document.querySelector('.sb-editor')", 25)
        icons = str(
            await b.eval(
                "Array.from(document.querySelectorAll('.sb-icon')).map(e=>e.textContent.trim()).join('|')"
            )
        )
        r.append(ok("编辑器有 ⊞ 插入文件", "⊞" in icons, icons))

        # ---------- 整合区：四层树 ----------
        # ⚠️ 不能直接 `goto('/')`：路由守卫（v68）对**首次进入**的 `/` 会
        # `replace` 到 `/workbench`（用户要求启动默认页改成采集区）。
        # 于是实际落在采集区、`.ft4` 永远等不到（踩过：四层目录打印成 []，
        # 看着像"树没渲染"，其实是没到那个页面）。
        #
        # 稳妥做法：从导航点「整合区」，走用户真实路径。
        await b.click_text(".nav-item", "整合区")
        await b.wait_for("!!document.querySelector('.ft4')", 25)
        landed = await b.eval("location.pathname")
        r.append(ok("点击导航进入整合区", str(landed) in ("/", "/home"), str(landed)))
        dirs = await b.eval(
            "Array.from(document.querySelectorAll('.ft4-dir.lv .ft4-name')).map(e=>e.textContent.trim())"
        )
        txt = "|".join(str(x) for x in (dirs or []))
        print("四层目录:", dirs)
        for layer in ("A 层", "B 层", "C 层", "D 层"):
            r.append(ok(f"树里有 {layer}", layer in txt, txt[:60]))
        r.append(
            ok(
                "文件行有操作按钮",
                bool(await b.eval("!!document.querySelector('.ft4-acts button')")),
            )
        )
        # 双击文件 → **路由到居中阅读页**（v68 用户要求）。
        # 旧断言找 `.ft4-title`（侧栏自己的 820px 编辑小窗）—— 那是 v68
        # 明确删掉的东西（用户：「点开文件实际会有两个窗口……去掉小窗口」）。
        # 所以这里断言语义要反过来：双击后**不该**出现小窗，而应跳到 /note/。
        dbl = "no-file"
        if await b.eval("!!document.querySelector('.ft4-file')"):
            await b.eval(
                "(() => {const el=document.querySelector('.ft4-file');"
                "el.dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));})()"
            )
            jumped = await b.wait_for("location.pathname.startsWith('/note/')", 15)
            small_win = bool(await b.eval("!!document.querySelector('.ft4-title')"))
            dbl = f"jump={jumped} smallWin={small_win}"
            r.append(ok("双击文件名跳到阅读页", bool(jumped), dbl))
            r.append(ok("双击不再弹侧栏小窗（v68）", not small_win, dbl))
            await b.goto(f"{base}/", settle=1.5)
            await b.click_text(".nav-item", "整合区")
            await b.wait_for("!!document.querySelector('.ft4')", 20)
        else:
            r.append(ok("双击文件名跳到阅读页", False, "树里没有文件，无法验证"))
        await b.screenshot(str(BACKEND_DIR.parent / "_shot_v67_tree.png"))
        await b.eval("document.querySelectorAll('.ft4-mask').forEach(e=>e.remove())")

        # ---------- 看板 ----------
        await b.goto(f"{base}/stats", settle=2.5)
        await b.wait_for("!!document.querySelector('.card')", 20)
        has_ad = await b.eval("document.body.innerText.includes('平台适配能力')")
        r.append(ok("看板无「平台适配能力」", not bool(has_ad)))

        # ---------- 加工区 ----------
        # v68（用户要求）：「【异常日志】移动到【失败】中的页面」。
        # 所以加工区**不该**再有 .proc-diag-toggle —— 下面那句旧断言
        # 「加工区有异常日志」是过期需求，改成断言它已经不在加工区、
        # 而在失败页（`/status`）。留旧断言会让这条永远红或永远假绿。
        await b.goto(f"{base}/process", settle=2.5)
        await b.wait_for("!!document.querySelector('.proc, .card')", 20)
        r.append(
            ok(
                "加工区不再有「异常日志」（v68 已移到失败页）",
                not bool(await b.eval("!!document.querySelector('.proc-diag-toggle')")),
            )
        )

        # ---------- 报表弹窗 ----------
        # 有两处过期，必须一起改（2026-11-27 查证）：
        #  ① 不能 goto('/')：路由守卫把首次 `/` 改道到 `/workbench`，
        #     侧栏按钮根本不在那页 → 等 20 秒假红。改成点导航。
        #  ② 弹窗已重构：`ReportModal` 用 `.rp-mask/.rp-modal/.rp-kind`，
        #     旧断言找的 `.wk-modal/.wk-stats/.wk-lb/.wk-sec-h` 全部不存在了。
        #     「上周你都干了啥 / 提炼稿 / 原创里」是旧周报文案，现在是
        #     日报/周报/月报三种 + `.rp-kind-label`。
        await b.click_text(".nav-item", "整合区")
        await b.wait_for("!!document.querySelector('.sidebar-weekly-btn')", 20)
        await b.eval("document.querySelector('.sidebar-weekly-btn').click()")
        opened = await b.wait_for("!!document.querySelector('.rp-modal')", 20)
        r.append(ok("点「生成报表」弹出窗口", bool(opened)))
        if opened:
            kinds = await b.eval(
                "Array.from(document.querySelectorAll('.rp-kind-label'))"
                ".map(e=>e.textContent.trim())"
            )
            kt = "|".join(str(x) for x in (kinds or []))
            print("报表类型:", kinds)
            r.append(ok("弹窗有日报/周报/月报三种", all(x in kt for x in ("日报", "周报", "月报")), kt))
            r.append(ok("弹窗有「生成」按钮", bool(await b.eval(
                "Array.from(document.querySelectorAll('.rp-actions button'))"
                ".some(e=>e.textContent.includes('生成'))"
            ))))
            has_body = await b.eval(
                "!!document.querySelector('.rp-kinds') && "
                "!!document.querySelector('.rp-foot')"
            )
            r.append(ok("弹窗结构完整（选类型 + 底部操作）", bool(has_body)))
            await b.screenshot(str(BACKEND_DIR.parent / "_shot_v67_weekly.png"))
            # 关掉，避免遮罩影响后面的断言
            await b.eval("document.querySelector('.rp-x')?.click()")

        errs = [e for e in (b.console_errors or []) if "favicon" not in e.lower()]
        r.append(ok("无控制台错误", not errs, str(errs[:2])))
        r.append(ok("无页面异常", not (b.page_errors or []), str((b.page_errors or [])[:2])))
    return r


def main() -> int:
    find_edge()  # 早失败：没有 Edge 就别往下走
    port = free_port()
    print(f"起服务 :{port}")
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    print(f"模式: {'exe 产物' if use_exe else '源码'}")
    proc = start_server(port, use_exe=use_exe)
    try:
        results = asyncio.run(check(f"http://127.0.0.1:{port}"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    passed = sum(1 for x in results if x)
    print(f"\n=== {passed}/{len(results)} 通过 ===")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
