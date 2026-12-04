"""批次 1 真机 UI 验证：AND 优先与单字数字过滤在界面上的实际效果。

· 搜「老板翻台」→ 应只出 1 条（改动前 2 条，含无关的「这是我的3位」）
· 搜虚构词 → 应显示空态文案，零控制台错误
· 搜「我的3位」→ 不应因为「3」而把无关文档拉进来
"""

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
OUT = BACKEND.parent / "docs" / "shots-batch1"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


def health(t: int = 2) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=t):
            return True
    except Exception:
        return False


async def search_ui(b: Browser, kw: str, wait: float = 6.0) -> dict:
    """在真实搜索框里输入并回车，返回渲染结果。"""
    await b.eval(
        """(() => {
          // 整合区的搜索框是 input[type=text]（HomeView.vue:212，绑定 @keydown.enter）
          const inp = document.querySelector('.home-search-row input[type=text]')
                   || document.querySelector('input[type=text]');
          if (!inp) return 'no-input';
          inp.focus();
          const setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value').set;
          setter.call(inp, KW);
          inp.dispatchEvent(new Event('input', {bubbles: true}));
          inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
          return 'ok';
        })()""".replace("KW", json.dumps(kw, ensure_ascii=False))
    )
    await asyncio.sleep(wait)
    return json.loads(str(await b.eval(
        """JSON.stringify({
          rows: document.querySelectorAll('.sr-row').length,
          empty: !!document.querySelector('.sr-empty'),
          text: (document.querySelector('.sr') || {}).innerText || ''
        })"""
    )))


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    for _ in range(240):
        if health():
            break
        time.sleep(0.5)
    else:
        print("服务没起来")
        proc.terminate()
        return 1
    print("服务就绪")

    try:
        async with Browser() as b:
            await b.goto(f"http://127.0.0.1:{PORT}/", settle=10.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 120)
            await asyncio.sleep(3.0)
            # 搜索框在「整合区」，首页默认是看板
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(4.0)

            print("\n【1】搜「老板翻台」——应只 1 条")
            d = await search_ui(b, "老板翻台")
            print(f"  渲染 {d['rows']} 条；文本片段: {d['text'][:60]!r}")
            ok("「老板翻台」只返回 1 条", d["rows"] == 1, f"实际 {d['rows']} 条")

            print("\n【2】搜「我的3位」——不能因「3」拉进无关文档")
            d = await search_ui(b, "我的3位")
            print(f"  渲染 {d['rows']} 条；文本片段: {d['text'][:60]!r}")
            ok("「我的3位」结果不含无关项", d["rows"] <= 2, f"实际 {d['rows']} 条")

            print("\n【3】搜虚构词——应显示空态")
            d = await search_ui(b, "qqqwwweee不存在xyz")
            print(f"  渲染 {d['rows']} 条，空态={d['empty']}")
            ok("虚构词显示空态文案", d["empty"], f"rows={d['rows']}")

            print("\n【4】控制台无错误")
            errs = getattr(b, "console_errors", []) or []
            ok("零控制台错误", not errs, str(errs[:2]))

            await b.screenshot(str(OUT / "batch1-search.png"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except Exception:
            proc.kill()

    print()
    print("通过" if not FAILS else f"失败 {len(FAILS)} 项:")
    for f in FAILS:
        print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
