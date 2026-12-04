"""v70ac 验证：搜索无结果时的空态提示（真机点击）。

背景：`SearchResults.vue` 以前是 `v-if="results.length"`，结果 0 条时
整个组件不渲染 → 页面毫无反应，用户分不清"没搜到"和"点了没生效"。
现在加 `searched` / `keyword` 两个 prop，搜过但 0 条要明确说「没有找到」。

用**肯定搜不到的词**触发空态，检查页面上是否出现那句话。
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70ac"
FAILS: list[str] = []
PASSES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    (PASSES if cond else FAILS).append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{PORT}"
    proc = None
    alive = False
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
            alive = True
    except Exception:  # noqa: BLE001
        alive = False
    if not alive:
        proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
        # IO 慢，启动可能要 1 分钟以上
        for _ in range(240):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                    alive = True
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
    if not alive:
        print("服务没起来")
        return 1
    print("服务就绪")

    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=10.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 120)

            # 先去整合区
            print("\n【1】打开整合区")
            await b.eval(
                """(() => {
                  const a = Array.from(document.querySelectorAll('.nav-item'))
                    .find(e => e.textContent.includes('整合区'));
                  if (a) a.click();
                })()"""
            )
            await asyncio.sleep(8.0)
            found = str(await b.eval(
                """String(!!document.querySelector('input[type=search], input[placeholder*="搜索"]'))"""
            ))
            ok("找到搜索框", found == "true", found)

            # 初始状态：不该显示空态（还没搜过）
            print("\n【2】初始状态（还没搜过）不该有「没有找到」")
            d0 = json.loads(str(await b.eval(
                """JSON.stringify({
                  hasEmpty: !!document.querySelector('.sr-empty'),
                  pageHasNoResult: (document.body.innerText || '').indexOf('没有找到匹配') >= 0
                })"""
            )))
            print(f"  .sr-empty={d0['hasEmpty']}  页面含'没有找到匹配'={d0['pageHasNoResult']}")
            ok("初始不显示空态", not d0["hasEmpty"], "一进页面就说'没找到'是错的")

            # 搜一个肯定不存在的词
            print("\n【3】搜一个肯定不存在的词，应出现空态")
            kw = "zzz不存在的词qqq"
            await b.eval(
                f"""(() => {{
                  const inp = document.querySelector('input[type=search], input[placeholder*="搜索"]');
                  const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value').set;
                  setter.call(inp, {json.dumps(kw)});
                  inp.dispatchEvent(new Event('input', {{bubbles: true}}));
                  inp.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Enter', bubbles: true}}));
                }})()"""
            )
            # 后端慢（IO 问题），等到 25 秒
            for _ in range(25):
                await asyncio.sleep(1.0)
                hit = str(await b.eval(
                    """String((document.body.innerText||'').indexOf('没有找到匹配') >= 0)"""
                ))
                if hit == "true":
                    break
            d1 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const el = document.querySelector('.sr-empty');
                  return {
                    hasEmpty: !!el,
                    text: el ? el.innerText.replace(/[ \\t\\n]+/g, ' ').trim().slice(0, 90) : '',
                    pageText: (document.body.innerText || '').indexOf('没有找到匹配') >= 0
                  };
                })())"""
            )))
            print(f"  空态元素: {d1['hasEmpty']}, 文案: {d1['text']!r}")
            ok("搜不到时显示空态", d1["hasEmpty"] or d1["pageText"],
               f"页面没有任何'没有找到'提示（搜的是 {kw}）")
            ok("空态里回显了关键词", kw in d1["text"], d1["text"])
            await b.screenshot(str(OUT / "search-empty.png"))

            # 再搜一个肯定存在的词（"笔记"或库里的内容）
            print("\n【4】搜一个存在的词，应显示结果而不是空态")
            await b.eval(
                """(() => {
                  const inp = document.querySelector('input[type=search], input[placeholder*="搜索"]');
                  const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value').set;
                  setter.call(inp, '赵长鹏');
                  inp.dispatchEvent(new Event('input', {bubbles: true}));
                  inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                })()"""
            )
            await asyncio.sleep(20.0)
            d2 = json.loads(str(await b.eval(
                """JSON.stringify({
                  rows: document.querySelectorAll('.sr-row').length,
                  hasEmpty: !!document.querySelector('.sr-empty')
                })"""
            )))
            print(f"  结果行 {d2['rows']} 条，空态={d2['hasEmpty']}")
            ok("有结果时显示结果行", d2["rows"] > 0, f"rows={d2['rows']}")
            ok("有结果时不显示空态", not d2["hasEmpty"], "同时出现了结果和空态")
            await b.screenshot(str(OUT / "search-hit.png"))
    finally:
        if proc is not None:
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
