"""v71ao：原创区与加工区同款建议（无建议池 / 无复选框 / 虚线 chip 采纳）。"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402


def api(base: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method="POST" if data else "GET",
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=20) as r:
        return json.loads(r.read().decode())


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def main() -> int:
    home = make_isolated_home("sb_orig_suggest_")
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    if os.environ.get("SB_USE_EXE") == "1":
        deploy = Path(os.environ.get("SB_EXE_DIR") or "D:/AllDocument666/Systems666/SecondBrain")
        cmd = [str(deploy / "SecondBrain.exe"), "--no-browser", "--port", str(port)]
        cwd = str(deploy)
    else:
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
               "--port", str(port), "--log-level", "warning"]
        cwd = str(BACKEND_DIR)
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(180):
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                base + "/api/health", timeout=2
            ) as r:
                if r.status == 200:
                    break
        except Exception:
            pass
        await asyncio.sleep(0.5)

    ok, fails = [], []
    try:
        parent = api(base, "/api/partitions", {"name": "成长树"})["partition"]
        api(base, "/api/partitions", {"name": "思维逻辑", "parent_id": parent["id"]})

        async with Browser(width=1440, height=900) as b:
            # 用真实草稿恢复路径注入 ≥10 字正文（不模拟 Vditor 输入）
            await b.goto(base + "/original", settle=2.0)
            await b.eval("""(() => {
              localStorage.setItem('sb:orig-draft', JSON.stringify({
                title: '测试建议', body: '这是一段足够长的正文用于测试建议功能',
                tags: [], partitions: []
              }))
            })()""")
            await b.goto(base + "/original", settle=3.0)
            await b.wait_for("!!document.querySelector('.compose-taxonomy')", 20)

            layout = await b.eval("""(() => ({
              labels: [...document.querySelectorAll('.ct-row-label')]
                .map(e => e.textContent.trim()),
              rows: document.querySelectorAll('.compose-taxonomy > .ct-row').length,
              genInSuggest: [...document.querySelectorAll('.ct-suggest-row button')]
                .filter(e => (e.textContent || '').includes('生成建议')).length,
              genInTags: [...document.querySelectorAll('.ct-tag-row button')]
                .filter(e => (e.textContent || '').includes('生成建议')).length,
              autoBoxes: document.querySelectorAll('.ct-suggest-row input[type=checkbox]').length,
              disabled: document.querySelector('.ct-suggest-row button')?.disabled,
              poolNodes: document.querySelectorAll('[class*=ct-pool]').length,
              oldKey: localStorage.getItem('sb:ui:orig.suggest-pool'),
              dashed: (() => {
                const s = [...document.styleSheets].flatMap(x => {
                  try { return [...x.cssRules].map(r => r.cssText) } catch { return [] }
                }).join(' ')
                return s.includes('.check-chip.suggested') && s.includes('border-style: dashed')
              })()
            }))()""")
            print("[布局]", {k: v for k, v in layout.items() if k != "dashed"})
            if layout["labels"] == ["建议", "③ 标签", "④ 分区"] and layout["rows"] == 3:
                ok.append("建议独占一行，下面是 ③标签 / ④分区")
            else:
                fails.append(f"行数或行序不对：{layout['labels']} / {layout['rows']}")
            if layout["genInSuggest"] == 1 and layout["genInTags"] == 0 and layout["autoBoxes"] == 1:
                ok.append("复选框与生成建议按钮都在建议行")
            else:
                fails.append(f"建议行控件不对：{layout}")
            if layout["disabled"] is True:
                ok.append("未勾选时生成建议按钮禁用")
            else:
                fails.append(f"按钮未禁用：disabled={layout['disabled']}")
            if layout["poolNodes"] == 0 and not layout["oldKey"]:
                ok.append("旧建议池残留已清除")
            else:
                fails.append(f"残留建议池：{layout['poolNodes']} {layout['oldKey']}")
            if layout["dashed"]:
                ok.append("虚线建议 chip 样式存在")
            else:
                fails.append("虚线样式缺失")

            # fetch 桩：只替换建议接口，记录调用次数，其余透传
            await b.eval("""(() => {
              window.__suggestCalls = 0
              const orig = window.fetch
              window.fetch = async (input, init) => {
                const url = String(input && input.url ? input.url : input)
                if (url.includes('/api/notes/archive-suggest')) {
                  window.__suggestCalls += 1
                  return new Response(JSON.stringify({
                    ok: true, engine: 'keyword',
                    tags: ['建议甲'],
                    partitions: ['成长树'],
                    new_partitions: ['建议新分区']
                  }), { status: 200, headers: { 'Content-Type': 'application/json' } })
                }
                return orig(input, init)
              }
            })()""")

            # 勾选瞬间：当前条立即给建议
            await b.eval("document.querySelector('.ct-suggest-row input[type=checkbox]')?.click()")
            await asyncio.sleep(0.4)
            enabled = await b.eval("document.querySelector('.ct-suggest-row button')?.disabled === false")
            if enabled:
                ok.append("勾选后按钮启用")
            else:
                fails.append("勾选后按钮仍禁用")
            stored = await b.eval("localStorage.getItem('sb:ui:orig.auto-suggest')")
            if stored == "true":
                ok.append("自动建议开关持久化")
            else:
                fails.append(f"开关没持久化：{stored}")
            chips = await b.wait_for(
                "document.querySelectorAll('.ct-tag-row .check-chip.suggested').length > 0", 8
            )
            calls = await b.eval("window.__suggestCalls")
            counts = await b.eval("""(() => ({
              tag: [...document.querySelectorAll('.ct-tag-row .check-chip.suggested')]
                .map(e => e.textContent.trim()),
              part: [...document.querySelectorAll('.ct-part-row .check-chip.suggested')]
                .map(e => e.textContent.trim()),
              boxes: document.querySelectorAll(
                '.ct-tag-row input[type=checkbox], .ct-part-row input[type=checkbox]').length
            }))()""")
            print("[建议]", {"calls": calls, **counts})
            if chips and calls == 1 and counts["tag"] == ["✦ 建议甲"] and len(counts["part"]) == 2:
                ok.append("勾选后当前条立即出虚线 chip（标签 1 + 分区 2）")
            else:
                fails.append(f"自动建议不对：calls={calls} {counts}")
            if counts["boxes"] == 0:
                ok.append("建议 chip 本身没有复选框")
            else:
                fails.append("建议 chip 出现复选框")

            # 当前稿保存时自动再给一次（改标题保证去重键变化）
            await b.eval("""(() => {
              const el = document.querySelector('input[placeholder="原创稿标题"]')
              el.value = '测试建议二'
              el.dispatchEvent(new Event('input', {bubbles: true}))
              const edit = [...document.querySelectorAll('button')]
                .find(e => (e.textContent || '').includes('✎ 编辑'))
              if (edit) edit.click()
            })()""")
            await b.wait_for("!!document.querySelector('.sb-editor')", 8)
            await b.eval("document.querySelector('.sb-save')?.click()")
            await asyncio.sleep(0.6)
            calls2 = await b.eval("window.__suggestCalls")
            if calls2 == 2:
                ok.append("当前稿保存时自动再出建议")
            else:
                fails.append(f"保存没触发建议：calls={calls2}")

            await b.eval("""(() => {
              const el = document.querySelector('.ct-tag-row .check-chip.suggested')
              if (el) el.click()
            })()""")
            await asyncio.sleep(0.3)
            adopted = await b.eval("""(() => ({
              suggested: document.querySelectorAll('.ct-tag-row .check-chip.suggested').length,
              checked: [...document.querySelectorAll('.ct-tag-row .check-chip.checked')]
                .some(e => e.textContent.includes('建议甲'))
            }))()""")
            if adopted["suggested"] == 0 and adopted["checked"]:
                ok.append("点虚线 chip 采纳后进当前稿并消失")
            else:
                fails.append(f"采纳失败：{adopted}")

            await b.eval("""(() => {
              const el = document.querySelector('.ct-part-row .check-chip.suggested')
              if (el) el.click()
            })()""")
            await asyncio.sleep(0.3)
            part_adopted = await b.eval("""(() => ({
              suggested: document.querySelectorAll('.ct-part-row .check-chip.suggested').length,
              checked: [...document.querySelectorAll('.ct-part-row .check-chip.checked')]
                .some(e => e.textContent.includes('成长树'))
            }))()""")
            if part_adopted["suggested"] == 1 and part_adopted["checked"]:
                ok.append("分区建议采纳后进当前稿")
            else:
                fails.append(f"分区采纳失败：{part_adopted}")

            # 取消勾选后：按钮禁用、保存也不再生成
            await b.eval("document.querySelector('.ct-suggest-row input[type=checkbox]')?.click()")
            await asyncio.sleep(0.4)
            off = await b.eval("""(() => ({
              disabled: document.querySelector('.ct-suggest-row button')?.disabled,
              chips: document.querySelectorAll('.ct-tag-row .check-chip.suggested').length,
              key: localStorage.getItem('sb:ui:orig.auto-suggest')
            }))()""")
            if off["disabled"] is True and off["chips"] == 0 and off["key"] == "false":
                ok.append("取消勾选后按钮禁用、建议 chip 消失")
            else:
                fails.append(f"关闭态不对：{off}")
            await b.eval("""(() => {
              const el = document.querySelector('input[placeholder="原创稿标题"]')
              el.value = '测试建议三'
              el.dispatchEvent(new Event('input', {bubbles: true}))
              if (!document.querySelector('.sb-editor')) {
                const edit = [...document.querySelectorAll('button')]
                  .find(e => (e.textContent || '').includes('✎ 编辑'))
                if (edit) edit.click()
              }
            })()""")
            await b.wait_for("!!document.querySelector('.sb-editor')", 8)
            await b.eval("document.querySelector('.sb-save')?.click()")
            await asyncio.sleep(0.6)
            calls3 = await b.eval("window.__suggestCalls")
            if calls3 == calls2:
                ok.append("未勾选时保存不生成建议")
            else:
                fails.append(f"关闭后仍生成：calls={calls3}")

            # 分区折叠树：根级计数、展开、采纳
            await b.eval("""(() => {
              const el = [...document.querySelectorAll('.ct-part-row button')]
                .find(e => (e.textContent || '').includes('分区树'))
              if (el) el.click()
            })()""")
            tree_open = await b.wait_for("!!document.querySelector('.sb-tree-pop')", 8)
            tree_text = await b.eval(
                "[...document.querySelectorAll('.ct-part-row button')]"
                ".find(e => (e.textContent||'').includes('分区树'))?.textContent || ''"
            )
            toggles = await b.eval("document.querySelectorAll('.sb-tree-toggle').length")
            if tree_open and toggles >= 1 and "（1）" in tree_text:
                ok.append(f"分区树显示根级计数：{tree_text.strip()}")
            else:
                fails.append(f"树按钮不对：{tree_text} toggles={toggles}")

            await b.eval("""(() => {
              const el = [...document.querySelectorAll('.sb-tree-toggle')]
                .find(e => e.parentElement?.textContent?.includes('成长树'))
              if (el) el.click()
            })()""")
            await asyncio.sleep(0.3)
            child_shown = await b.eval(
                "[...document.querySelectorAll('.sb-tree-pop .sb-tree-label')]"
                ".some(e=>e.textContent.includes('思维逻辑'))"
            )
            if child_shown:
                ok.append("展开父分区后子分区出现")
            else:
                fails.append("子分区没出现")
            await b.eval("""(() => {
              const el = [...document.querySelectorAll('.sb-tree-pop .sb-tree-label')]
                .find(e => e.textContent.includes('思维逻辑'))
              if (el) el.click()
            })()""")
            await asyncio.sleep(0.3)
            adopted2 = await b.eval(
                "[...document.querySelectorAll('.ct-part-row .check-chip')]"
                ".some(e=>e.textContent.includes('思维逻辑'))"
            )
            if adopted2:
                ok.append("点分区名采纳生效")
            else:
                fails.append("点分区名没采纳")

            errs = [e for e in b.page_errors if "favicon" not in e.lower()]
            if not errs:
                ok.append("零 JS 错误")
            else:
                fails.append(f"页面报错：{errs[:3]}")

    finally:
        proc.terminate()

    print("\n通过:", len(ok))
    for x in ok:
        print("  ✓", x)
    print("失败:", len(fails))
    for x in fails:
        print("  ✗", x)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
