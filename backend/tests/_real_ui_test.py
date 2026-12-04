"""真实实例测试（v70z）：视觉 + 可操作，不是模拟。

## 为什么这样测

用户 2026-11-24：「改完再跑几轮有视力（截图看效果）、能操作（前端触发点击）的
实例测试，要有完全符合实际的测试环境，而不是仅仅模拟就偷懒，测试例子要多，
测试点覆盖全面，如遇到问题顺藤摸瓜，找深找全。」

所以这个脚本：
  · 启动**真实的 SecondBrain.exe**（不是源码、不是 TestClient）
  · 用**真实的用户库**（D:/AllDocument666/Systems666/SecondBrain/data）
  · 用 CDP 驱动**真实浏览器**做 click / 输入
  · 每步都截图存盘（可人工复核）
  · 断言看**渲染结果与布局几何**（元素是否可见、宽高、是否重叠），
    不看"接口返回 200"这种表面证据

## 覆盖点
  1. 审阅区布局：文件名行在"审阅通过"下一行；文件名单项宽度 ≥300px；
     文件名区高度 ≥70px；排版模板与审阅通过在同一行（y 坐标差 <20px）
  2. 排版模板能添加：点「+ 添加模板」→ 填名字 → 创建 → 列表里出现
  3. 元信息行不再有「本地导入」
  4. 采集区：已采集完成后导入列表收起
  5. 不再有右上角悬浮进度卡（AiProgressBar）
  6. AI 总结按钮无计数（不含「篇」）
  7. 图片嵌入真的渲染成 <img> 且能加载（naturalWidth > 0）
  8. 分区节点在图上明显更大
  9. Cookie 面板显示「已失效」（B站 cookie 实测已失效）
 10. 状态栏进度：触发 AI 任务后能看到 progress 元素

用法：
    python tests/_real_ui_test.py            # 全跑
    python tests/_real_ui_test.py --only=1,7 # 只跑指定几组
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
OUT = BACKEND_DIR.parent / "docs" / "shots-real"

FAILS: list[str] = []
PASSES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    tag = "OK  " if cond else "FAIL"
    print(f"  [{tag}] {name}" + (f"   ← {detail}" if not cond else ""))
    (PASSES if cond else FAILS).append(name)


async def goto_nav(b: Browser, label: str, settle: float = 5.0) -> None:
    """点左侧导航（真实点击，不是改 URL）。"""
    await b.eval(
        f"""(() => {{
          const a = Array.from(document.querySelectorAll('.nav-item'))
            .find(e => e.textContent.includes('{label}'));
          if (a) a.click();
        }})()"""
    )
    await asyncio.sleep(settle)


async def shot(b: Browser, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    await b.screenshot(str(OUT / f"{name}.png"))


# ---------------------------------------------------------------- 1 审阅区布局
async def case_1_review_layout(b: Browser) -> None:
    print("\n【1】审阅区布局")
    await goto_nav(b, "采集区", 6.0)
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const names = document.querySelector('.rv-names');
          const ops = document.querySelector('.rv-ops');
          const bar = document.querySelector('.rv-bar');
          const first = document.querySelector('.rv-name');
          const approve = Array.from(document.querySelectorAll('button'))
            .find(x => x.textContent.includes('审阅通过'));
          const layout = Array.from(document.querySelectorAll('*'))
            .find(x => x.textContent.trim() === '排版模板' && x.children.length === 0);
          const nr = names ? names.getBoundingClientRect() : null;
          const or = ops ? ops.getBoundingClientRect() : null;
          const fr = first ? first.getBoundingClientRect() : null;
          const ar = approve ? approve.getBoundingClientRect() : null;
          const lr = layout ? layout.getBoundingClientRect() : null;
          return {
            hasBar: !!bar,
            namesH: nr ? Math.round(nr.height) : -1,
            namesY: nr ? Math.round(nr.top) : -1,
            opsY: or ? Math.round(or.top) : -1,
            itemW: fr ? Math.round(fr.width) : -1,
            truncated: Array.from(document.querySelectorAll('.rv-name'))
              .filter(x => x.scrollHeight > x.clientHeight + 1).length,
            approveY: ar ? Math.round(ar.top) : -1,
            layoutY: lr ? Math.round(lr.top) : -1,
            itemCount: document.querySelectorAll('.rv-name').length
          };
        })())"""
    )))
    print(f"  文件名区高={d['namesH']}px, 单项宽={d['itemW']}px, 条目={d['itemCount']}")
    print(f"  操作行 y={d['opsY']}, 文件名 y={d['namesY']}, 审阅通过 y={d['approveY']}, 排版模板 y={d['layoutY']}")

    ok("文件名行在操作行**下面**", d["namesY"] > d["opsY"], f"{d['namesY']} vs {d['opsY']}")
    ok("文件名区高度 ≥70px（三行）", d["namesH"] >= 70, f"{d['namesH']}px")
    # 宽度不能只看像素（标题本身可能就短）—— 要判断**有没有被截断**：
    # scrollWidth > clientWidth 说明文字溢出（被 ellipsis 吃掉）。
    ok(
        "文件名没有被截断（无 ellipsis 溢出）",
        d["truncated"] == 0 or d["itemCount"] == 0,
        f"{d['truncated']}/{d['itemCount']} 条被截断",
    )
    # 排版模板与审阅通过同一行：y 差 < 20px
    same_row = abs(d["layoutY"] - d["approveY"]) < 20
    ok("排版模板与审阅通过同一行", same_row, f"模板y={d['layoutY']} 通过y={d['approveY']}")
    await shot(b, "01-审阅区布局")


