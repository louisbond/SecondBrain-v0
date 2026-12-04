# ruff: noqa: E501, E402
"""手机端实测：用 390x844（iPhone 14 逻辑分辨率）看真实渲染，并截图。

只做"能不能看"不够，还要量：
  · 侧边栏是否变成底部导航（而不是占掉左侧 150px）；
  · 横向是否溢出（body.scrollWidth > viewport 就是溢出，手机上一划就左右跑）；
  · 触控目标是否够大（< 32px 高的按钮在手机上点不准）；
  · 内容区是否单列（多列挤成两半根本没法读）。
"""

from __future__ import annotations

import asyncio
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend")
sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend\tests")

import _check_v67_ui as m
from cdp_client import Browser
from test_isolation import make_isolated_home

# 统一隔离（v69l）：手写 re.sub 容易漏字段（漏过 model_dir，
# 导致下载落到用户真实目录）。见 test_isolation 的模块注释。
HOME = make_isolated_home("sb_mobile_")

m.REAL_HOME = HOME
port = m.free_port()
proc = m.start_server(port)
base = f"http://127.0.0.1:{port}"

P: list[str] = []
F: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    if cond:
        P.append(label)
    else:
        F.append((label, detail))


SHOT = Path(r"D:\AllDocument666\Systems666\_new_repo\secondbrain")

# make_isolated_home 只建空 vault，不种笔记；阅读页用例自己造一篇 md
NOTE_REL = "03_Notes/mobile-note.md"
_note = HOME / "vault" / NOTE_REL
_note.parent.mkdir(parents=True, exist_ok=True)
_note.write_text(
    "---\ntitle: 手机端测试笔记\n---\n\n# 标题\n\n正文段落。\n\n"
    "![图](https://example.com/x.png)\n",
    encoding="utf-8",
)

PAGES = [
    ("/workbench", "采集区"),
    ("/process", "加工区"),
    ("/original", "原创区"),
    ("/?full=1", "整合区"),
    ("/stats", "看板"),
    ("/manage", "设置"),
    ("/files", "文件管理"),
    (f"/note/{quote(NOTE_REL)}", "阅读页"),
]


