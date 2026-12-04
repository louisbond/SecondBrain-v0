"""界面信息去重的端到端验证（v71t）。

用户第二次截图：「这对嘛，你改的不够吧」。

逐条验证重复/矛盾是否真的从**渲染出来的界面**上消失：
1. 左边栏不再有「失败任务 0」（计数 0 的整行不渲染）
2. 右上角不再有「待核准 N」（与左边栏重复）
3. 任务栏空闲文案不再带「（N 条待审阅）」
4. 审阅区篇数带构成说明，能和对栏任务栏对账
5. 头部不再有重复的「N 字」

只读，不写数据。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v67_ui import free_port, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402


async def run(base: str) -> int:
    fails: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
        if not cond:
            fails.append(label)

    async with Browser() as b:
        await b.goto(f"{base}/workbench", settle=5.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        await asyncio.sleep(6)

        # ---- 1. 左边栏不再有 0 值统计 ----
        sidebar = await b.eval(
            """(() => {
              const el = document.querySelector('.sidebar-status');
              if (!el) return {found: false, rows: [], zeroRows: []};
              const rows = Array.from(el.querySelectorAll('.sidebar-stat')).map(x => ({
                k: (x.querySelector('.k') || {}).innerText || '',
                v: ((x.querySelector('.v') || {}).innerText || '').trim()
              }));
              return {
                found: true,
                rows,
                zeroRows: rows.filter(r => r.v === '0')
              };
            })()"""
        )
        print(f"\n[1] 左边栏统计: {sidebar['rows']}")
        check("左边栏无 0 值统计行", len(sidebar.get("zeroRows", [])) == 0,
              f"0 值行={sidebar.get('zeroRows')}")

        # ---- 2. 右上角不再有「待核准 N」 ----
        topbar = await b.eval(
            """(() => {
              const el = document.querySelector('.topbar');
              return el ? (el.innerText || '') : '';
            })()"""
        )
        print(f"[2] 右上角文字: {topbar.strip()!r}")
        check("右上角无「待核准」", "待核准" not in topbar)

        # ---- 3. 任务栏空闲文案不带重复待审阅数 ----
        gtb = await b.eval(
            """(() => {
              const el = document.querySelector('.gtb-idle');
              return el ? (el.innerText || '') : '';
            })()"""
        )
        print(f"[3] 任务栏空闲文案: {gtb.strip()!r}")
        check("任务栏空闲文案不重复计数", "条待审阅）" not in gtb)

        # ---- 4. 审阅区篇数带构成 ----
        badge = await b.eval(
            """(() => {
              const el = document.querySelector('.card-title .badge');
              return el ? (el.innerText || '') : '';
            })()"""
        )
        print(f"[4] 审阅区篇数徽标: {badge.strip()!r}")
        check("审阅区篇数带构成说明", "·" in badge and ("待审" in badge or "待手核" in badge),
              badge.strip())

        # ---- 5. 头部不重复显示字数 ----
        head = await b.eval(
            """(() => {
              const el = document.querySelector('.card-title');
              return el ? (el.innerText || '') : '';
            })()"""
        )
        print(f"[5] 审阅区标题行: {head.strip()[:120]!r}")
        check("标题行无重复字数", "字" not in head.replace("字数", ""),
              head.strip()[:100])

    print()
    if fails:
        print(f"❌ {len(fails)} 项未通过: {fails}")
        return 1
    print("✅ 全部通过")
    return 0


def main() -> int:
    port = free_port()
    proc = start_server(port, use_exe=False)
    try:
        return asyncio.run(run(f"http://127.0.0.1:{port}"))
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