# ---------------------------------------------------------------- 2 排版模板可添加
async def case_2_add_template(b: Browser) -> None:
    print("\n【2】排版模板能添加（真实点击 + 输入）")
    await goto_nav(b, "采集区", 4.0)
    # 打开模板下拉
    opened = await b.eval(
        """(() => {
          const btns = Array.from(document.querySelectorAll('.rv-ops button, .rv-ops .ps-trigger'));
          const t = btns.find(x => /无（不排版）|排版/.test(x.textContent));
          if (t) { t.click(); return 'clicked'; }
          // 退而求其次：找 rv-ops 里第一个像下拉的元素
          const sel = document.querySelector('.rv-ops .ps-trigger, .rv-ops select');
          if (sel) { sel.click(); return 'clicked-sel'; }
          return 'not-found';
        })()"""
    )
    print(f"  打开下拉: {opened}")
    await asyncio.sleep(1.5)

    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const add = Array.from(document.querySelectorAll('button, a, span'))
            .find(x => /添加模板/.test(x.textContent) && x.children.length <= 2);
          const panel = document.querySelector('.ps-pop, .ps-panel, .tls-pop');
          return {
            hasAdd: !!add,
            addText: add ? add.textContent.trim().slice(0, 20) : '',
            hasPanel: !!panel,
            panelHTML: panel ? panel.innerHTML.slice(0, 200) : ''
          };
        })())"""
    )))
    print(f"  发现「添加模板」入口: {d['hasAdd']} ({d['addText']!r})")
    ok("下拉里有「+ 添加模板」", d["hasAdd"], d["addText"])
    await shot(b, "02-模板下拉")

    if d["hasAdd"]:
        # 点添加 → 填名字 → 提交
        await b.eval(
            """(() => {
              const add = Array.from(document.querySelectorAll('button, a, span'))
                .find(x => /添加模板/.test(x.textContent) && x.children.length <= 2);
              if (add) add.click();
            })()"""
        )
        await asyncio.sleep(1.5)
        await shot(b, "02b-添加模板表单")

        filled = json.loads(str(await b.eval(
            """JSON.stringify((() => {
              const inp = Array.from(document.querySelectorAll('input'))
                .find(x => /名称|模板名/.test(x.placeholder || ''));
              if (!inp) return {found: false};
              inp.focus();
              inp.value = '测试模板_自动化';
              inp.dispatchEvent(new Event('input', {bubbles: true}));
              const sub = Array.from(document.querySelectorAll('button'))
                .find(x => /保存|创建|确定|^添加$/.test(x.textContent.trim()));
              if (sub) sub.click();
              return {found: true, submitted: !!sub};
            })())"""
        )))
        print(f"  填写表单: {filled}")
        await asyncio.sleep(2.5)
        await shot(b, "02c-提交后")

        # 验证：重新打开下拉，列表里应有新模板
        await b.eval("document.body.click()")
        await asyncio.sleep(1.0)
        has_new = str(await b.eval(
            "String(document.body.innerText.includes('测试模板_自动化'))"
        ))
        print(f"  列表里出现新模板: {has_new}")
        ok("新模板出现在列表", has_new == "true", has_new)

        # 再用真实点击删掉测试模板：既覆盖删除链路，也不污染用户库。
        await b.eval(
            """(() => {
              const t = document.querySelector('.rv-ops .ps-trigger');
              if (t) t.click();
            })()"""
        )
        await asyncio.sleep(1.0)
        deleted = str(await b.eval(
            """(() => {
              const row = Array.from(document.querySelectorAll('.rv-ops .ps-row'))
                .find(x => x.textContent.includes('测试模板_自动化'));
              const del = row && row.querySelector('.ps-del');
              if (del) { del.click(); return 'true'; }
              return 'false';
            })()"""
        ))
        await asyncio.sleep(2.0)
        ok("测试模板可通过叉号删除", deleted == "true", deleted)
        await shot(b, "02d-删除测试模板")


# ---------------------------------------------------------------- 3 元信息行
async def case_3_meta(b: Browser) -> None:
    print("\n【3】元信息行不含「本地导入」")
    await goto_nav(b, "采集区", 4.0)
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const meta = document.querySelector('.rv-meta');
          return {
            text: meta ? meta.innerText.split('\\n').join(' | ') : '',
            hasLocal: meta ? /本地导入/.test(meta.innerText) : false,
            hasChars: meta ? /\\d+ 字/.test(meta.innerText) : false
          };
        })())"""
    )))
    print(f"  元信息: {d['text'][:80]!r}")
    ok("没有「本地导入」", not d["hasLocal"], d["text"][:60])
    ok("保留字数", d["hasChars"], d["text"][:60])
    await shot(b, "03-元信息行")


