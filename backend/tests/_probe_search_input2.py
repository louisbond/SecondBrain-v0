"""探测首页搜索框的真实结构与触发方式。"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))
from cdp_client import Browser  # noqa: E402

DEPLOY = Path("D:/AllDocument666/Systems666/SecondBrain")
PORT = 7688


def health() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=2):
            return True
    except Exception:
        return False


async def main() -> int:
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    for _ in range(240):
        if health():
            break
        time.sleep(0.5)
    print("就绪")
    try:
        async with Browser() as b:
            await b.goto(f"http://127.0.0.1:{PORT}/", settle=10.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 120)
            await asyncio.sleep(3.0)
            d = json.loads(str(await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('input')).map(function(x,i){
                     return {i: i, type: x.type, ph: x.placeholder||'', cls: x.className||'',
                             parent: (x.parentElement && x.parentElement.className)||''};
                   }))"""
            )))
            print("输入框清单:")
            for x in d:
                print("  ", x)

            # 尝试 keyup.enter
            r = await b.eval(
                """(() => {
                  const inp = document.querySelector('input[type=search], input[placeholder*="搜索"]');
                  if (!inp) return 'no-input';
                  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
                  setter.call(inp, '老板翻台');
                  inp.dispatchEvent(new Event('input', {bubbles:true}));
                  inp.dispatchEvent(new KeyboardEvent('keyup', {key:'Enter', bubbles:true}));
                  return 'sent-keyup';
                })()"""
            )
            print("触发:", r)
            await asyncio.sleep(6.0)
            d2 = json.loads(str(await b.eval(
                """JSON.stringify({
                  sr: !!document.querySelector('.sr'),
                  rows: document.querySelectorAll('.sr-row').length,
                  anyResult: document.querySelectorAll('.search-hit,.hit-row,.sr').length,
                  body: (document.body.innerText||'').slice(0,200)
                })"""
            )))
            print("keyup 后:", {k: d2[k] for k in ('sr','rows','anyResult')})
            print("页面文本:", d2["body"][:160].replace("\n"," | "))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
