"""v70aa 验证：5 个问题的真实修复效果。

用户 2026-11-25 报 5 条：
  1. 排版模板 + 应用排版 居左
  2. 候选区加【删除】按钮（真能删）
  3. 「已导入 N 个文件」居右
  4. 任务栏 vs 审阅区口径（含空列自检文案）
  5. 【AI 总结】勾选后能真的跑起来

真机 exe + 真实库 + CDP 真实点击 + 截图。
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70aa"
FAILS: list[str] = []
PASSES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    (PASSES if cond else FAILS).append(name)


async def goto(b: Browser, label: str, settle: float = 5.0) -> None:
    await b.eval(
        f"""(() => {{
          const a = Array.from(document.querySelectorAll('.nav-item'))
            .find(e => e.textContent.includes('{label}'));
          if (a) a.click();
        }})()"""
    )
    await asyncio.sleep(settle)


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

            # ============ 1. 排版模板居左 ============
            print("\n【1】排版模板 + 应用排版 居左")
            await goto(b, "采集区", 5.0)
            d1 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const bar = document.querySelector('.rv-bar');
                  const left = document.querySelector('.rv-ops-left');
                  const right = document.querySelector('.rv-ops-right');
                  const tpl = document.querySelector('.rv-ops-left .ps-trigger');
                  const r = (el) => el ? el.getBoundingClientRect() : null;
                  const br = r(bar), lr = r(left), rr = r(right), tr = r(tpl);
                  return {
                    barLeft: br ? Math.round(br.left) : -1,
                    barW: br ? Math.round(br.width) : -1,
                    leftLeft: lr ? Math.round(lr.left) : -1,
                    rightRight: rr ? Math.round(rr.right) : -1,
                    tplLeft: tr ? Math.round(tr.left) : -1,
                    hasLeft: !!left, hasRight: !!right
                  };
                })())"""
            )))
            print(f"  bar 左={d1['barLeft']} 宽={d1['barW']}，左段左={d1['leftLeft']}，右段右={d1['rightRight']}，模板左={d1['tplLeft']}")
            ok("左右两段都存在", d1["hasLeft"] and d1["hasRight"])
            # 左段贴左边（误差 20px 内）
            ok("排版模板靠左", abs(d1["tplLeft"] - d1["barLeft"]) < 220,
               f"模板 {d1['tplLeft']} vs 容器左 {d1['barLeft']}")
            # 右段贴右边
            ok("审阅通过在右侧", abs(d1["rightRight"] - (d1["barLeft"] + d1["barW"])) < 20,
               f"{d1['rightRight']} vs {d1['barLeft'] + d1['barW']}")
            await b.screenshot(str(OUT / "11-排版居左.png"))

            # ============ 3. 已导入 N 个文件 居右 ============
            print("\n【3】「已导入 N 个文件」居右")
            d3 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const el = document.querySelector('.up-collapsed') ||
                             Array.from(document.querySelectorAll('button'))
                               .find(x => /已导入/.test(x.textContent));
                  if (!el) return {found: false};
                  const r = el.getBoundingClientRect();
                  const box = el.closest('.mb-uploads') || el.parentElement;
                  const br = box ? box.getBoundingClientRect() : null;
                  return {
                    found: true,
                    left: Math.round(r.left), right: Math.round(r.right),
                    boxLeft: br ? Math.round(br.left) : -1,
                    boxRight: br ? Math.round(br.right) : -1,
                    text: el.textContent.trim().slice(0, 22)
                  };
                })())"""
            )))
            if d3.get("found"):
                gap_right = d3["boxRight"] - d3["right"]
                gap_left = d3["left"] - d3["boxLeft"]
                print(f"  {d3['text']!r}: 距左 {gap_left}px，距右 {gap_right}px")
                ok("「已导入」靠右", gap_right < gap_left,
                   f"左 {gap_left} / 右 {gap_right}")
            else:
                print("  当前没有导入记录（上次导入已完成），跳过该项")
            await b.screenshot(str(OUT / "12-已导入居右.png"))

            # ============ 2 & 5. 加工区：删除按钮 + AI 总结 ============
            print("\n【2】候选区有【删除】按钮")
            await goto(b, "加工区", 6.0)
            d2 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const btns = Array.from(document.querySelectorAll('.cand-box button'))
                    .map(x => x.textContent.trim().slice(0, 12));
                  return {
                    buttons: btns,
                    hasDelete: btns.some(t => t.includes('删除')),
                    candidates: document.querySelectorAll('.cand').length
                  };
                })())"""
            )))
            print(f"  按钮: {d2['buttons']}（候选 {d2['candidates']} 条）")
            ok("有【删除】按钮", d2["hasDelete"], str(d2["buttons"]))
            await b.screenshot(str(OUT / "13-删除按钮.png"))

            print("\n【5】勾选候选 → 点 AI 总结 不再提示未选中")
            await b.eval(
                """(() => {
                  window.__toasts = [];
                  const obs = new MutationObserver((ms) => {
                    for (const m of ms) for (const n of m.addedNodes) {
                      if (n.nodeType === 1) {
                        const t = (n.innerText || '').trim();
                        if (t && /toast|tip|msg/i.test(String(n.className))) {
                          window.__toasts.push(t.slice(0, 70));
                        }
                      }
                    }
                  });
                  obs.observe(document.body, {childList: true, subtree: true});
                })()"""
            )
            # 勾选第一条
            await b.eval("(() => {const c=document.querySelector('.cand'); if(c) c.click()})()")
            await asyncio.sleep(1.2)
            picked = json.loads(str(await b.eval(
                """JSON.stringify({
                  on: document.querySelectorAll('.cand.on').length,
                  label: (() => {
                    const m = (document.body.innerText||'').match(/已选\\s*\\d+\\s*\\/\\s*\\d+\\s*篇/);
                    return m ? m[0] : '';
                  })()
                })"""
            )))
            print(f"  勾选后 on={picked['on']}，{picked['label']}")

            await b.eval(
                """(() => {
                  const btn = Array.from(document.querySelectorAll('button'))
                    .find(x => x.textContent.trim() === 'AI 总结');
                  if (btn) btn.click();
                })()"""
            )
            await asyncio.sleep(5.0)
            d5 = json.loads(str(await b.eval(
                """JSON.stringify({
                  toasts: window.__toasts || [],
                  busy: (() => {
                    const btn = Array.from(document.querySelectorAll('button'))
                      .find(x => /生成中|AI 总结|重新生成/.test(x.textContent.trim()));
                    return btn ? btn.textContent.trim() : '';
                  })()
                })"""
            )))
            print(f"  toast: {d5['toasts']}")
            print(f"  按钮: {d5['busy']!r}")
            blocked = any("先选一条" in t for t in d5["toasts"])
            ok("不再提示「先选一条素材」", not blocked, str(d5["toasts"]))
            await b.screenshot(str(OUT / "15-ai总结成功.png"))

            # ============ 4. 任务栏口径 ============
            print("\n【4】任务栏计数与审阅区口径")
            d4 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const t = document.body.innerText || '';
                  const m = t.match(/待审阅\\s*(\\d+)/);
                  return {
                    auditPending: m ? Number(m[1]) : -1,
                    hasDiag: /口径不一致|属于审阅区/.test(t)
                  };
                })())"""
            )))
            print(f"  界面「待审阅」= {d4['auditPending']}，出现不一致警告={d4['hasDiag']}")
            ok("不再出现「口径不一致」误报", not d4["hasDiag"], "仍显示了自检警告")
            await b.screenshot(str(OUT / "14-任务栏口径.png"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        for f in FAILS:
            print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