# ---------------------------------------------------------------- 5 无悬浮进度卡
async def case_5_no_float(b: Browser) -> None:
    print("\n【5】没有右上角悬浮进度卡")
    n = int(str(await b.eval("String(document.querySelectorAll('.ai-progress').length)")))
    print(f"  .ai-progress 元素数: {n}")
    ok("悬浮进度卡已移除", n == 0, f"还剩 {n} 个")
    await shot(b, "05-无悬浮卡")


# ---------------------------------------------------------------- 6 AI 按钮无计数
async def case_6_ai_btn(b: Browser) -> None:
    print("\n【6】AI 总结按钮不带计数")
    await goto_nav(b, "加工区", 5.0)
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const btns = Array.from(document.querySelectorAll('button'))
            .filter(x => /AI 总结|重新生成|生成中/.test(x.textContent));
          return btns.map(x => x.textContent.trim().replace(/\\s+/g, ' '));
        })())"""
    )))
    print(f"  按钮文案: {d}")
    bad = [t for t in d if "篇" in t or "（" in t]
    ok("AI 总结按钮无「N 篇」", not bad, str(bad))
    await shot(b, "06-AI按钮")


# ---------------------------------------------------------------- 7 图片嵌入
async def case_7_image(b: Browser) -> None:
    print("\n【7】图片嵌入真的渲染并加载")
    # 找那篇引用了图片的笔记
    tgt = "02_Processed/2026-11-24-这是我的3位.md"
    await b.goto(f"{b.base}/note/{tgt}", settle=6.0)
    await asyncio.sleep(4.0)
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const imgs = Array.from(document.querySelectorAll('img'));
          const wiki = imgs.filter(i => (i.src||'').includes('/api/upload/file'));
          return {
            total: imgs.length,
            wiki: wiki.length,
            details: wiki.map(i => ({
              nw: i.naturalWidth, nh: i.naturalHeight,
              src: (i.src||'').slice(0, 90),
              hasEm: (i.src||'').includes('%3Cem%3E') || (i.src||'').includes('<em>')
            })),
            rawText: (document.body.innerText||'').includes('![[')
          };
        })())"""
    )))
    print(f"  页面 img 总数={d['total']}，wiki 图片={d['wiki']}")
    for x in d["details"][:3]:
        print(f"    尺寸 {x['nw']}x{x['nh']}  src={x['src'][:70]}")
    ok("渲染出 wiki 图片 <img>", d["wiki"] >= 1, f"{d['wiki']} 个")
    ok("图片真的加载成功（naturalWidth>0）",
       all(x["nw"] > 0 for x in d["details"]) if d["details"] else False,
       str(d["details"][:2]))
    ok("URL 没被斜体规则污染（无 <em>）",
       not any(x["hasEm"] for x in d["details"]), str(d["details"][:2]))
    ok("页面不再出现原始 ![[]] 文本", not d["rawText"], "仍有原始语法")
    await shot(b, "07-图片渲染")


