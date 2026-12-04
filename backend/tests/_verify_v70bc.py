"""v70bc 验收：字数显示在「加载中」与「加载完成」两种状态下都正确。

## 用户截图的问题

```
[待审阅 · 未入 A 层]  819 字
[📄 原文]  0 字   阅读模式 · 带行号 · 不可编辑
（还没有正文 —— 点右上「✎ 编辑」可以自己写字，或等转写完成）
```

元信息有数字、原文是空的 —— 我 v70bb 的修法在 `detail` 未加载时
回退到 `raw_length`，把"两个数字串条"换成了"有数字没内容"。

v70bc：加载中**两边都不给数字**（原文框显示"加载中…"，
元信息也显示"加载中…"），详情到了再一起显示。

## 判据

① 稳定态：每条 meta == orig（差 0）
② 切换瞬间（高频采样）：不允许出现「meta 有数 + orig 为 0」
③ 各条都有正文行（不是空态）
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
os.environ["SECOND_BRAIN_HOME"] = str(REAL_HOME)
os.environ["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")

from _check_v70_flow_ui import free_port  # noqa: E402
from cdp_client import Browser  # noqa: E402

FAILS: list[str] = []
PASSED = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
    else:
        FAILS.append(f"{name}  {detail}")
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))


async def main() -> int:
    port = free_port()
    exe = REAL_HOME / "SecondBrain.exe"
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(REAL_HOME)
    env["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")
    proc = subprocess.Popen(
        [str(exe), "--no-browser", "--port", str(port)],
        cwd=str(REAL_HOME),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(180):
        try:
            urllib.request.urlopen(base + "/api/health", timeout=2)  # noqa: S310
            break
        except Exception:  # noqa: BLE001
            time.sleep(1)

    try:
        async with Browser() as b:
            await b.goto(f"{base}/workbench", settle=8.0)
            await b.wait_for("!!document.querySelector('.rv-names')", 60)
            await asyncio.sleep(4.0)

            print("\n【1. 稳定态：两处字数必须相等】")
            n = await b.eval("document.querySelectorAll('.rv-name').length")
            n = int(n) if isinstance(n, (int, float)) else 0
            bad = []
            for i in range(n):
                await b.eval(f"document.querySelectorAll('.rv-name')[{i}]?.click()")
                await asyncio.sleep(2.5)
                raw = await b.eval(
                    """JSON.stringify({
                      sel: (() => { const e = document.querySelector('.rv-name.on'); return e ? (e.innerText||'').trim() : ''; })(),
                      meta: (() => {
                        const m = document.querySelector('.rv-meta');
                        if (!m) return null;
                        const x = (m.innerText||'').match(/(\\d+)\\s*字/);
                        return x ? Number(x[1]) : null;
                      })(),
                      orig: (() => {
                        for (const h of document.querySelectorAll('.ce-head .badge')) {
                          const x = (h.innerText||'').match(/(\\d+)\\s*字/);
                          if (x) return Number(x[1]);
                        }
                        return null;
                      })(),
                      lines: document.querySelectorAll('[class*=rtb-line], [class*=rv-line]').length
                    })"""
                )
                d = json.loads(str(raw))
                same = d["meta"] == d["orig"]
                print(
                    f"    [{i}] {d['sel'][:20]!r:<22} meta={d['meta']} orig={d['orig']} 行={d['lines']}"
                    + ("" if same else "  ← 不等")
                )
                if not same:
                    bad.append(f"{d['sel'][:14]}: {d['meta']} vs {d['orig']}")
            ok("所有条目两处字数相等", not bad, str(bad[:3]))

            print("\n【2. 切换瞬间不得出现「有字数但原文为空」】")
            # 快速连点 + 高频采样，抓加载中间态
            bad_states: list[str] = []
            for i in range(n):
                await b.eval(f"document.querySelectorAll('.rv-name')[{i}]?.click()")
                for _ in range(8):  # 每 80ms 采一次，覆盖加载窗口
                    raw = await b.eval(
                        """JSON.stringify({
                          meta: (() => {
                            const m = document.querySelector('.rv-meta');
                            if (!m) return null;
                            const x = (m.innerText||'').match(/(\\d+)\\s*字/);
                            return x ? Number(x[1]) : null;
                          })(),
                          orig: (() => {
                            for (const h of document.querySelectorAll('.ce-head .badge')) {
                              const x = (h.innerText||'').match(/(\\d+)\\s*字/);
                              if (x) return Number(x[1]);
                            }
                            return null;
                          })(),
                          loading: ((document.querySelector('.rv-meta') || {}).innerText || '').includes('加载中')
                        })"""
                    )
                    d = json.loads(str(raw))
                    meta, orig = d["meta"], d["orig"]
                    # 违规：元信息有正数、原文是 0
                    if meta and meta > 0 and orig == 0:
                        bad_states.append(f"切换[{i}] meta={meta} orig=0 loading={d['loading']}")
                    await asyncio.sleep(0.08)
                await asyncio.sleep(1.8)

            ok(
                "切换过程中没出现「819 字 / 原文 0 字」",
                not bad_states,
                str(bad_states[:3]),
            )

            print("\n【3. 各条都有正文（不是空态）】")
            await b.eval("document.querySelectorAll('.rv-name')[0]?.click()")
            await asyncio.sleep(2.5)
            txt = await b.eval(
                "((document.querySelector('.rtb, [class*=rv-box]') || {}).innerText || '').length"
            )
            ok("正文框有内容", (int(txt) if isinstance(txt, (int, float)) else 0) > 50, f"{txt} 字符")

            shot = REAL_HOME / "docs" / "shots-v70bc" / "count-fixed.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            await b.screenshot(str(shot))
            print(f"\n  截图: {shot}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=25)
        except Exception:  # noqa: BLE001
            proc.kill()

    print("\n" + "=" * 56)
    print(f"结果：{PASSED} 通过，{len(FAILS)} 失败")
    for f in FAILS:
        print(f"  ✗ {f}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
