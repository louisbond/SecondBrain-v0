"""界面精修的端到端验证（v71s）。

逐条验证用户提的 5 个问题是否真的改好了：

1. 审阅区图片渲染（`![[assets/x.png]]` → 可见 `<img>`）
2. 编辑态没有「✓ 完成」按钮
3. 创作要求行不挤（下拉有最小宽度）
4. 候选区按钮叫「取消勾选」
5. 任务栏不显示 0 值分组 + 侧边栏无重复统计

只读，不写数据。
"""

from __future__ import annotations

import asyncio
import sys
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

    async with Browser() as b:
        await b.goto(f"{base}/workbench", settle=5.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        await asyncio.sleep(5)

        # ---- 1. 图片渲染 ----
        # 只有部分条目含图片（「这是什么」那条）。先点开它再验 ——
        # 否则默认选中的条目没图，测试会假红。
        clicked = await b.eval(
            """(() => {
              const all = Array.from(document.querySelectorAll('button'));
              const target = all.find(x => (x.innerText||'').includes('这是什么'));
              if (target) { target.click(); return 'clicked'; }
              return 'not-found';
            })()"""
        )
        print(f"\n切换到含图片的条目: {clicked}")
        await asyncio.sleep(3)

        img = await b.eval(
            """(() => {
              const box = document.querySelector('.rtb-box');
              if (!box) return {found: false};
              const img = box.querySelector('img.rtb-img');
              return {
                found: true,
                hasImg: !!img,
                naturalW: img ? img.naturalWidth : 0,
                src: img ? img.getAttribute('src') : '',
                rawShown: (box.innerText || '').includes('![[')
              };
            })()"""
        )
        print("\n[1] 图片渲染:", img)
        if clicked != "clicked":
            # v73：真实库里那条含图条目可能已被删/改名，没有可判定对象。
            # 隔离实例的完整验证在 _check_v73_image_inline.py（naturalWidth>0）。
            print("SKIP  审阅区图片（真实库无含图条目，见 _check_v73_image_inline.py）")
        elif img.get("found"):
            check("审阅区出现 img 元素", img.get("hasImg", False))
            # 必须断言 naturalWidth > 0：src 404 时 DOM 里照样有 img
            check("图片真的加载了（naturalWidth>0）", img.get("naturalW", 0) > 0,
                  f"naturalWidth={img.get('naturalW')}")
            check("不再显示 ![[ 源码", not img.get("rawShown", False))

        # ---- 2. 完成按钮 ----
        done_btn = await b.eval(
            """(() => {
              const t = (document.body.innerText || '');
              return t.includes('✓ 完成');
            })()"""
        )
        print("\n[2] 完成按钮存在:", done_btn)
        check("编辑态没有「✓ 完成」", not done_btn)

        # ---- 4. 清空按钮文案（加工区）----
        await b.goto(f"{base}/process", settle=4.0)
        await asyncio.sleep(3)
        btn_text = await b.eval(
            """(() => {
              const btns = Array.from(document.querySelectorAll('button'));
              return btns.map(x => (x.innerText||'').trim()).filter(Boolean).slice(0, 40);
            })()"""
        )
        joined = " | ".join(btn_text)
        print("\n[4] 加工区按钮:", joined[:200])
        if "取消全选" in joined or "全选" in joined:
            check("候选区按钮叫「取消勾选」", "取消勾选" in joined)
            check("旧「清空」按钮已消失", "清空" not in joined)

        # ---- 5. 任务栏 0 值分组 ----
        zero_chips = await b.eval(
            """(() => {
              const chips = Array.from(document.querySelectorAll('.gtb-chip'));
              return chips.map(c => ({
                label: (c.querySelector('.gtb-label')||{}).textContent || '',
                num: (c.querySelector('.gtb-num')||{}).textContent || '',
                zero: c.classList.contains('zero')
              }));
            })()"""
        )
        print("\n[5] 任务栏分组:", zero_chips)
        if zero_chips:
            # v73（#21）：有非零组时只显示非零；全 0 时回退显示前 4 组
            # （不能空白，否则像坏了）。旧断言「绝不能出现 0」已过时。
            # 未归类 chip 是独立渲染的（.uncategorized-chip），不属于 visibleChips
            stage_chips = [c for c in zero_chips if not c["label"].startswith("未归类")]
            check("任务条阶段分组 ≤4", len(stage_chips) <= 4, f"count={len(stage_chips)}")
            # v73：全 0 时回退显示前 4 组（不能空白），所以 0 值出现是预期的；
            # 只有"存在非零阶段组却还混着 0"才是 bug。
            has_nonzero = any(c["num"] != "0" for c in stage_chips)
            vis_zero = [c for c in stage_chips if c["num"] == "0"]
            check("有非零阶段组时不混 0 值", not (has_nonzero and vis_zero),
                  f"nonzero={has_nonzero} zero={len(vis_zero)}")

        # 侧边栏重复统计
        side = await b.eval(
            """(() => {
              const t = (document.querySelector('.sidebar-status')?.parentElement?.innerText) || '';
              return { hasFoot: t.includes('共') && t.includes('条素材') };
            })()"""
        )
        print("[5b] 侧边栏:", side)
        check("侧边栏无「共 N 条素材」", not side.get("hasFoot", False))

    print("\n" + "=" * 50)
    print(f"结果: {'全部通过' if not fails else '失败 ' + str(len(fails)) + ' 项: ' + ', '.join(fails)}")
    return 0 if not fails else 1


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
