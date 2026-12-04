"""定位搜索框：页面上到底有几个输入框、分别是哪个。

之前空态测试失败的疑点：脚本用 `input[type=search]` 取到的可能是
文件树/图谱里另一个框，而不是搜索卡的那个 —— 那样回车根本没触发搜索。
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


async def main() -> int:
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
        for _ in range(240):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                    alive = True
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
    if not alive:
        return 1

    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=10.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 120)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(8.0)

            d = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const inputs = Array.from(document.querySelectorAll('input'));
                  return inputs.map((el, i) => {
                    const r = el.getBoundingClientRect();
                    // 往上找 3 层看它在哪个容器里
                    let host = el, chain = [];
                    for (let k = 0; k < 3 && host; k += 1) {
                      chain.push(String(host.className || host.tagName).slice(0, 26));
                      host = host.parentElement;
                    }
                    return {
                      i,
                      type: el.type,
                      ph: (el.placeholder || '').slice(0, 26),
                      visible: r.width > 0 && r.height > 0,
                      w: Math.round(r.width),
                      top: Math.round(r.top),
                      chain: chain.join(' < '),
                      value: (el.value || '').slice(0, 20)
                    };
                  });
                })())"""
            )))
            print(f"页面上 {len(d)} 个 input：")
            for x in d:
                print(f"  [{x['i']}] type={x['type']:<8} ph={x['ph']!r:<28} "
                      f"visible={x['visible']} w={x['w']} top={x['top']}")
                print(f"       容器: {x['chain']}")

            # 找搜索卡的那个：placeholder 含"搜索整个知识库"
            print("\n=== 尝试用正确的框搜索 ===")
            r = await b.eval(
                """(() => {
                  const el = Array.from(document.querySelectorAll('input'))
                    .find(x => (x.placeholder || '').indexOf('搜索整个知识库') >= 0);
                  if (!el) return 'not-found';
                  el.focus();
                  const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value').set;
                  setter.call(el, 'zzz不存在的词qqq');
                  el.dispatchEvent(new Event('input', {bubbles: true}));
                  el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                  el.dispatchEvent(new KeyboardEvent('keyup', {key: 'Enter', bubbles: true}));
                  return 'triggered';
                })()"""
            )
            print(f"触发: {r}")
            await asyncio.sleep(15.0)
            d2 = json.loads(str(await b.eval(
                """JSON.stringify({
                  empty: !!document.querySelector('.sr-empty'),
                  rows: document.querySelectorAll('.sr-row').length,
                  bodyHas: (document.body.innerText || '').indexOf('没有找到匹配') >= 0,
                  inputVal: (() => {
                    const el = Array.from(document.querySelectorAll('input'))
                      .find(x => (x.placeholder || '').indexOf('搜索整个知识库') >= 0);
                    return el ? el.value : '';
                  })()
                })"""
            )))
            print(f"结果: empty={d2['empty']} rows={d2['rows']} "
                  f"bodyHasNoResult={d2['bodyHas']} inputValue={d2['inputVal']!r}")
            await b.screenshot(str(BACKEND_DIR.parent / "docs" / "shots-v70ac" / "probe-input.png"))
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except Exception:  # noqa: BLE001
                proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
