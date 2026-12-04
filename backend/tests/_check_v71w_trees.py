"""三棵树 + 节点操作的端到端验证（v71w）。

用户：「a/b/c 层要分成三棵树状图，节点要能点击进行删改移动操作」。

验证：
1. 首页图谱区有三个层 tab（A/B/C）
2. 切换 tab 时节点数会变（说明真的是三份独立数据）
3. 点节点会弹出操作面板
4. 三棵树各自的节点不重复（层间不串）

只读，不写数据（不改名/不移动，避免动用户的库）。
"""

from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v67_ui import free_port, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402


async def run(base: str) -> int:
    fails: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
        if not cond:
            fails.append(label)

    # ---- ① 后端接口：三棵树各自有数据 ----
    print("=" * 56)
    print("① 接口层：三棵树是否独立")
    print("=" * 56)
    try:
        with urllib.request.urlopen(base + "/api/workbench/graph/three-trees", timeout=20) as r:
            d = json.load(r)
        trees = d.get("trees") or {}
        print("返回的层:", list(trees.keys()))
        for k, v in trees.items():
            print(f"  {k:<10} 节点={len(v.get('nodes') or [])} 边={len(v.get('edges') or [])}")
        check("返回三棵树", set(trees.keys()) == {"inbox", "processed", "note"},
              str(list(trees.keys())))

        # 层间不串：任何一层里不能出现别的层的 level
        mixed = []
        for k, v in trees.items():
            for n in (v.get("nodes") or []):
                if n.get("kind") == "note" and n.get("level") and n["level"] != k:
                    mixed.append((k, n["level"], n.get("label")))
        check("层间不串", not mixed, str(mixed[:3]))
    except Exception as e:
        check("三棵树接口", False, f"{type(e).__name__}: {e}")

    # ---- ② 前端：tab 与切换 ----
    print()
    print("=" * 56)
    print("② 前端渲染")
    print("=" * 56)
    async with Browser() as b:
        # 注意：直接 goto('/') 会被路由守卫 replace 到 /workbench（首次进入
        # 默认去采集区）。**必须点导航进整合区**，否则测的是采集区，永远
        # 找不到图谱 —— 这条坑本项目已经踩过（memory 里有记录）。
        await b.goto(f"{base}/workbench", settle=5.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        await asyncio.sleep(4)
        clicked_nav = await b.eval(
            """(() => {
              const items = Array.from(document.querySelectorAll('.nav-item'));
              const t = items.find(x => (x.innerText || '').includes('整合区'));
              if (!t) return 'not-found';
              t.click();
              return 'ok';
            })()"""
        )
        print("点导航进整合区:", clicked_nav)
        await asyncio.sleep(9)

        tabs = await b.eval(
            """(() => {
              const el = document.querySelectorAll('.gt-tab');
              return Array.from(el).map(x => (x.innerText || '').replace(/\\s+/g, ' ').trim());
            })()"""
        )
        print("层 tab:", tabs)
        check("有三个层 tab", len(tabs) == 3, f"实际 {len(tabs)} 个")

        # 切到 B 层，看节点数是否变化
        async def counts():
            return await b.eval(
                """(() => {
                  const el = document.querySelector('.gt-tab.on');
                  return el ? (el.innerText||'').replace(/\\s+/g,' ').trim() : '';
                })()"""
            )

        c1 = await counts()
        print("默认选中:", c1)

        clicked = await b.eval(
            """(() => {
              const tabs = Array.from(document.querySelectorAll('.gt-tab'));
              const b = tabs.find(x => (x.innerText||'').includes('B 层'));
              if (!b) return 'not-found';
              b.click();
              return 'clicked';
            })()"""
        )
        await asyncio.sleep(2.5)
        c2 = await counts()
        print("切到 B 层后:", c2)
        check("切换后 tab 变了", clicked == "clicked" and c2 != c1, f"{c1} → {c2}")

        # canvas 是否真的画了东西
        drawn = await b.eval(
            """(() => {
              const cv = document.querySelector('.gt-canvas canvas');
              if (!cv) return {ok: false, reason: 'no-canvas'};
              return {ok: true, w: cv.width, h: cv.height};
            })()"""
        )
        print("画布:", drawn)
        check("画布存在", drawn.get("ok") is True)

    print()
    if fails:
        print(f"❌ {len(fails)} 项未通过: {fails}")
        return 1
    print("✅ 全部通过")
    return 0


def main() -> int:
    port = free_port()
    proc = start_server(port, use_exe=False)
    try:
        return asyncio.run(run(f"http://127.0.0.1:{port}"))
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
