"""v70n 验证：双击打开、图谱标签、按钮样式。"""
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70n"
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
            await b.goto(f"{base}/", settle=7.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)

            # ---- 单击：不该跳转 ----
            print("\n【1】单击只聚焦（不打开），双击才打开")
            await b.eval(
                """(() => {
                  const leaf = document.querySelector('.ft4-file');
                  if (leaf) leaf.click();
                })()"""
            )
            await asyncio.sleep(2.0)
            after_click = str(await b.eval("location.pathname"))
            print(f"  单击后 path = {after_click}")
            ok("单击不跳转（仍是整合区）", not after_click.startswith("/note/"), after_click)

            # ---- 双击：必须打开且有内容 ----
            dbl = await b.eval(
                """(() => {
                  const leaves = Array.from(document.querySelectorAll('.ft4-file'))
                    .filter(e => /2026-\\d{2}-\\d{2}-/.test(e.textContent||''));
                  if (!leaves.length) return 'no-file';
                  const leaf = leaves[0];
                  leaf.dispatchEvent(new MouseEvent('dblclick',
                    {bubbles: true, cancelable: true}));
                  return leaf.textContent.trim().slice(0, 34);
                })()"""
            )
            print(f"  双击了: {dbl}")
            await asyncio.sleep(4.0)
            info = json.loads(str(await b.eval(
                """JSON.stringify({
                  path: location.pathname,
                  opacity: (() => {const el=document.querySelector('.content > div');
                           return el ? getComputedStyle(el).opacity : 'none';})(),
                  mainText: (document.querySelector('.content')||{}).innerText || ''
                })"""
            )))
            ok("双击跳到 /note/", str(info["path"]).startswith("/note/"), str(info["path"]))
            ok("阅读页不透明", info["opacity"] not in ("0", "none"), str(info["opacity"]))
            ok("阅读页有正文", len(info["mainText"]) > 80, str(len(info["mainText"])))
            await b.screenshot(str(OUT / "01-双击打开.png"))

            # ---- 图谱标签：节点数与标签数一致 ----
            print("\n【2】图谱每个节点都要有标签")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)
            # 直连取数据（页面内 fetch 在个别环境下拿不到 token，会静默空）
            with urllib.request.urlopen(
                f"{base}/api/workbench/graph", timeout=15
            ) as _r:
                _g = json.loads(_r.read().decode())
            g = {
                "nodes": len(_g.get("nodes") or []),
                "statsNotes": (_g.get("stats") or {}).get("notes", -1),
                "labels": [str(n.get("label") or "") for n in (_g.get("nodes") or [])],
            }
            print(f"  节点 {g['nodes']} 个，stats.notes={g['statsNotes']}")
            print(f"  标签: {[x[:22] for x in g['labels']]}")
            ok("节点数 == stats.notes", g["nodes"] == g["statsNotes"],
               f"{g['nodes']} vs {g['statsNotes']}")
            ok("每个节点都有非空标签", all(x.strip() for x in g["labels"]),
               str([x for x in g["labels"] if not x.strip()]))
            await b.screenshot(str(OUT / "02-图谱标签.png"))

            # ---- 按钮样式 ----
            print("\n【4】稿件入库按钮样式")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('原创区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)
            btn = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const bs = Array.from(document.querySelectorAll('button'));
                  const t = bs.find(x => x.textContent.includes('稿件入库'));
                  if (!t) return {found: false};
                  const cs = getComputedStyle(t);
                  return {
                    found: true,
                    text: t.textContent.trim(),
                    cls: String(t.className),
                    bg: cs.backgroundColor
                  };
                })())"""
            )))
            print(f"  按钮: {btn}")
            if btn.get("found"):
                ok("按钮是 btn primary 样式", "primary" in str(btn.get("cls")), str(btn.get("cls")))
                ok("按钮文案含「稿件入库」", "稿件入库" in str(btn.get("text")), str(btn.get("text")))
            else:
                ok("原创区有「稿件入库」按钮", False, "没找到")
            await b.screenshot(str(OUT / "03-稿件入库按钮.png"))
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
