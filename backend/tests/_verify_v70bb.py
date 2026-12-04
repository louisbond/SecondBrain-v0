"""v70bb 验收：字数同源 + 保留音频禁用。

## 验两件事

### 1. 元信息字数与原文框字数必须一致

用户截图：元信息「2911 字」、原文框「473 字」—— 两个不同条目的数字。
根因是它们走两条独立异步链路（列表轮询 vs 详情请求）。

修法：元信息改用 `shownCharCount`（有正文时用 `detailBody` 的长度），
与原文框**同一个字符串**。

### 2. 纯文章链接时「保留音频」必须禁用

后端 `should_transcribe` 只在 `collect_audio and media_available` 时转写，
纯文章没有媒体直链 → 勾了也没用。前端据此置灰。

## 判据

① 逐个点胶囊，元信息字数与原文框字数**差 ≤ 100**（md 标题行余量）
② 输入纯文章链接 → checkbox disabled=true
③ 输入 B 站链接 → checkbox disabled=false
④ 清空输入 → 保持可点（还没输入不预判）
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

            print("\n【1. 元信息字数 = 原文框字数】")
            n = await b.eval("document.querySelectorAll('.rv-name').length")
            n = int(n) if isinstance(n, (int, float)) else 0
            bad: list[str] = []
            for i in range(n):
                await b.eval(f"document.querySelectorAll('.rv-name')[{i}]?.click()")
                await asyncio.sleep(2.2)
                raw = await b.eval(
                    """JSON.stringify({
                      sel: (() => { const e = document.querySelector('.rv-name.on'); return e ? (e.innerText||'').trim() : ''; })(),
                      meta: (() => {
                        const m = document.querySelector('.rv-meta');
                        if (!m) return '';
                        const x = (m.innerText||'').match(/(\\d+)\\s*字/);
                        return x ? x[1] : '';
                      })(),
                      orig: (() => {
                        for (const h of document.querySelectorAll('.ce-head .badge')) {
                          const x = (h.innerText||'').match(/(\\d+)\\s*字/);
                          if (x) return x[1];
                        }
                        return '';
                      })()
                    })"""
                )
                d = json.loads(str(raw))
                meta = int(d["meta"]) if str(d["meta"]).isdigit() else -1
                orig = int(d["orig"]) if str(d["orig"]).isdigit() else -1
                if meta < 0 or orig < 0:
                    print(f"    点击[{i}] 拿不到字数（meta={d['meta']} orig={d['orig']}）")
                    continue
                diff = abs(meta - orig)
                flag = "" if diff <= 100 else "  ← 不一致"
                print(
                    f"    点击[{i}] {d['sel'][:20]!r:<22} 元信息={meta:<6} 原文={orig:<6} 差={diff}{flag}"
                )
                if diff > 100:
                    bad.append(f"{d['sel'][:16]}: {meta} vs {orig}")
            ok("所有条目的两处字数一致", not bad, str(bad[:3]))

            print("\n【2. 「保留音频」按输入禁用】")
            await b.goto(f"{base}/workbench", settle=5.0)
            await asyncio.sleep(3.0)

            async def audio_state() -> dict:
                raw = await b.eval(
                    """JSON.stringify((() => {
                      const lab = document.querySelector('.audio-toggle');
                      if (!lab) return {found: false};
                      const inp = lab.querySelector('input[type=checkbox]');
                      return {
                        found: true,
                        disabled: !!(inp && inp.disabled),
                        cls: lab.className || '',
                        title: lab.getAttribute('title') || ''
                      };
                    })())"""
                )
                return json.loads(str(raw))

            # ① 清空输入
            await b.eval(
                """(() => {
                  const ta = document.querySelector('textarea');
                  if (ta) { ta.value = ''; ta.dispatchEvent(new Event('input', {bubbles:true})); }
                  return 1;
                })()"""
            )
            await asyncio.sleep(1.2)
            s0 = await audio_state()
            ok("清空输入时开关仍可点（不预判）", s0.get("found") and not s0.get("disabled"), str(s0))

            # ② 纯文章链接
            await b.eval(
                """(() => {
                  const ta = document.querySelector('textarea');
                  ta.value = 'https://mp.weixin.qq.com/s/abcdefg';
                  ta.dispatchEvent(new Event('input', {bubbles:true}));
                  return 1;
                })()"""
            )
            await asyncio.sleep(1.5)
            s1 = await audio_state()
            ok("纯文章链接 → 禁用", s1.get("found") and s1.get("disabled") is True, str(s1))
            ok(
                "禁用时 title 说明了原因",
                "没有音频" in str(s1.get("title")) or "不起作用" in str(s1.get("title")),
                str(s1.get("title"))[:60],
            )

            # ③ B 站链接
            await b.eval(
                """(() => {
                  const ta = document.querySelector('textarea');
                  ta.value = 'https://www.bilibili.com/video/BV15dVW6FEZq';
                  ta.dispatchEvent(new Event('input', {bubbles:true}));
                  return 1;
                })()"""
            )
            await asyncio.sleep(1.5)
            s2 = await audio_state()
            ok("B 站链接 → 可点", s2.get("found") and s2.get("disabled") is False, str(s2))

            # ④ 抖音短链
            await b.eval(
                """(() => {
                  const ta = document.querySelector('textarea');
                  ta.value = 'https://v.douyin.com/abc123/';
                  ta.dispatchEvent(new Event('input', {bubbles:true}));
                  return 1;
                })()"""
            )
            await asyncio.sleep(1.5)
            s3 = await audio_state()
            ok("抖音链接 → 可点", s3.get("found") and s3.get("disabled") is False, str(s3))

            shot = REAL_HOME / "docs" / "shots-v70bb" / "audio-disabled.png"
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
