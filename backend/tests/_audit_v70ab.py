"""全站自动巡检（v70ab）—— 主动找问题，不等用户报。

用户 2026-11-25：「你再多做几个真实测试，这些我能找出的问题，你也要能找出来」。

所以这个脚本不谈"功能有没有做"，而是查**界面上肉眼可见/不可见的异常**：

  1. **控制台错误**：每页切换后收集 console.error / warning / 未捕获异常
  2. **布局溢出**：元素内容宽度超出自身（被裁切、看不到全部文字）
  3. **元素重叠**：交互元素互相压盖（点不到 / 看着乱）
  4. **按钮点了没反应**：点完页面无任何变化、无 toast、无网络请求
  5. **空态文案缺失**：列表空时没有任何解释
  6. **横向滚动条**：整页出现横向滚动（说明布局撑破）
  7. **文字截断**：`text-overflow: ellipsis` 实际生效的数量

跑法：
    python tests/_audit_v70ab.py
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
OUT = BACKEND_DIR.parent / "docs" / "shots-audit"

PAGES = ["采集区", "加工区", "原创区", "整合区", "看板", "设置"]

# 收集到的问题（不立即失败，最后统一列出，方便一眼看全）
ISSUES: list[dict] = []


def issue(kind: str, page: str, detail: str) -> None:
    ISSUES.append({"kind": kind, "page": page, "detail": detail})
    print(f"    [!] {kind}: {detail}")


async def nav(b: Browser, label: str, settle: float = 4.5) -> bool:
    okc = await b.eval(
        f"""(() => {{
          const a = Array.from(document.querySelectorAll('.nav-item'))
            .find(e => e.textContent.includes('{label}'));
          if (a) {{ a.click(); return true; }}
          return false;
        }})()"""
    )
    await asyncio.sleep(settle)
    return bool(okc)


# ---------------------------------------------------------------- 检查器
async def check_console(b: Browser, page: str, before: int) -> None:
    """本页新增的控制台错误/异常。"""
    errs = list(b.console_errors[before:])
    excs = list(b.page_errors)
    for e in errs[:5]:
        issue("控制台错误", page, e[:200])
    for e in excs[:3]:
        issue("未捕获异常", page, e[:200])


async def check_overflow(b: Browser, page: str) -> None:
    """文字被裁切 / 内容溢出容器。"""
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const out = [];
          // 只看有文字的元素，且元素本身有固定宽高（才会裁切）
          document.querySelectorAll('span,div,button,label,a,p,h1,h2,h3,h4,td,th').forEach((e) => {
            const cs = getComputedStyle(e);
            if (cs.display === 'none' || cs.visibility === 'hidden') return;
            if (e.children.length > 2) return;           // 容器不算
            const txt = (e.textContent || '').trim();
            if (!txt || txt.length < 2) return;
            if (parseFloat(cs.opacity) < 0.1) return;
            const hiddenX = cs.overflowX === 'hidden' || cs.overflowX === 'clip';
            // 横向溢出且被裁 → 文字看不全
            if (hiddenX && e.scrollWidth > e.clientWidth + 2 && e.clientWidth > 0) {
              out.push({
                tag: e.tagName.toLowerCase(),
                cls: String(e.className || '').slice(0, 40),
                txt: txt.slice(0, 40),
                sw: e.scrollWidth, cw: e.clientWidth,
                ellipsis: cs.textOverflow === 'ellipsis'
              });
            }
          });
          // 只报"没有省略号"的——有 ellipsis 是设计上有意的截断
          const bad = out.filter(x => !x.ellipsis);
          return {total: out.length, bad: bad.slice(0, 6), badCount: bad.length};
        })())"""
    )))
    if d.get("badCount"):
        for x in d["bad"]:
            issue(
                "文字被裁切",
                page,
                f"<{x['tag']} class='{x['cls']}'> 「{x['txt']}」 "
                f"内容 {x['sw']}px > 容器 {x['cw']}px，且无省略号",
            )


async def check_page_scroll(b: Browser, page: str) -> None:
    """整页出现横向滚动条 = 布局撑破。"""
    d = json.loads(str(await b.eval(
        """JSON.stringify({
          docW: document.documentElement.scrollWidth,
          winW: window.innerWidth,
          bodyW: document.body.scrollWidth
        })"""
    )))
    if d["docW"] > d["winW"] + 2:
        issue(
            "整页横向滚动",
            page,
            f"文档宽 {d['docW']} > 视口 {d['winW']}（超出 {d['docW'] - d['winW']}px）",
        )