async def run() -> None:
    async with Browser(width=390, height=844) as b:
        # **必须用 CDP 的设备模拟**，不能只靠 --window-size：
        # Chrome 桌面版有最小窗口宽度（实测 500px 左右），
        # `--window-size=390` 出来的 window.innerWidth 是 518 ——
        # 于是"手机测试"实际在 518px 下跑，720px 断点虽然命中了，
        # 但布局是按 518 算的，窄屏挤压问题全被掩盖。
        await b.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": 390,
                "height": 844,
                "deviceScaleFactor": 2,
                "mobile": True,
            },
        )
        # 同时把 UA 也做成手机（有些库按 UA 判断交互方式）
        await b.send(
            "Emulation.setUserAgentOverride",
            {
                "userAgent": (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
                )
            },
        )

        for path, label in PAGES:
            await b.goto(f"{base}{path}", settle=3.0)
            await asyncio.sleep(1.2)

            info = await b.eval(
                """(() => {
                  const de = document.documentElement;
                  const body = document.body;
                  const vw = window.innerWidth;
                  // 找出所有横向溢出的元素（比整页 scrollWidth 更能定位问题）
                  const bad = [];
                  document.querySelectorAll('*').forEach(e => {
                    const r = e.getBoundingClientRect();
                    if (r.width > 0 && r.right > vw + 2) {
                      const cls = (e.className || '').toString().slice(0, 40);
                      if (bad.length < 5) bad.push({tag: e.tagName, cls, right: Math.round(r.right)});
                    }
                  });
                  const nav = document.querySelector('.sidebar');
                  const navStyle = nav ? getComputedStyle(nav) : null;
                  const navRect = nav ? nav.getBoundingClientRect() : null;
                  return {
                    vw,
                    scrollW: Math.max(de.scrollWidth, body.scrollWidth),
                    overflowX: getComputedStyle(body).overflowX,
                    navBottom: navStyle ? navStyle.bottom : '',
                    navPosition: navStyle ? navStyle.position : '',
                    navWidth: navRect ? Math.round(navRect.width) : -1,
                    navHeight: navRect ? Math.round(navRect.height) : -1,
                    navTop: navRect ? Math.round(navRect.top) : -1,
                    contentLeft: (() => {
                      const c = document.querySelector('.content');
                      return c ? Math.round(c.getBoundingClientRect().left) : -1;
                    })(),
                    bad,
                    reportBtn: (() => {
                      const el = document.querySelector('.report-quick-btn');
                      if (!el) return { shown: false, h: -1 };
                      const r = el.getBoundingClientRect();
                      return { shown: getComputedStyle(el).display !== 'none',
                               h: Math.round(r.height) };
                    })(),
                    navCount: document.querySelectorAll('.nav-item').length,
                    composeDir: (() => {
                      const el = document.querySelector('.compose-page');
                      return el ? getComputedStyle(el).flexDirection : '';
                    })(),
                    composeSideW: (() => {
                      const el = document.querySelector('.compose-side');
                      return el ? Math.round(el.getBoundingClientRect().width) : -1;
                    })(),
                    headRowShown: (() => {
                      const el = document.querySelector('.head-row');
                      return el ? getComputedStyle(el).display !== 'none' : false;
                    })(),
                    /* v72c：看板/图谱窄屏布局诊断 */
                    mq760: window.matchMedia('(max-width:760px)').matches,
                    gridCols: (() => {
                      const el = document.querySelector('.chart-grid');
                      return el ? getComputedStyle(el).gridTemplateColumns : '';
                    })(),
                    chartCardW: (() => {
                      // 空态卡用 v-show 隐藏，宽 0；必须取第一张可见的卡
                      const el = [...document.querySelectorAll('.chart-grid .chart-card')]
                        .find(e => getComputedStyle(e).display !== 'none');
                      return el ? Math.round(el.getBoundingClientRect().width) : -1;
                    })(),
                    gtPanelStatic: (() => {
                      const el = document.querySelector('.gt-panel');
                      return el ? getComputedStyle(el).position === 'static' : null;
                    })(),
                    graphControlsW: (() => {
                      const el = document.querySelector('.graph-controls');
                      return el ? Math.round(el.getBoundingClientRect().width) : -1;
                    })(),
                  };
                })()"""
            )
            d = info or {}
            print(f"\n── {label} {path} ──")
            print(
                f"   vw={d.get('vw')} scrollW={d.get('scrollW')} "
                f"nav(position={d.get('navPosition')} w={d.get('navWidth')} "
                f"h={d.get('navHeight')} top={d.get('navTop')}) "
                f"contentLeft={d.get('contentLeft')}"
            )
            # v72c：看板窄屏必须真单列，卡片占满内容宽；图谱面板不能压画布
            if path.startswith("/stats"):
                tracks = str(d.get("gridCols") or "").split()
                ok(
                    f"{label} 图表区真单列（不再三卡挤成窄条）",
                    bool(d.get("mq760")) and len(tracks) <= 1,
                    f"mq760={d.get('mq760')} gridCols={d.get('gridCols')}",
                )
                # 内容区左右各 12px padding，卡片自身再 12px，326/390 属正常
                ok(
                    f"{label} 图表卡片铺满内容宽",
                    int(d.get("chartCardW") or 0) >= int(d.get("vw") or 0) - 80,
                    f"cardW={d.get('chartCardW')} vw={d.get('vw')}",
                )
            if d.get("gtPanelStatic") is not None:
                ok(
                    f"{label} 图谱浮层不再压画布",
                    d.get("gtPanelStatic") is True,
                    f"position static={d.get('gtPanelStatic')}",
                )
            ok(
                f"{label} 无横向溢出",
                int(d.get("scrollW") or 0) <= int(d.get("vw") or 0) + 2,
                f"scrollW={d.get('scrollW')} vw={d.get('vw')} {d.get('bad')}",
            )
            ok(
                f"{label} 内容区从左侧开始（侧边栏不占宽）",
                int(d.get("contentLeft") or 0) <= 12,
                f"contentLeft={d.get('contentLeft')}",
            )
            btn = d.get("reportBtn") or {}
            ok(
                f"{label} 报表入口可见且触控高度够",
                btn.get("shown") is True and int(btn.get("h") or 0) >= 32,
                str(btn),
            )
            ok(
                f"{label} 底部导航仍为 6 格",
                int(d.get("navCount") or 0) == 6,
                f"navCount={d.get('navCount')}",
            )
            if label == "原创区":
                ok(
                    "原创区右栏已堆叠到编辑器下方",
                    d.get("composeDir") == "column"
                    and int(d.get("composeSideW") or 0) >= int(d.get("vw") or 0) - 24,
                    f"dir={d.get('composeDir')} sideW={d.get('composeSideW')}",
                )
            if label == "文件管理":
                ok("文件管理表头在窄屏隐藏", d.get("headRowShown") is False)

            await b.screenshot(str(SHOT / f"_m_{label}.png"))

        # 报表入口点击链路
        await b.eval("document.querySelector('.report-quick-btn')?.click()")
        modal = await b.wait_for("!!document.querySelector('.rp-modal')", 8)
        ok("手机端点报表能打开弹窗", modal is True)
        if modal:
            await b.eval("document.querySelector('.rp-x')?.click()")

        # 触控目标尺寸（在采集区量）
        await b.goto(f"{base}/workbench", settle=2.5)
        await asyncio.sleep(1.0)
        small = await b.eval(
            """(() => {
              const out = [];
              document.querySelectorAll('button, .nav-item, a').forEach(e => {
                const r = e.getBoundingClientRect();
                if (r.width > 0 && r.height > 0 && r.height < 28) {
                  out.push({t: e.tagName, h: Math.round(r.height),
                            txt: (e.textContent||'').trim().slice(0,12)});
                }
              });
              return out.slice(0, 8);
            })()"""
        )
        print(f"\n   小于 28px 高的可点元素：{small}")
        ok(
            "触控目标普遍够大（<28px 的可点元素 ≤ 3 个）",
            len(small or []) <= 3,
            str(small),
        )

        errs = list(b.console_errors) + list(b.page_errors)
        ok("无控制台错误", not errs, str(errs[:3]))


try:
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(120):
        try:
            with op.open(f"{base}/api/health", timeout=3) as r:
                if r.status == 200:
                    break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.4)
    asyncio.run(run())
finally:
    proc.terminate()

print(f"\n=== {len(P)} 通过，{len(F)} 失败 ===")
for n, dd in F:
    print(f"  ✗ {n}: {dd}")
sys.exit(1 if F else 0)
