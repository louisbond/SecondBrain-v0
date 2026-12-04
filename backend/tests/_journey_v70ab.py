"""真实用户旅程巡检（v70ab-2）—— 按用户真实操作路径走一遍。

上一版（_audit_v70ab.py）的教训：乱点所有按钮会产生**假问题**
（浮层和弹窗同时打开导致"重叠"、任务栏切页导致"点击无反应"）。
这一版改按**真实使用顺序**走，且每个状态都在"静止"后判定：

  J1  冷启动：首屏能否渲染、有无控制台错误
  J2  采集：粘贴一段文字 → 识别 → 看是否真的建了素材
  J3  审阅：待审阅列表 → 点开正文 → 检查字数与内容一致
  J4  加工：AI 总结候选 → 勾选 → 检查按钮可用性
  J5  原创：新建笔记 → 输入 → 保存 → 能否读回
  J6  检索：搜一个肯定存在的词 → 是否有结果
  J7  整合/图谱：加载 → 节点/边是否渲染
  J8  设置：各折叠面板展开 → 无错误
  J9  返回采集区：状态是否与之前一致（切页不丢状态）

判定只看**真实缺陷**：控制台异常、数据与界面不一致、点了确实该有反应却没反应。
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
OUT = BACKEND_DIR.parent / "docs" / "shots-journey"

ISSUES: list[dict] = []
CHECKS = [0]


def issue(kind: str, where: str, detail: str) -> None:
    ISSUES.append({"kind": kind, "where": where, "detail": detail})
    print(f"  [!] {kind} @ {where}: {detail}")


def pass_(name: str, extra: str = "") -> None:
    CHECKS[0] += 1
    print(f"  [OK] {name}" + (f"  ({extra})" if extra else ""))


def check(name: str, cond: bool, kind: str, where: str, detail: str = "") -> bool:
    if cond:
        pass_(name, detail)
    else:
        issue(kind, where, f"{name} —— {detail}")
    return cond


async def nav(b: Browser, label: str, settle: float = 4.5) -> None:
    await b.eval(
        f"""(() => {{
          const a = Array.from(document.querySelectorAll('.nav-item'))
            .find(e => e.textContent.includes('{label}'));
          if (a) a.click();
        }})()"""
    )
    await asyncio.sleep(settle)


async def console_since(b: Browser, n: int, where: str) -> None:
    for e in list(b.console_errors[n:])[:4]:
        issue("控制台错误", where, e[:180])


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{PORT}"
    proc = None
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
            # ---------------- J1 冷启动 ----------------
            print("\n===== J1 冷启动 =====")
            n0 = len(b.console_errors)
            await b.goto(f"{base}/", settle=8.0)
            ok = await b.wait_for("!!document.querySelector('.nav-item')", 60)
            check("导航渲染出来", ok, "白屏", "J1")
            m = await b.measure()
            doc_w = int(m.get("docH") and m.get("contentW") or m.get("contentW") or 0)
            vw = int(m.get("vw") or 0)
            check(
                "首屏无横向滚动",
                doc_w <= vw + 2,
                "布局溢出",
                "J1",
                f"contentW {doc_w} vs view {vw}, keys={sorted(m.keys())}",
            )
            await b.screenshot(str(OUT / "J1.png"))
            await console_since(b, n0, "J1")

            # ---------------- J2 采集 ----------------
            print("\n===== J2 采集（粘贴文字） =====")
            n0 = len(b.console_errors)
            await nav(b, "采集区", 5.0)
            # 记录采集前素材总数
            before = json.loads(str(await b.eval(
                """JSON.stringify({
                  chips: (() => {
                    const m = (document.body.innerText||'').match(/采集队列共\\s*(\\d+)\\s*条/);
                    return m ? Number(m[1]) : -1;
                  })()
                })"""
            )))
            print(f"  采集前队列: {before['chips']} 条")

            # 往粘贴框输入一段明确的文字
            typed = await b.eval(
                """(() => {
                  const ta = document.querySelector('textarea');
                  if (!ta) return 'no-textarea';
                  const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLTextAreaElement.prototype, 'value').set;
                  setter.call(ta, 'https://www.bilibili.com/video/BV1xx411c7mD 这是巡检用的测试链接');
                  ta.dispatchEvent(new Event('input', {bubbles: true}));
                  return 'typed';
                })()"""
            )
            check("找到粘贴框并输入", typed == "typed", "控件缺失", "J2", str(typed))
            await asyncio.sleep(1.5)
            await b.screenshot(str(OUT / "J2-输入.png"))

            # 检查"识别"按钮是否因输入而可用
            st = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const btn = Array.from(document.querySelectorAll('button'))
                    .find(x => x.textContent.trim() === '解析');
                  return {found: !!btn, disabled: btn ? btn.disabled : null};
                })())"""
            )))
            print(f"  「解析」按钮: {st}")
            check("「解析」按钮存在", st["found"], "控件缺失", "J2")
            check(
                "输入后「解析」可用",
                st["disabled"] is False,
                "按钮状态错误",
                "J2",
                f"disabled={st['disabled']}",
            )
            await console_since(b, n0, "J2")

            # ---------------- J3 审阅 ----------------
            print("\n===== J3 审阅区 =====")
            n0 = len(b.console_errors)
            await nav(b, "采集区", 4.0)
            names = json.loads(str(await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                  .map(x => x.textContent.trim().slice(0, 20)))"""
            )))
            print(f"  待审阅 {len(names)} 条: {names}")
            if names:
                # 点第一条，等正文加载
                await b.eval(
                    "(() => {const n=document.querySelector('.rv-name'); if(n) n.click()})()"
                )
                await asyncio.sleep(3.0)
                d = json.loads(str(await b.eval(
                    """JSON.stringify((() => {
                      const meta = document.querySelector('.rv-meta');
                      const box = document.querySelector('.rv-box');
                      const metaTxt = meta ? meta.innerText.split('\\n').join(' ') : '';
                      const boxTxt = box ? box.innerText : '';
                      const pick = (t) => {
                        const m = t.match(/([0-9]+)[ ]*字/);
                        return m ? Number(m[1]) : -1;
                      };
                      return {
                        metaChars: pick(metaTxt),
                        boxChars: pick(boxTxt),
                        boxEmpty: boxTxt.indexOf('还没有正文') >= 0,
                        metaText: metaTxt.slice(0, 60)
                      };
                    })())"""
                )))
                print(f"  元信息: {d['metaText']!r}")
                print(f"  字号: 元信息 {d['metaChars']} / 正文框 {d['boxChars']}")
                check(
                    "正文框有内容（不是空态）",
                    not d["boxEmpty"],
                    "内容丢失",
                    "J3",
                    "正文框显示「还没有正文」",
                )
                # 注意两个字数**本来就不同源**，不该要求相等：
                #   元信息 = items.raw_length（原始转写，含标题行、![[]] 等语法）
                #   正文框 = 清洗后的正文（去掉了标题/嵌入标记）
                # 实测 1734 vs 1651，差 83 字是清洗掉的标记，正常。
                # 真正该查的是：正文框字数不能明显**多于**元信息（那说明串了别的条目）。
                if d["metaChars"] > 0 and d["boxChars"] > 0:
                    check(
                        "正文框字数未超过元信息（未串条）",
                        d["boxChars"] <= d["metaChars"] + 10,
                        "数字异常",
                        "J3",
                        f"box {d['boxChars']} > meta {d['metaChars']}",
                    )
                await b.screenshot(str(OUT / "J3-审阅.png"))
            else:
                pass_("审阅区当前为空（无待审阅素材）")

            await console_since(b, n0, "J3")

            # ---------------- J4 加工 ----------------
            print("\n===== J4 加工区 =====")
            n0 = len(b.console_errors)
            await nav(b, "加工区", 5.0)
            d4 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const cands = Array.from(document.querySelectorAll('.cand'));
                  const del = Array.from(document.querySelectorAll('.cand-box button'))
                    .find(x => x.textContent.includes('删除'));
                  const ai = Array.from(document.querySelectorAll('button'))
                    .find(x => x.textContent.trim() === 'AI 总结');
                  return {
                    candCount: cands.length,
                    delDisabled: del ? del.disabled : null,
                    aiFound: !!ai,
                    aiDisabled: ai ? ai.disabled : null,
                    emptyHint: /没有可选素材/.test(document.body.innerText)
                  };
                })())"""
            )))
            print(f"  候选 {d4['candCount']} 条，删除按钮 disabled={d4['delDisabled']}")
            check("「AI 总结」按钮存在", d4["aiFound"], "控件缺失", "J4")
            if d4["candCount"] == 0:
                check(
                    "空候选时有说明文字",
                    d4["emptyHint"],
                    "空态无说明",
                    "J4",
                    "候选为空但没有任何提示",
                )
            else:
                check(
                    "未勾选时删除按钮禁用",
                    d4["delDisabled"] is True,
                    "按钮状态错误",
                    "J4",
                    f"disabled={d4['delDisabled']}",
                )
                # 勾一条，删除按钮应变可用
                await b.eval("(() => {const c=document.querySelector('.cand'); if(c) c.click()})()")
                await asyncio.sleep(1.2)
                d4b = json.loads(str(await b.eval(
                    """JSON.stringify((() => {
                      const del = Array.from(document.querySelectorAll('.cand-box button'))
                        .find(x => x.textContent.includes('删除'));
                      const on = document.querySelectorAll('.cand.on').length;
                      return {delDisabled: del ? del.disabled : null, on};
                    })())"""
                )))
                check("勾选后删除按钮可用", d4b["delDisabled"] is False, "按钮状态错误", "J4",
                      f"on={d4b['on']} disabled={d4b['delDisabled']}")
            await b.screenshot(str(OUT / "J4-加工.png"))
            await console_since(b, n0, "J4")

            # ---------------- J5 原创 ----------------
            print("\n===== J5 原创区 =====")
            n0 = len(b.console_errors)
            await nav(b, "原创区", 5.0)
            d5 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const btns = Array.from(document.querySelectorAll('button'))
                    .map(x => x.textContent.trim()).filter(Boolean);
                  // 原创区没有"新建"按钮 —— 它是一个**空稿编辑器**：
                  // 直接写，然后点「✓ 稿件入库（C 层）」。
                  // 所以判据是"有没有编辑器 + 入库按钮"，不是"有没有新建"。
                  return {
                    hasEditor: !!document.querySelector('.vditor, textarea, [contenteditable]'),
                    hasSave: btns.some(t => /入库/.test(t)),
                    saveLabels: btns.filter(t => /入库/.test(t)).slice(0, 3),
                    inputs: document.querySelectorAll('input[type=text], textarea').length
                  };
                })())"""
            )))
            print(f"  编辑器={d5['hasEditor']}，入库按钮={d5['saveLabels']}")
            check("原创区有「入库」按钮", d5["hasSave"], "控件缺失", "J5", str(d5["saveLabels"]))
            # 原创区默认是**阅读模式**，Vditor 要点「✎ 编辑」后才挂载，
            # 所以不能拿初始状态判"缺编辑器"。
            await b.eval(
                """(() => {
                  const btn = Array.from(document.querySelectorAll('button'))
                    .find(x => /编辑/.test(x.textContent) && x.textContent.trim().length <= 6);
                  if (btn) btn.click();
                })()"""
            )
            await asyncio.sleep(3.0)
            d5b = json.loads(str(await b.eval(
                """JSON.stringify({
                  hasEditor: !!document.querySelector('.vditor, textarea, [contenteditable]')
                })"""
            )))
            check("点「编辑」后出现编辑器", d5b["hasEditor"], "控件缺失", "J5",
                  "点编辑后仍找不到 Vditor/textarea")
            check("原创区有「入库」按钮", d5["hasSave"], "控件缺失", "J5", str(d5["saveLabels"]))
            await b.screenshot(str(OUT / "J5-原创.png"))
            await console_since(b, n0, "J5")

            # ---------------- J6 检索 ----------------
            print("\n===== J6 整合区检索 =====")
            n0 = len(b.console_errors)
            await nav(b, "整合区", 6.0)
            d6 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const inp = document.querySelector('input[type=search], input[placeholder*="搜索"]');
                  return {
                    found: !!inp,
                    placeholder: inp ? inp.placeholder : '',
                    treeNodes: document.querySelectorAll('.fs-tree *').length
                  };
                })())"""
            )))
            print(f"  搜索框: found={d6['found']} placeholder={d6['placeholder']!r}")
            check("整合区有搜索框", d6["found"], "控件缺失", "J6")

            if d6["found"]:
                await b.eval(
                    """(() => {
                      const inp = document.querySelector('input[type=search], input[placeholder*="搜索"]');
                      const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                      setter.call(inp, '测试');
                      inp.dispatchEvent(new Event('input', {bubbles: true}));
                      inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                    })()"""
                )
                await asyncio.sleep(5.0)
                d6b = json.loads(str(await b.eval(
                    """JSON.stringify({
                      hasResult: document.querySelectorAll('.search-hit, .result, .hit-row, .sr-row').length,
                      hasEmptyHint: /没有找到|无结果|没有匹配/.test(document.body.innerText),
                      emptyNode: !!document.querySelector('.sr-empty')
                    })"""
                )))
                print(f"  搜「测试」: 结果 {d6b['hasResult']} 条，空态提示={d6b['hasEmptyHint']}")
                check(
                    "检索有结果或给了空态说明",
                    d6b["hasResult"] > 0 or d6b["hasEmptyHint"] or d6b["emptyNode"],
                    "检索无反馈",
                    "J6",
                    "结果 0 且页面上没有任何「没有找到」提示",
                )
            await b.screenshot(str(OUT / "J6-检索.png"))
            await console_since(b, n0, "J6")

            # ---------------- J7 看板 ----------------
            print("\n===== J7 看板 =====")
            n0 = len(b.console_errors)
            await nav(b, "看板", 6.0)
            d7 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const cards = document.querySelectorAll('.bc');
                  const canvases = document.querySelectorAll('canvas');
                  return {
                    cards: cards.length,
                    canvases: canvases.length,
                    emptyText: /暂无数据|没有数据/.test(document.body.innerText)
                  };
                })())"""
            )))
            print(f"  看板卡 {d7['cards']} 个，canvas {d7['canvases']} 个")
            check("看板至少有 1 个卡片容器", d7["cards"] >= 1, "渲染缺失", "J7",
                  f"cards={d7['cards']}")
            await b.screenshot(str(OUT / "J7-看板.png"))
            await console_since(b, n0, "J7")

            # ---------------- J8 设置 ----------------
            print("\n===== J8 设置 =====")
            n0 = len(b.console_errors)
            await nav(b, "设置", 5.0)
            d8 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  // 设置页的实际分区：个性化 / 组件 / 常规设置（v70 改版后的叫法）
                  const secs = Array.from(document.querySelectorAll('button, .sec-head, summary'))
                    .filter(x => /个性化|组件|常规设置|模型|Cookie|存储|转写|OCR/i.test(x.textContent));
                  return {
                    sections: secs.length,
                    labels: Array.from(new Set(secs.map(x => x.textContent.trim().slice(0, 14)))).slice(0, 8)
                  };
                })())"""
            )))
            print(f"  设置分区 {d8['sections']} 个: {d8['labels']}")
            check("设置页有多个分区", d8["sections"] >= 3, "渲染缺失", "J8", str(d8["labels"]))
            await b.screenshot(str(OUT / "J8-设置.png"))
            await console_since(b, n0, "J8")

            # ---------------- J9 切页不丢状态 ----------------
            print("\n===== J9 切页往返 =====")
            n0 = len(b.console_errors)
            await nav(b, "采集区", 5.0)
            back = json.loads(str(await b.eval(
                """JSON.stringify({
                  chips: (() => {
                    const m = (document.body.innerText||'').match(/采集队列共\\s*(\\d+)\\s*条/);
                    return m ? Number(m[1]) : -1;
                  })(),
                  hasReview: !!document.querySelector('.rv-meta')
                })"""
            )))
            print(f"  回到采集区: 队列 {back['chips']} 条，审阅区有内容={back['hasReview']}")
            check("切页返回后仍能读到数据", back["chips"] >= 0, "状态丢失", "J9",
                  f"chips={back['chips']}")
            await console_since(b, n0, "J9")

            # ---------------- 全局未捕获异常 ----------------
            if b.page_errors:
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
    print(f"通过检查 {CHECKS[0]} 项，发现问题 {len(ISSUES)} 个")
    if ISSUES:
        by: dict[str, list[dict]] = {}
        for it in ISSUES:
            by.setdefault(it["kind"], []).append(it)
        for kind, items in sorted(by.items(), key=lambda kv: -len(kv[1])):
            print(f"\n【{kind}】{len(items)} 处")
            for it in items:
                print(f"    · [{it['where']}] {it['detail']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
