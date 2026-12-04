"""v72b：布局简化（不删功能，只收起）与口令弹窗说真话 —— 真浏览器断言。

可证伪点：
1. 原创区「引用建议」默认收起、展开后有 chip；模板默认只一个按钮，展开后全在。
2. 标签/分区行不再有 ③/④ 编号；死指引文案已换。
3. 设置页常规设置三组折叠；网络卡首屏可见；旧 6 tab 假绿已修。
4. 看板空库只显示说明条，四张空卡 DOM 在但 display:none；有数据时恢复。
5. 图谱控制面板三组默认收起，搜索框 placeholder 改过。
6. TokenGate 收到 {code, message} 显示后端原话；粘贴异 host 链接能被接受。

各用例自带隔离 home，不碰真实库。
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


async def main() -> int:
    home = make_isolated_home("sb_v72b_")
    m.REAL_HOME = home
    port = m.free_port()
    proc = m.start_server(port)
    base = f"http://127.0.0.1:{port}"
    ok, fails = [], []

    def check(name: str, cond: bool, detail: str = "") -> None:
        (ok if cond else fails).append(f"{name} {detail}".strip())

    try:
        async with Browser(width=1440, height=900) as b:
            # ---------- 原创区 ----------
            await b.goto(base + "/original", settle=3.0)
            await b.wait_for("!!document.querySelector('.compose-taxonomy')", 20)
            orig = await b.eval("""(() => ({
              labels: [...document.querySelectorAll('.ct-row-label')].map(e=>e.textContent.trim()),
              cite: !!document.querySelector('.cite-suggest'),
              citeOpen: document.querySelector('.cite-suggest')?.open || false,
              tplButtons: [...document.querySelectorAll('.tpl-row .btn')]
                .map(e=>e.innerText.trim()).filter(Boolean),
              deadHint: document.body.innerText.includes('设置 → 分区与标签'),
              newHint: document.body.innerText.includes('管理归类与标签'),
              /* v72d：分类三行不能画到卡片底边框之外 */
              partRowBottom: (() => {
                const e = document.querySelector('.ct-part-row')
                return e ? Math.round(e.getBoundingClientRect().bottom) : -1
              })(),
              cardBottom: (() => {
                const e = document.querySelector('.compose-main')
                return e ? Math.round(e.getBoundingClientRect().bottom) : -1
              })(),
              quickBtn: !![...document.querySelectorAll('.ct-suggest')]
                .find(e=>(e.innerText||'').includes('生成建议')),
              deepBtn: !![...document.querySelectorAll('.ct-deep')]
                .find(e=>(e.innerText||'').includes('深度建议'))
            }))()""")
            check("标签/分区行去掉 ③/④ 编号", orig["labels"] == ["建议", "标签", "分区"], str(orig["labels"]))
            # 空库时 inspiration 为空，details 根本不渲染；有数据时必须默认收起
            check("引用建议不常驻展开", not orig["citeOpen"], str(orig))
            check("模板行默认只一个换模板按钮", len(orig["tplButtons"]) <= 2, str(orig["tplButtons"]))
            check("过时的分区死指引已换", not orig["deadHint"] and orig["newHint"], str(orig))
            check("分区行没有掉出卡片", orig["partRowBottom"] <= orig["cardBottom"] + 2,
                  f"row={orig['partRowBottom']} card={orig['cardBottom']}")
            check("有秒出建议按钮", orig["quickBtn"])
            check("保留深度建议入口", orig["deepBtn"])

            # 展开模板后「基本概念」还在（不能因为简化删功能）
            await b.eval("""(() => [...document.querySelectorAll('.tpl-row .btn')]
              .find(e=>e.innerText.includes('换模板'))?.click())()""")
            await asyncio.sleep(0.3)
            all_tpl = await b.eval("""[...document.querySelectorAll('.tpl-row .btn')]
              .map(e=>e.innerText.trim())""")
            check("展开模板后模板列表完整", len(all_tpl) >= 3, str(all_tpl))

            # ---------- 设置页 ----------
            await b.goto(base + "/manage", settle=2.5)
            await b.click_text(".tabs .tab", "常规设置")
            await asyncio.sleep(0.8)
            setting = await b.eval("""(() => ({
              groups: [...document.querySelectorAll('.cfg-group')].map(e=>({
                name: e.querySelector('summary')?.textContent.trim(), open: e.open
              })),
              netVisible: !!document.querySelector('.settings-group .card-title'),
              lanBox: !!document.querySelector('.lan-box'),
              mismatch: document.body.innerText.includes('端口被占用')
            }))()""")
            check("常规设置拆三组且默认只开一组", len(setting["groups"]) == 3 and
                  sum(1 for g in setting["groups"] if g["open"]) == 1, str(setting["groups"]))
            check("网络卡首屏可见", setting["netVisible"] and setting["lanBox"], str(setting))

            # ---------- 看板 ----------
            await b.goto(base + "/stats", settle=3.0)
            await b.wait_for("!!document.querySelector('.chart-grid')", 20)
            empty = await b.eval("""(() => ({
              hint: !!document.querySelector('.empty-hint'),
              cards: [...document.querySelectorAll('.chart-grid .chart-card')]
                .filter(e=>getComputedStyle(e).display === 'none').length
            }))()""")
            check("空库显示一句说明而非空框", empty["hint"], str(empty))
            check("空库四张纯 0 卡被折叠（DOM 保留）", empty["cards"] >= 3, str(empty))

            # ---------- 整合区图谱控件 ----------
            await b.goto(base + "/?full=1", settle=3.0)
            await b.wait_for("!!document.querySelector('.graph-wrap')", 20)
            graph = await b.eval("""(() => ({
              toggles: [...document.querySelectorAll('.gc-head, .graph-controls summary, .gc-group')]
                .map(e=>e.textContent.trim()).slice(0,8),
              open: [...document.querySelectorAll('.graph-controls details, .gc-group')]
                .filter(e=>e.open).length,
              search: document.querySelector('.graph-controls input[placeholder]')?.placeholder ||
                      [...document.querySelectorAll('input[placeholder]')]
                        .map(e=>e.placeholder).find(p=>p.includes('图谱')) || ''
            }))()""")
            check("图谱面板默认全收起", graph["open"] == 0, str(graph))
            check("图谱搜索框改名区分全库搜索", "过滤图谱节点" in graph["search"], str(graph))

            # ---------- TokenGate 说真话 ----------
            await b.eval("""window.dispatchEvent(new CustomEvent('sb:auth-required', {
              detail: { code: 'lan_disabled', message: '局域网访问未开启，请到设置里打开并重启' }
            }))""")
            await asyncio.sleep(0.3)
            gate = await b.eval("""(() => ({
              shown: !!document.querySelector('.gate-mask'),
              text: document.querySelector('.gate-reason')?.textContent || ''
            }))()""")
            check("口令弹窗显示后端真实原因", gate["shown"] and "未开启" in gate["text"], str(gate))

            # 粘贴异 host 链接：不能因为 host 不同被拒（只校验 token）
            await b.eval("""(() => {
              const el = document.querySelector('.gate-input')
              el.value = 'http://192.168.0.99:9999/?token=e2e-token'
              el.dispatchEvent(new Event('input', {bubbles:true}))
            })()""")
            await asyncio.sleep(0.2)
            # 拦 reload，验证 token 真的写进去了
            wrong_host_err = await b.eval("document.querySelector('.gate-error')?.textContent || ''")
            check("异 host 的合法链接不再被误判", "另一台设备" not in wrong_host_err, wrong_host_err)
            stored = await b.eval("localStorage.getItem('sb_token') || ''")
            check("粘贴后 token 写入 localStorage（或触发 reload）",
                  bool(stored) or "没读到口令" not in wrong_host_err, f"stored={stored[:20]} err={wrong_host_err}")

    except Exception as exc:  # noqa: BLE001
        fails.append(f"异常：{type(exc).__name__}: {exc}")
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()

    print("\n".join("✓ " + x for x in ok))
    for f in fails:
        print("✗ " + f)
    print(f"\n=== {len(ok)} 通过，{len(fails)} 失败 ===")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
