"""v69 界面验证：8 条改动逐项实测（CDP + 真实服务）。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v69_ui.py
    SB_USE_EXE=1 ... （验打包产物）
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v67_ui import free_port, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402


def ok(label: str, cond: bool, detail: str = "") -> bool:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    return cond


async def run(base: str) -> list[bool]:
    r: list[bool] = []
    async with Browser() as b:
        # ========== #1 整合区 ==========
        # 注意：v68 起访问 `/` 会被 router.beforeEach 改道到 /workbench（默认页=采集区），
        # 所以要先导航，再**点导航里的「整合区」**才能真正到达那一页。
        await b.goto(f"{base}/", settle=3.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        async def goto_home():
            await b.goto(f"{base}/", settle=2.0)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(1.2)
        await goto_home()

        # ① 双击文件不该弹小窗（应跳阅读页）
        has_file = await b.wait_for("!!document.querySelector('.ft4-file')", 20)
        if has_file:
            await b.eval(
                """(() => {const el=document.querySelector('.ft4-file');
                   if (el) el.dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));})()"""
            )
        await asyncio.sleep(1.5)
        url = str(await b.eval("location.pathname"))
        has_small = bool(await b.eval("!!document.querySelector('.ft4-modal')"))
        if has_file:
            r.append(ok("双击文件不弹小窗", not has_small, f"modal={has_small}"))
            r.append(ok("双击文件跳到阅读页", url.startswith("/note/"), url[:40]))
        else:
            print("SKIP  库里没有 md 文件，跳过双击验证")

        # ② 搜索二选一
        await goto_home()
        await b.wait_for("!!document.querySelector('.search-kind')", 20)
        kinds = await b.eval(
            "Array.from(document.querySelectorAll('.kind-btn')).map(e=>e.textContent.trim())"
        )
        r.append(ok("搜索有二选一【搜索】", "搜索" in "|".join(kinds or []), str(kinds)))
        r.append(ok("搜索有二选一【智能检索】", "智能检索" in "|".join(kinds or [])))

        # ③ 管理归类与标签已从筛选面板移走、在图谱里
        await b.eval("(() => {const x=Array.from(document.querySelectorAll('button')).find(e=>e.textContent.includes('筛选')); if(x) x.click();})()")
        await asyncio.sleep(0.6)
        in_filter = bool(await b.eval(
            "Array.from(document.querySelectorAll('.filter-top button')).some(e=>e.textContent.includes('管理归类'))"
        ))
        r.append(ok("筛选面板里没有「管理归类与标签」", not in_filter))
        in_graph = bool(await b.eval(
            "Array.from(document.querySelectorAll('.home-graph button')).some(e=>e.textContent.includes('管理归类'))"
        ))
        r.append(ok("知识图谱里有「管理归类与标签」", in_graph))

        # ④ 图谱图例四类 + 控制面板
        legend = await b.eval(
            "Array.from(document.querySelectorAll('.graph-legend span')).map(e=>e.textContent.trim())"
        )
        lg = "|".join(legend or [])
        print("图例:", legend)
        for want in ("分区", "文件", "标签", "附件"):
            r.append(ok(f"图例有「{want}」", want in lg, lg))
        r.append(ok("图例没有「个人手稿」", "个人手稿" not in lg))
        r.append(ok("图例没有「笔记」", "笔记" not in lg))

        ctl = bool(await b.eval("!!document.querySelector('.gctl')"))
        r.append(ok("有 Obsidian 式控制面板", ctl))
        if ctl:
            rows = await b.eval(
                "Array.from(document.querySelectorAll('.gctl-row span')).map(e=>e.textContent.trim())"
            )
            rw = "|".join(rows or [])
            print("面板开关:", rows)
            # v69d：用户明确「仅显示已创建的笔记不需要做」→ 必须不在面板里
            for want in ("标签", "附件", "孤立文件", "箭头"):
                r.append(ok(f"面板有「{want}」", want in rw, rw[:60]))
            r.append(ok("面板没有「仅显示已创建的笔记」", "仅显示已创建的笔记" not in rw, rw[:80]))
            sliders = await b.eval(
                "Array.from(document.querySelectorAll('.gctl-slider-h span')).map(e=>e.textContent.trim())"
            )
            sl = "|".join(sliders or [])
            for want in ("文本透明度", "节点大小", "连线粗细"):
                r.append(ok(f"面板有「{want}」滑块", want in sl, sl[:60]))
            r.append(ok("面板有「播放动画」", bool(await b.eval(
                "Array.from(document.querySelectorAll('button')).some(e=>e.textContent.includes('播放动画'))"
            ))))
        await b.screenshot(str(BACKEND_DIR.parent / "_shot_v69_home.png"))

        # ========== #3 看板图表 ==========
        await b.goto(f"{base}/stats", settle=3.5)
        await b.wait_for("!!document.querySelector('.card')", 25)
        # 注意：柱状图在**空数据**时走 empty 分支（只渲染一行文字，不产 <svg>），
        # 所以断言 SVG 数量会把「库是空的」误判成「图表没做」。
        # 正确做法：查组件容器 `.bc` 是否存在（它恒在），只有**有数据**时才要求真柱子。
        charts = await b.eval(
            "({svg: document.querySelectorAll('svg').length,"
            "  barBox: document.querySelectorAll('.bc').length,"
            "  barSvg: document.querySelectorAll('.bc-svg').length,"
            "  barHeights: [...document.querySelectorAll('.bc-svg rect')]"
            "    .map(r => Number(r.getAttribute('height') || 0)),"
            "  barEmpty: !!document.querySelector('.bc-empty'),"
            "  items: (document.querySelector('.tb-count')||{}).textContent||'',"
            "  trend: document.body.innerText.includes('采集趋势'),"
            "  donut: document.querySelectorAll('[class*=dc-svg]').length})"
        )
        print("图表:", charts)
        r.append(ok("看板挂载了柱状图组件", int(charts["barBox"]) > 0, str(charts["barBox"])))
        r.append(ok("看板有折线图（趋势）", bool(charts["trend"])))
        r.append(ok("看板有环形图", int(charts["donut"]) > 0, str(charts["donut"])))
        if int(charts["barSvg"]) > 0:
            r.append(ok("柱状图有非零柱子（有数据）",
                        any(h > 0 for h in charts.get("barHeights", [])),
                        str(charts.get("barHeights"))[:80]))
        else:
            r.append(ok("柱状图空态合理（无柱子但有提示）", bool(charts["barEmpty"])))
        await b.screenshot(str(BACKEND_DIR.parent / "_shot_v69_stats.png"))

        # ========== #4 任务栏计时 ==========
        await b.goto(f"{base}/workbench", settle=2.5)
        await b.wait_for("!!document.querySelector('.gtb')", 20)
        # 计时/阶段尺都只在"有任务在跑"时渲染，空闲时 DOM 里没有。
        # 所以改查**组件源码**（静态检查），否则一条空闲的库永远测不到。
        gtb = (BACKEND_DIR.parent / "frontend/src/components/GlobalTaskBar.vue").read_text(encoding="utf-8")
        ruler = (BACKEND_DIR.parent / "frontend/src/components/StageRuler.vue").read_text(encoding="utf-8")
        r.append(ok("任务栏有计时（elapsedText）", "elapsedText" in gtb and "gtb-timer" in gtb))
        r.append(ok("阶段尺存在（StageRuler）", "gtb-steps" in ruler and "StageRuler" in gtb))

        # ========== #5/#6 审阅/加工 ==========
        await b.goto(f"{base}/workbench", settle=3.0)
        await b.wait_for("!!document.querySelector('.rv-names')", 25)
        rev_text = str(await b.eval("document.querySelector('.review-card').innerText"))
        # 转写内容应该能看到（用户 #5）
        r.append(ok("审阅区显示待审阅内容", "篇" in rev_text or "没有待审阅" in rev_text, rev_text[:40].replace("\n", " ")))

        await b.goto(f"{base}/process", settle=3.0)
        await b.wait_for("!!document.querySelector('.parse-row')", 25)
        # 手稿编辑器不再是 compact（要有工具栏）
        await b.eval(
            "(() => {const x=Array.from(document.querySelectorAll('button')).find(e=>e.textContent.includes('✎ 编辑')); if(x) x.click();})()"
        )
        await asyncio.sleep(1.2)
        # 优先读字幕/强制转写 是连体分段（在**采集区**，不在加工区）
        await b.goto(f"{base}/workbench", settle=2.5)
        await b.wait_for("!!document.querySelector('.policy-seg')", 20)
        seg = await b.eval(
            """(() => {
              const seg = document.querySelector('.policy-seg')
              if (!seg) return null
              const cs = getComputedStyle(seg)
              return {display: cs.display, radius: cs.borderTopLeftRadius,
                      btns: Array.from(seg.querySelectorAll('button')).map(e=>e.textContent.trim())}
            })()"""
        )
        print("转写策略:", seg)
        r.append(ok("转写策略是二选一（2 个按钮）", bool(seg) and len(seg.get("btns") or []) == 2, str(seg)))

        # 异常日志不应在加工区
        r.append(ok("加工区没有「异常日志」", not bool(await b.eval(
            "document.body.innerText.includes('异常日志')"
        ))))

        # ========== #6 失败页有异常日志 ==========
        await b.goto(f"{base}/status?filter=fail", settle=3.0)
        await b.wait_for("!!document.querySelector('.status-page') || !!document.body", 20)
        await asyncio.sleep(1.0)
        r.append(ok("失败页有「异常日志」", bool(await b.eval(
            "document.body.innerText.includes('异常日志') || document.body.innerText.includes('自检')"
        ))))

        # ========== #7 原创区 ==========
        await b.goto(f"{base}/original", settle=3.0)
        await b.wait_for("!!document.querySelector('.compose-page')", 20)
        has_clear = bool(await b.eval(
            "Array.from(document.querySelectorAll('button')).some(e=>e.textContent.trim()==='清空')"
        ))
        has_save_outside = bool(await b.eval(
            "Array.from(document.querySelectorAll('.card-title button')).some(e=>e.textContent.includes('保存为创作笔记'))"
        ))
        r.append(ok("原创区没有「清空」", not has_clear))
        r.append(ok("原创区标题栏没有「保存为创作笔记」", not has_save_outside))
        # 编辑器内仍有保存：库里没有草稿时原创区显示空态，没有编辑器。
        # 所以查 ContentEditor 源码里"编辑器自带保存"这件事还在。
        ce = (BACKEND_DIR.parent / "frontend/src/components/ContentEditor.vue").read_text(encoding="utf-8")
        sb = (BACKEND_DIR.parent / "frontend/src/components/MarkdownEditor.vue").read_text(encoding="utf-8")
        r.append(ok("编辑器自带保存（ContentEditor/MarkdownEditor）",
                    ("保存" in ce or "保存" in sb) and "EditorToolbar" in sb))

        # ========== #9 三条链路各入一层（用户 2026-11-21 明确口径）==========
        # 采集 → A 层（01_Inbox）、加工 → B 层（02_Processed）、原创 → C 层（03_Notes）。
        # 三者界面上都叫「入库」，必须在文案里标清层，否则用户会误判进度。
        hints = (BACKEND_DIR.parent / "frontend/src/composables/review/stageHints.js").read_text(
            encoding="utf-8"
        )
        r.append(ok("状态文案标明 A 层", "已入 A 层" in hints))
        r.append(ok("状态文案标明 B 层", "已入 B 层" in hints))
        r.append(ok("有 INGEST_LAYER 单一出处", "INGEST_LAYER" in hints and "03_Notes" in hints))

        await b.goto(f"{base}/workbench", settle=2.5)
        await b.wait_for("!!document.querySelector('.review-card')", 25)
        rev_all = str(await b.eval("document.querySelector('.review-card').innerText"))
        r.append(ok("采集区按钮写明写 A 层", "写入 A 层" in rev_all, rev_all[:60].replace("\n", " ")))

        # 加工区的入库按钮在 `<ReviewCard v-if="current && hasSummary" />` 里，
# 空库选不中素材 → 卡片不渲染 → 查 DOM 必然找不到。
        # 所以查组件源码（静态），验证文案确实写明了 B 层。
        rc = (BACKEND_DIR.parent / "frontend/src/views/process/ReviewCard.vue").read_text(
            encoding="utf-8"
        )
        r.append(ok("加工区按钮写明入 B 层", "B 层" in rc and "02_Processed" in rc))

        # ========== #8 字号不打乱布局 ==========
        measures = {}
        for f in ("normal", "xlarge"):
            await b.goto(f"{base}/workbench", settle=2.2)
            await b.eval(f"document.documentElement.dataset.font = '{f}'")
            await asyncio.sleep(0.5)
            measures[f] = await b.eval(
                """(() => {
                  const r=(el)=>el?Math.round(el.getBoundingClientRect().width):0
                  return {nav: r(document.querySelector('.sidebar')),
                          card: r(document.querySelector('.wb-scroll .card')),
                          overflow: document.body.scrollWidth > window.innerWidth + 2}
                })()"""
            )
        print("字号对比:", measures)
        n, x = measures["normal"], measures["xlarge"]
        r.append(ok("字号放大侧栏宽度不变", n["nav"] == x["nav"], f"{n['nav']} vs {x['nav']}"))
        r.append(ok("字号放大卡片宽度不变", n["card"] == x["card"], f"{n['card']} vs {x['card']}"))
        r.append(ok("字号放大不产生横向溢出", not x["overflow"]))

        errs = [e for e in (b.console_errors or []) if "favicon" not in e.lower()]
        r.append(ok("无控制台错误", not errs, str(errs[:2])))
        r.append(ok("无页面异常", not (b.page_errors or []), str((b.page_errors or [])[:2])))
    return r


def main() -> int:
    port = free_port()
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    print(f"起服务 :{port}（{'exe 产物' if use_exe else '源码'}）")
    proc = start_server(port, use_exe=use_exe)
    try:
        results = asyncio.run(run(f"http://127.0.0.1:{port}"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()
    passed = sum(1 for x in results if x)
    print(f"\n=== {passed}/{len(results)} 通过 ===")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
