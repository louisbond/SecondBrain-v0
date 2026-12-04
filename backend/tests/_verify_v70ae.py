"""v70ae 验证：新 EXE 里的搜索修复是否真的生效。

分两层验证，避免"接口通了但界面没生效"的假绿：
  A) 接口层：直接打 /api/search，确认单字污染已修
  B) 界面层：CDP 真实点击搜索，确认结果条数与空态

前置：本脚本自己启动真实的 SecondBrain.exe（不依赖外部已有实例）。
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


def post_search(base: str, query: str, limit: int = 20) -> dict:
    req = urllib.request.Request(
        f"{base}/api/search",
        data=json.dumps({"query": query, "limit": limit}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=180) as r:  # noqa: S310
        return json.loads(r.read())


async def main() -> int:
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    base = f"http://127.0.0.1:{PORT}"
    for _ in range(240):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    else:
        print("服务没起来")
        proc.terminate()
        return 1
    print("服务就绪")

    try:
        print("\n【A】接口层：单字 token 不再污染搜索")
        d1 = post_search(base, "zzz不存在的词qqq")
        t1 = d1.get("total", -1)
        titles = [str(x.get("title"))[:20] for x in (d1.get("results") or [])[:4]]
        print(f"  「zzz不存在的词qqq」-> total={t1}  {titles}")
        ok("不存在的词不再返回 8 条垃圾", t1 <= 3, f"total={t1}，修复前是 8")

        d2 = post_search(base, "赵长鹏")
        t2 = d2.get("total", -1)
        print(f"  「赵长鹏」-> total={t2}")
        ok("正常词仍能搜到", t2 >= 1, f"total={t2}")

        d3 = post_search(base, "老板翻台")
        t3 = d3.get("total", -1)
        print(f"  「老板翻台」-> total={t3}")
        ok("多词中文仍能搜到", t3 >= 1, f"total={t3}")

        d4 = post_search(base, "鹏")
        t4 = d4.get("total", -1)
        print(f"  「鹏」（单字）-> total={t4}")
        ok("单字查询未被误伤", t4 >= 1, f"total={t4}")

        print("\n【B】界面层：真实点击搜索")
        async with Browser() as b:
            await b.goto(f"{base}/", settle=10.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 120)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(8.0)

            e0 = str(await b.eval("String(!!document.querySelector('.sr-empty'))"))
            ok("初始不显示空态", e0 == "false", e0)

            await b.eval(
                """(() => {
                  const el = Array.from(document.querySelectorAll('input'))
                    .find(x => (x.placeholder || '').indexOf('搜索整个知识库') >= 0);
                  if (!el) return;
                  const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value').set;
                  setter.call(el, 'qqqwwweee不存在xyz');
                  el.dispatchEvent(new Event('input', {bubbles: true}));
                  el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                  el.dispatchEvent(new KeyboardEvent('keyup', {key: 'Enter', bubbles: true}));
                })()"""
            )
            for _ in range(30):
                await asyncio.sleep(1.0)
                hit = str(await b.eval(
                    """String(!!document.querySelector('.sr-empty') ||
                             document.querySelectorAll('.sr-row').length > 0)"""
                ))
                if hit == "true":
                    break
            d5 = json.loads(str(await b.eval(
                """JSON.stringify({
                  empty: !!document.querySelector('.sr-empty'),
                  rows: document.querySelectorAll('.sr-row').length,
                  emptyText: (() => {
                    const el = document.querySelector('.sr-empty');
                    return el ? el.innerText.split('\\n').join(' ').slice(0, 80) : '';
                  })()
                })"""
            )))
            print(f"  搜「qqqwwweee不存在xyz」-> 结果 {d5['rows']} 条，空态={d5['empty']}")
            print(f"  空态文案: {d5['emptyText']!r}")
            ok(
                "完全虚构的词给出空态或极少结果",
                bool(d5["empty"]) or d5["rows"] <= 2,
                f"rows={d5['rows']} empty={d5['empty']}",
            )
            if d5["empty"]:
                ok("空态文案包含提示", "没有找到" in d5["emptyText"], d5["emptyText"])
            shot_dir = BACKEND_DIR.parent / "docs" / "shots-v70ae"
            shot_dir.mkdir(parents=True, exist_ok=True)
            await b.screenshot(str(shot_dir / "search-final.png"))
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
