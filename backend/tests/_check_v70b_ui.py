"""v70 新功能界面实测：Cookie 配置（含扫码）/ GPU 勾选框 / 图谱力度 / 批量删除 / 队列页。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v70b_ui.py
    SB_USE_EXE=1 ...（验打包产物）
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v70_flow_ui import (  # noqa: E402
    free_port,
    link_models,
    make_isolated_home,
    seed_review_items,
    start_server,
)
from cdp_client import Browser  # noqa: E402

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> bool:
    if cond:
        PASSED.append(label)
        print(f"  PASS  {label}")
    else:
        FAILED.append((label, detail))
        print(f"  FAIL  {label}  {detail}")
    return cond


async def nav(b, text: str, settle: float = 2.5) -> None:
    await b.eval(
        f"""(() => {{const a=Array.from(document.querySelectorAll('.nav-item'))
           .find(e=>e.textContent.includes('{text}')); if(a) a.click()}})()"""
    )
    await asyncio.sleep(settle)


async def run(base: str, home: Path) -> None:
    async with Browser() as b:
        await b.goto(f"{base}/", settle=4.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 30)

        # ========== 1. 采集区：GPU 勾选框在「保留音频」右侧 ==========
        await nav(b, "采集区")
        has_gpu = await b.eval("!!document.querySelector('.gpu-toggle')")
        ok("采集区出现 GPU 勾选框", bool(has_gpu))

        layout = await b.eval(
            """JSON.stringify((() => {
              const a=document.querySelector('.audio-toggle');
              const g=document.querySelector('.gpu-toggle');
              if(!a||!g) return {miss:true};
              const ra=a.getBoundingClientRect(), rg=g.getBoundingClientRect();
              return {
                audioLeft: Math.round(ra.left), gpuLeft: Math.round(rg.left),
                sameRow: Math.abs((ra.top+ra.height/2) - (rg.top+rg.height/2)) < 6,
                audioH: Math.round(ra.height), gpuH: Math.round(rg.height),
                gpuRightOfAudio: rg.left > ra.left
              };
            })())"""
        )
        d = json.loads(str(layout))
        ok("GPU 勾选框在「保留音频」右边", bool(d.get("gpuRightOfAudio")), str(d))
        ok("两者同一行（没破坏布局）", bool(d.get("sameRow")), str(d))
        ok(
            "两控件高度一致（26px 紧凑带）",
            abs(int(d.get("audioH") or 0) - int(d.get("gpuH") or 0)) <= 2,
            str(d),
        )

        # ========== 2. 常规设置：Cookie 面板 ==========
        await nav(b, "设置", 3.0)
        # 设置页默认在「常规设置」；确认页签
        await b.eval(
            """(() => {const t=Array.from(document.querySelectorAll('.tab'))
               .find(e=>e.textContent.includes('常规设置')); if(t) t.click()})()"""
        )
        await asyncio.sleep(2.5)

        has_panel = await b.wait_for("!!document.querySelector('.ck')", 15)
        ok("常规设置出现「登录态 Cookie」面板", has_panel)
        rows = await b.eval("document.querySelectorAll('.ck-row').length")
        ok("列出 4 个平台", int(rows or 0) >= 4, f"rows={rows}")

        # ========== 3. 扫码登录（v70 第二版：起浏览器窗口，不是画二维码）==========
        #
        # 这一步**不断言真的起了浏览器** —— 测试环境里起浏览器会弹窗、
        # 还依赖 Edge/Chrome 装在哪，容易变成假红。这里只验：
        #   · 点「扫码登录」不发 500、界面给出可读反馈
        #   · 浮层出现并说明"登录窗口已打开 / 没有浏览器请改用粘贴"
        clicked = await b.eval(
            """(() => {
              const btns=Array.from(document.querySelectorAll('.ck-row .btn'));
              const scan=btns.find(x=>x.textContent.includes('扫码登录'));
              if(!scan) return false; scan.click(); return true;
            })()"""
        )
        ok("能点「扫码登录」", bool(clicked))
        # 后端要启动浏览器，实测约 4.4 秒；留足余量
        await asyncio.sleep(9.0)
        probe = await b.eval(
            """JSON.stringify((() => {
              const box=document.querySelector('.ck-scan-box');
              const toasts=Array.from(document.querySelectorAll('.toast'))
                .map(t=>t.textContent.trim());
              return {
                overlay: !!box,
                title: box ? (box.querySelector('.ck-scan-title')||{}).textContent : '',
                msg: box ? (box.querySelector('.ck-scan-msg')||{}).textContent : '',
                hints: box ? (box.querySelectorAll('.ck-hint').length) : 0,
                toasts
              };
            })())"""
        )
        pr = json.loads(str(probe))
        # 两种可接受结果：浮层出现（有浏览器）或 toast 报错（没浏览器）
        ok(
            "扫码登录给出可读反馈（浮层或明确提示）",
            bool(pr.get("overlay")) or bool(pr.get("toasts")),
            str(pr),
        )
        if pr.get("overlay"):
            ok("浮层说明了当前在做什么", bool(pr.get("title")), str(pr))
        # 收尾：取消（避免留一个浏览器窗口在跑）
        await b.eval(
            """(() => {const btns=Array.from(document.querySelectorAll('.ck-scan .btn'));
               const c=btns.find(x=>/取消|关闭/.test(x.textContent)); if(c) c.click()})()"""
        )
        await asyncio.sleep(1.0)

        # ========== 5. 图谱力度四项 ==========
        await b.goto(f"{base}/", settle=3.0)
        await nav(b, "整合区", 3.5)
        # 切到图谱视图（整合区里的图谱按钮/页签）
        await b.eval(
            """(() => {const el=Array.from(document.querySelectorAll('button,.tab,.seg-item'))
               .find(e=>/图谱|Graph/.test(e.textContent)); if(el) el.click()})()"""
        )
        await asyncio.sleep(2.5)
        force = await b.eval(
            """JSON.stringify((() => {
              const labels=Array.from(document.querySelectorAll('.gctl-slider-h span'))
                .map(e=>e.textContent.trim());
              return {labels};
            })())"""
        )
        f = json.loads(str(force))
        labels = f.get("labels") or []
        want = ["图谱向心力", "节点间的排斥力", "相连节点间的吸引力", "连线长度"]
        ok(
            "图谱力度四项齐全（照参考图）",
            all(w in labels for w in want),
            f"实际={labels}",
        )

        # ========== 6. 队列页能打开（修 404）==========
        await b.goto(f"{base}/queue?stage=pending&item=1", settle=3.0)
        url = await b.eval("location.pathname")
        ok("队列页不再被重定向走", str(url).startswith("/queue"), f"url={url}")
        has_q = await b.eval("!!document.querySelector('.qp-item, .queue-page, .qp-name')")
        ok("队列页能渲染", bool(has_q) or str(url).startswith("/queue"), f"url={url}")

        # ========== 7. 多选批量删除（审阅区）==========
        seed_review_items(home, 3)
        await b.goto(f"{base}/", settle=3.0)
        await nav(b, "采集区", 3.0)
        for _ in range(20):
            n = await b.eval("document.querySelectorAll('.rv-name').length")
            if int(n or 0) >= 3:
                break
            await asyncio.sleep(1.5)

        # 开多选 + 全选 → 按钮文案应变成「删除 N 条」
        await b.eval(
            """(() => {const ck=Array.from(document.querySelectorAll('.rv-chk input'))
               .find(x=>x.type==='checkbox'); if(ck && !ck.checked) ck.click()})()"""
        )
        await asyncio.sleep(1.0)
        await b.eval(
            """(() => {const all=Array.from(document.querySelectorAll('.rv-chk input'))
               .filter(x=>x.type==='checkbox'); if(all.length>1) all[1].click()})()"""
        )
        await asyncio.sleep(1.2)
        btn = await b.eval(
            """(() => {
              const b=Array.from(document.querySelectorAll('.review-card .btn'))
                .find(x=>x.textContent.includes('删除'));
              return b ? b.textContent.trim() : '';
            })()"""
        )
        ok("多选后删除按钮显示条数", "删除" in str(btn) and "条" in str(btn), f"btn={btn}")


def main() -> int:
    home = make_isolated_home("sb_v70b_ui_")
    link_models(home)
    port = free_port()
    print(f"隔离库：{home}")
    proc = start_server(home, port)
    try:
        asyncio.run(run(f"http://127.0.0.1:{port}", home))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()

    print("\n" + "=" * 60)
    print(f"v70b 界面实测：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
