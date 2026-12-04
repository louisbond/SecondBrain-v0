"""清理后健康检查：程序能启动、界面正常、数据一致。

清理测试数据动过 items/notes/notes_fts/jobs 多张表，
必须确认没有留下"孤儿记录"导致界面异常（列表空、搜索结果指向不存在的笔记等）。
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402

DEPLOY = Path("D:/AllDocument666/Systems666/SecondBrain")
PORT = 7688
FAILS: list[str] = []
PASSES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    (PASSES if cond else FAILS).append(name)


def api(path: str, timeout: int = 240) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=timeout) as r:  # noqa: S310
        return json.loads(r.read())


async def main() -> int:
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    for _ in range(240):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=2):  # noqa: S310
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    else:
        print("服务没起来")
        proc.terminate()
        return 1
    print("服务就绪（清理后能正常启动）")

    try:
        # 数据一致性
        st = api("/api/collect/stats")
        print(f"\n状态分布: {st.get('by_status')}  total={st.get('total')}")
        ok("items 只剩 2 条", st.get("total") == 2, f"total={st.get('total')}")

        q = api("/api/workbench/review-queue")
        print(f"审阅队列: {q.get('total')} 条")
        ok("审阅队列不含已删素材", q.get("total", 0) <= 2, f"{q.get('total')} 条")

        # 检索不该命中已删内容
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/api/search",
            data=json.dumps({"query": "洁癖", "limit": 10}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=240) as r:  # noqa: S310
            d = json.loads(r.read())
        print(f"搜「洁癖」（已删素材里的词）-> total={d.get('total')}")
        ok("FTS 里没有已删素材的残留", d.get("total", 0) == 0,
           f"命中 {d.get('total')} 条 —— 索引有残留")

        # 界面
        async with Browser() as b:
            await b.goto(f"http://127.0.0.1:{PORT}/", settle=10.0)
            if not await b.wait_for("!!document.querySelector('.nav-item')", 120):
                ok("界面渲染", False, "导航没渲染")
                return 1
            ok("界面渲染正常", True)

            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(8.0)
            names = json.loads(str(await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                  .map(x => x.textContent.trim().slice(0, 22)))"""
            )))
            print(f"审阅区: {len(names)} 条 -> {names}")
            ok("审阅区只显示原始素材", len(names) <= 2, f"{len(names)} 条")

            # 点开第一条能读正文
            if names:
                await b.eval("(() => {const n=document.querySelector('.rv-name'); if(n) n.click()})()")
                await asyncio.sleep(6.0)
                dbox = json.loads(str(await b.eval(
                    """JSON.stringify((() => {
                      const box = document.querySelector('.rv-box');
                      const t = box ? box.innerText : '';
                      return {len: t.length, empty: t.indexOf('还没有正文') >= 0};
                    })())"""
                )))
                ok("点开原始素材能读到正文", not dbox["empty"] and dbox["len"] > 30,
                   f"len={dbox['len']}")

            errs = list(b.console_errors)
            excs = list(b.page_errors)
            print(f"\n控制台错误 {len(errs)} 条，未捕获异常 {len(excs)} 条")
            for e in errs[:4]:
                print(f"  ! {e[:130]}")
            for e in excs[:3]:
                print(f"  !! {e[:130]}")
            ok("清理后无未捕获异常", not excs, f"{len(excs)} 条")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
    for f in FAILS:
        print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