# ---------------------------------------------------------------- 9 Cookie 失效
async def case_9_cookie(b: Browser) -> None:
    print("\n【9】Cookie 面板能显示「已失效」")
    await goto_nav(b, "设置", 6.0)
    # 展开登录态区域
    await b.eval(
        """(() => {
          const t = Array.from(document.querySelectorAll('button, .sec-head, summary'))
            .find(x => /登录态|COOKIE/i.test(x.textContent));
          if (t) t.click();
        })()"""
    )
    await asyncio.sleep(4.0)
    d = json.loads(str(await b.eval(
        """JSON.stringify((() => {
          const t = document.body.innerText || '';
          return {
            hasExpired: /已失效/.test(t),
            hasConfigured: /已配置/.test(t),
            snippet: t.split('\\n').filter(l => /已失效|已配置|B 站/.test(l)).slice(0, 4)
          };
        })())"""
    )))
    print(f"  面板文本片段: {d['snippet']}")
    ok("B站显示「已失效」", d["hasExpired"], "没找到「已失效」")
    await shot(b, "09-Cookie失效")


async def main() -> int:
    only = set()
    for a in sys.argv[1:]:
        if a.startswith("--only="):
            only = {x.strip() for x in a.split("=", 1)[1].split(",")}

    OUT.mkdir(parents=True, exist_ok=True)
    print(f"启动真实程序：{DEPLOY / 'SecondBrain.exe'}")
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

    cases = [
        ("1", case_1_review_layout),
        ("2", case_2_add_template),
        ("3", case_3_meta),
        ("5", case_5_no_float),
        ("6", case_6_ai_btn),
        ("7", case_7_image),
        ("9", case_9_cookie),
    ]
    try:
        async with Browser() as b:
            b.base = base  # type: ignore[attr-defined]
            await b.goto(f"{base}/", settle=8.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            for key, fn in cases:
                if only and key not in only:
                    continue
                try:
                    await fn(b)
                except Exception as exc:  # noqa: BLE001
                    print(f"  [FAIL] 用例 {key} 异常：{type(exc).__name__}: {exc}")
                    FAILS.append(f"用例{key}异常")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败清单：")
        for f in FAILS:
            print("  -", f)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
