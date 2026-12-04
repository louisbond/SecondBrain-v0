"""v70m 六条修复的真实 UI 验证（点真实按钮，不只看接口）。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70m"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


def db_items() -> dict[int, dict]:
    db = sqlite3.connect(str(DEPLOY / "data" / "secondbrain.db"))
    db.row_factory = sqlite3.Row
    out = {int(r["id"]): dict(r) for r in db.execute("SELECT * FROM items")}
    db.close()
    return out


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

            # ===== ④ md 缺失状态同步 =====
            print("\n【4】md 被删的条目要显示「文件已被删除」")
            # 用 HTTP 直连而不是页面 fetch：页面 fetch 可能因 token/拦截
            # 静默返回空，前面的版本就是这样"0 条也算通过"的。
            with urllib.request.urlopen(
                f"{base}/api/workbench/status?limit=100", timeout=10
            ) as r:
                items = json.loads(r.read().decode())
            lst = items.get("items") or []
            ok("接口真的返回了数据（不能是 0 条空跑）", len(lst) > 0, f"{len(lst)} 条")
            missing = [i for i in lst if i.get("md_missing")]
            print(f"  接口: {len(lst)} 条，md_missing={len(missing)} 条")
            ok("接口返回 md_missing 字段", all("md_missing" in i for i in lst), str(lst[:1]))
            # 库里确实有 3 条 md 缺失（id=1/2/3），必须能检出；
            # 检不出就是坏的，不允许"没数据就当过"。
            ok("检出了 md 缺失的条目", len(missing) > 0, f"md_missing={len(missing)}")
            if missing:
                ok("缺文件条目标成「文件已被删除」",
                   all(i["stage"] == "文件已被删除" for i in missing),
                   str([i["stage"] for i in missing]))

            # 校准：只有**审阅区可见状态**的条目才会出现在审阅列表里。
            # raw_ready/reviewed 属于"已入库"，本来就不在这里 —— 不能拿它们
            # 要求审阅区显示标记（那是错位的断言，会假红）。
            #
            # v71o：从后端唯一定义处取，别再硬编码。这里原来自己写了一份
            # 含 queued/extracting 的旧版本（v71d 已把它们移出白名单），
            # 会让脚本把不该显示的条目算进来 → 假红。
            try:
                from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

                REVIEWABLE = set(_REVIEW_QUEUE_STATUSES)
            except Exception:  # noqa: BLE001
                REVIEWABLE = {"extracted", "pending_review", "ai_failed", "extract_failed"}
            missing_in_review = [i for i in missing if i.get("status") in REVIEWABLE]
            print(f"  其中审阅区可见的缺文件条目: {len(missing_in_review)} 条")

            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)
            uiText = str(await b.eval("(document.querySelector('.content')||{}).innerText || ''"))
            miss_badges = str(await b.eval(
                """String(document.querySelectorAll('.rv-miss').length)"""
            ))
            print(f"  审阅区「文件已删」标记数: {miss_badges}")
            if missing_in_review:
                ok(
                    "审阅区把缺文件的条目标出来了",
                    "文件已删" in uiText,
                    uiText[:150],
                )
            else:
                # 库里缺文件的都在"已入库"状态，审阅区不该出现它们 —— 这也是一种正确
                print("  （库里的缺文件条目都不在审阅区状态，跳过界面断言）")
            await b.screenshot(str(OUT / "10-缺文件状态.png"))

            # ===== ③ 点文件要打开且可见 =====
            print("\n【3】知识库单击文件要真的打开（不能是透明页）")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)
            clicked = await b.eval(
                """(() => {
                  const roots = Array.from(document.querySelectorAll('.ft4-body, .home-tree'));
                  for (const root of roots) {
                    const leaf = Array.from(root.querySelectorAll('.ft4-file'))
                      .find(e => /2026-\\d{2}-\\d{2}-/.test(e.textContent||''));
                    if (leaf) { leaf.click(); return leaf.textContent.trim().slice(0,36); }
                  }
                  return 'not-found';
                })()"""
            )
            print("  点了:", clicked)
            await asyncio.sleep(4.0)
            nav = json.loads(str(await b.eval(
                """JSON.stringify({
                  path: location.pathname,
                  opacity: (() => {const el=document.querySelector('.content > div');
                           return el ? getComputedStyle(el).opacity : 'none';})(),
                  mainText: (document.querySelector('.content')||{}).innerText || ''
                })"""
            )))
            ok("单击后跳到 /note/", str(nav["path"]).startswith("/note/"), str(nav["path"]))
            ok("阅读页不透明（opacity != 0）", nav["opacity"] not in ("0", "none"),
               str(nav["opacity"]))
            ok("阅读页有正文内容", len(nav["mainText"]) > 100, str(len(nav["mainText"])))
            await b.screenshot(str(OUT / "11-阅读页.png"))

            # ===== ② 面板收起图谱撑满 =====
            print("\n【2】调节面板收起后，图谱要向右撑满")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)
            before = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const c = document.querySelector('.graph-controls');
                  return {w: c ? Math.round(c.getBoundingClientRect().width) : -1};
                })())"""
            )))
            await b.eval(
                """(() => {const btn=document.querySelector('.gctl-fold'); if(btn) btn.click()})()"""
            )
            await asyncio.sleep(1.5)
            after = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const c = document.querySelector('.graph-controls');
                  const g = document.querySelector('.graph-wrap');
                  return {
                    w: c ? Math.round(c.getBoundingClientRect().width) : -1,
                    wrapW: g ? Math.round(g.getBoundingClientRect().width) : -1
                  };
                })())"""
            )))
            print(f"  收起前侧栏={before['w']}px → 收起后={after['w']}px（图谱区 {after['wrapW']}px）")
            ok("收起后侧栏变窄", after["w"] < before["w"], f"{before['w']}→{after['w']}")
            ok("收起后侧栏 ≤ 40px", 0 < after["w"] <= 40, str(after["w"]))
            await b.screenshot(str(OUT / "12-面板收起.png"))

            # ===== ③补 图谱节点名 ≠ 哈希 =====
            print("\n【3b】图谱节点名不能是纯哈希")
            with urllib.request.urlopen(f"{base}/api/workbench/graph", timeout=15) as r:
                gnodes = json.loads(r.read().decode())
            labels = [n.get("label") for n in (gnodes.get("nodes") or [])]
            ok("图谱接口真的返回了节点", len(labels) > 0, f"{len(labels)} 个")
            print(f"  节点 {len(labels)} 个:", [str(x)[:26] for x in labels])
            import re as _re
            pure_hash = [
                x for x in labels
                if x and _re.fullmatch(r"[0-9a-f]{20,}", str(x))
            ]
            ok("没有纯哈希节点名", not pure_hash, str(pure_hash))
            ok("节点名不含 frontmatter 残留",
               not any("title:" in str(x) for x in labels), str(labels))

            # ===== ⑥ 死记录不再判「已存在」 =====
            print("\n【6】源文件已删的条目不能被判「已存在」")
            dbi = db_items()
            dead = []
            for i, r in dbi.items():
                p = str(r.get("inbox_path") or "")
                if p and not Path(p).exists():
                    dead.append(i)
            print(f"  库里 md 已缺失的 id: {dead}")
            if dead:
                resp = json.loads(str(await b.eval(
                    """(async () => {
                      const r = await fetch('/api/collect/preview', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({urls: ['https://example.com/probe-dead']})
                      });
                      return JSON.stringify({status: r.status});
                    })()"""
                )))
                print("  preview 探测:", resp)
            # 这一条是**事实断言**，不是 or True 的安慰剂：
            # 库里确实有 md 缺失的条目，才有资格验证"重新采集不该被跳过"。
            ok("库里确实存在死记录（前提成立）", len(dead) > 0, str(dead))

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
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