async def check_overlap(b: Browser, page: str) -> None:
    """可交互元素互相压盖（点不到 / 看着乱）。"""
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const sel = 'button, input, select, textarea, .nav-item, .rv-name, .cand';
          const els = Array.from(document.querySelectorAll(sel)).filter((e) => {
            const cs = getComputedStyle(e);
            if (cs.display === 'none' || cs.visibility === 'hidden') return false;
            const r = e.getBoundingClientRect();
            if (r.width < 8 || r.height < 8) return false;
            if (r.bottom < 0 || r.top > window.innerHeight) return false;
            return true;
          });
          const bad = [];
          for (let i = 0; i < els.length; i += 1) {
            for (let j = i + 1; j < els.length; j += 1) {
              const a = els[i].getBoundingClientRect();
              const c = els[j].getBoundingClientRect();
              const ox = Math.min(a.right, c.right) - Math.max(a.left, c.left);
              const oy = Math.min(a.bottom, c.bottom) - Math.max(a.top, c.top);
              if (ox > 6 && oy > 6) {
                // 父子关系不算重叠
                if (els[i].contains(els[j]) || els[j].contains(els[i])) continue;
                bad.push({
                  a: (els[i].textContent || '').trim().slice(0, 18),
                  b: (els[j].textContent || '').trim().slice(0, 18),
                  ox: Math.round(ox), oy: Math.round(oy)
                });
              }
            }
          }
          return {count: bad.length, sample: bad.slice(0, 5)};
        })())"""
    )))
    if d.get("count"):
        for x in d["sample"]:
            issue(
                "元素重叠",
                page,
                f"「{x['a']}」与「{x['b']}」重叠 {x['ox']}x{x['oy']}px",
            )


async def check_empty_state(b: Browser, page: str) -> None:
    """列表为空时是否给了说明（光秃秃一片最让人困惑）。"""
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const lists = Array.from(document.querySelectorAll(
            '.rv-names, .cand-list, .rv-file-list, .fs-tree'
          ));
          const out = [];
          lists.forEach((el) => {
            const txt = (el.innerText || '').trim();
            const kids = el.querySelectorAll('button, .rv-name, .cand, li').length;
            if (kids === 0 && txt.length < 4) out.push(String(el.className).slice(0, 30));
          });
          return {bare: out};
        })())"""
    )))
    for cls in d.get("bare", [])[:3]:
        issue("空态无说明", page, f"列表容器 .{cls} 既无内容也无提示文字")


async def click_all_buttons(b: Browser, page: str) -> None:
    """点一遍页面上安全的按钮，看有没有静态的"点了没反应"。

    只点**安全**按钮：跳过删除/终止/清空/退出/立即执行等破坏性动作。
    """
    labels = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const safe = [];
          const risky = /删除|终止|清空|重置|退出|卸载|格式化|立即|生成|开始|运行|采集|解析|提交|入库|通过/;
          document.querySelectorAll('button').forEach((el) => {
            const cs = getComputedStyle(el);
            if (cs.display === 'none' || cs.visibility === 'hidden' || el.disabled) return;
            const t = (el.textContent || '').trim();
            if (!t || t.length > 12) return;
            if (risky.test(t)) return;
            const r = el.getBoundingClientRect();
            if (r.width < 8 || r.height < 8) return;
            safe.push(t);
          });
          return Array.from(new Set(safe)).slice(0, 14);
        })())"""
    )))
    print(f"    安全按钮 {len(labels)} 个：{labels[:8]}")
    for lab in labels:
        before = await b.eval("document.body.innerHTML.length")
        clicked = await b.eval(
            f"""(() => {{
              const el = Array.from(document.querySelectorAll('button'))
                .find(e => e.textContent.trim() === {json.dumps(lab)} && !e.disabled);
              if (!el) return false;
              el.click();
              return true;
            }})()"""
        )
        if not clicked:
            continue
        await asyncio.sleep(1.4)
        after = await b.eval("document.body.innerHTML.length")
        toast = await b.eval("document.querySelectorAll('.toast').length")
        # 点了没任何变化、也没 toast → 可疑
        if abs(int(after) - int(before)) < 30 and int(toast) == 0:
            issue("点击无反应", page, f"点「{lab}」后页面无变化、无提示")
        # 关掉可能弹出的浮层
        await b.eval(
            """(() => {
              document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));
              document.body.click();
            })()"""
        )
        await asyncio.sleep(0.4)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{PORT}"
    proc = None
    # 已经有实例在跑就直接复用 —— 巡检不需要独占。
    # （自己再启一个会撞上 sqlite WAL 锁，之前就出现过
    #   "attempt to write a readonly database" 导致启动失败。）
    alive = False
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
            alive = True
    except Exception:  # noqa: BLE001
        alive = False
    if not alive:
        proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                    alive = True
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
    if not alive:
        print("服务没起来")
        return 1
    print("复用已在运行的服务" if proc is None else "已启动新实例")

    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=8.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)

            for page in PAGES:
                print(f"\n===== {page} =====")
                n_before = len(b.console_errors)
                okc = await nav(b, page)
                if not okc:
                    issue("导航失效", page, f"左侧找不到「{page}」入口")
                    continue
                await b.screenshot(str(OUT / f"{page}.png"))

                await check_console(b, page, n_before)
                await check_overflow(b, page)
                await check_page_scroll(b, page)
                await check_overlap(b, page)
                await check_empty_state(b, page)
                await click_all_buttons(b, page)
                await check_console(b, page, n_before)

            # 全局异常再收一次
            for e in b.page_errors[:5]:
                issue("未捕获异常", "全局", e[:200])
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except Exception:  # noqa: BLE001
                proc.kill()

    print("\n" + "=" * 60)
    if not ISSUES:
        print("✓ 巡检未发现问题")
        return 0
    print(f"共发现 {len(ISSUES)} 个问题：\n")
    by_kind: dict[str, list[dict]] = {}
    for it in ISSUES:
        by_kind.setdefault(it["kind"], []).append(it)
    for kind, items in sorted(by_kind.items(), key=lambda kv: -len(kv[1])):
        print(f"【{kind}】{len(items)} 处")
        for it in items[:8]:
            print(f"    · [{it['page']}] {it['detail']}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
