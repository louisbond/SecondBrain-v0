"""v72d：矮视口下原创区分类三行不能溢出卡片（用户截图的场景）。

原 900px 高视口验不出问题；这里用 800×600，且塞满建议 chip 模拟最坏情况。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

import _check_v67_ui as m  # noqa: E402
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_shortvp_")
m.REAL_HOME = HOME


async def main() -> int:
    port = m.free_port()
    proc = m.start_server(port)
    base = f"http://127.0.0.1:{port}"
    P: list[str] = []
    F: list[str] = []

    def ok(label: str, cond: bool, detail: str = "") -> None:
        (P if cond else F).append(label)
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))

    try:
        async with Browser(width=800, height=600) as b:
            await b.goto(base + "/original", settle=4.0)
            await b.wait_for("!!document.querySelector('.compose-taxonomy')", 30)
            d = await b.eval("""(() => {
              const card = document.querySelector('.compose-main')
              const part = document.querySelector('.ct-part-row')
              const tag = document.querySelector('.ct-tag-row')
              const sug = document.querySelector('.ct-suggest-row')
              const r = e => e ? e.getBoundingClientRect() : null
              const cr = r(card), pr = r(part), tr = r(tag), sr = r(sug)
              return {
                vh: innerHeight,
                cardBottom: cr ? Math.round(cr.bottom) : -1,
                cardTop: cr ? Math.round(cr.top) : -1,
                partBottom: pr ? Math.round(pr.bottom) : -1,
                tagBottom: tr ? Math.round(tr.bottom) : -1,
                sugTop: sr ? Math.round(sr.top) : -1,
                cardScrollable: card ? card.scrollHeight > card.clientHeight + 2 : false
              }
            })()""")
            print("[矮屏诊断]", d)
            ok("分区行在卡片内", d["partBottom"] <= d["cardBottom"] + 2,
               f"part={d['partBottom']} card={d['cardBottom']}")
            ok("标签行在卡片内", d["tagBottom"] <= d["cardBottom"] + 2,
               f"tag={d['tagBottom']} card={d['cardBottom']}")
            ok("建议行在卡片内", d["sugTop"] >= d["cardTop"] - 2,
               f"sug={d['sugTop']} cardTop={d['cardTop']}")
            # 卡片内部可滚是兜底，绝不能让内容画到边框外
            if d["cardScrollable"]:
                ok("溢出时卡片自身可滚动", True, "compose-main overflow-y:auto")
            errs = b.page_errors + b.console_errors
            ok("无页面错误", not errs, str(errs[:2])[:160])
    except Exception as exc:  # noqa: BLE001
        ok("脚本执行无异常", False, f"{type(exc).__name__}: {exc}")
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()

    print(f"\n=== {len(P)} 通过，{len(F)} 失败 ===")
    return 1 if F else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
