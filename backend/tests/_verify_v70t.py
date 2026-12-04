"""v70t 验证：统一确认弹窗的实际外观与行为。"""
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70t"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    base = f"http://127.0.0.1:{PORT}"
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    else:
        print("服务没起来")
        return 1
    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)

            # 走真实入口：在采集区点「🗑 删除」，应弹出统一样式的确认框
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)
            clicked = await b.eval(
                """(() => {
                  const btns = Array.from(document.querySelectorAll('button'));
                  const d = btns.find(x => x.textContent.includes('删除'));
                  if (!d) return 'no-btn';
                  d.click();
                  return 'clicked';
                })()"""
            )
            print("  点删除按钮:", clicked)
            await asyncio.sleep(1.5)

            d = json.loads(str(await b.eval(
                """JSON.stringify({
                  mask: !!document.querySelector('.cd-mask'),
                  title: (() => {
                    const el = document.querySelector('.cd-title');
                    return el ? el.textContent.trim() : '';
                  })(),
                  lines: Array.from(document.querySelectorAll('.cd-line'))
                    .map(x => x.textContent.trim()),
                  okText: (() => {
                    const el = document.querySelector('.cd-ok');
                    return el ? el.textContent.trim() : '';
                  })(),
                  okIsDanger: (() => {
                    const el = document.querySelector('.cd-ok');
                    return el ? el.classList.contains('cd-danger') : false;
                  })(),
                  maskBg: (() => {
                    const el = document.querySelector('.cd-mask');
                    return el ? getComputedStyle(el).backgroundColor : '';
                  })(),
                  boxBg: (() => {
                    const el = document.querySelector('.cd-box');
                    return el ? getComputedStyle(el).backgroundColor : '';
                  })(),
                  hasNative: typeof window.confirm === 'function'
                    && String(window.confirm).includes('[native code]')
                })"""
            )))
            print(f"  弹窗存在: {d['mask']}")
            print(f"  标题: {d['title']!r}")
            print(f"  正文行: {d['lines']}")
            print(f"  确认按钮: {d['okText']!r}（红色={d['okIsDanger']}）")
            print(f"  遮罩: {d['maskBg']}  弹窗底色: {d['boxBg']}")

            ok("弹窗渲染出来了", d["mask"])
            # 标题要说明"在删什么"，不能是泛泛的「确认操作」
            ok("标题具体（不是「确认操作」）", d["title"] != "确认操作" and len(d["title"]) > 2, d["title"])
            # 删除预览必须真的列出来（这是原生 confirm 做不到的）
            non_empty = [x for x in d["lines"] if x.strip()]
            ok("删除预览有实质内容", len(non_empty) >= 2, str(non_empty))
            ok("预览说明了后果", any("不可恢复" in x or "删掉" in x for x in non_empty), str(non_empty))
            ok("危险操作用红色按钮", d["okIsDanger"])
            # 深色主题：弹窗底色不能是白的
            box_bg = d["boxBg"]
            ok("弹窗是深色（不是白框）", not box_bg.startswith("rgb(255"), box_bg)

            await b.screenshot(str(OUT / "01-确认弹窗.png"))

            # Esc 关闭
            await b.eval(
                """document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))"""
            )
            await asyncio.sleep(1.0)
            gone = str(await b.eval("String(document.querySelectorAll('.cd-mask').length)"))
            ok("Esc 能关闭", gone == "0", f"还剩 {gone} 个")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    if FAILS:
        print(f"✗ {len(FAILS)} 项失败：{FAILS}")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
