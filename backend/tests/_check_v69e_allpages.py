"""把**全部前端页面**导出成一个离线可看的 HTML（v69e）。

用户要求（2026-11-22）：「以后除了 md 还要全部的前端」→「是 html」。

所以产物是 **一个 .html 文件**，而不是一堆 PNG：
  · 顶部标签页切换 9 个页面 + 阅读页；
  · 每页是渲染后的真实 DOM（原样保留 class / 结构）；
  · 全部 CSS 内联（构建产物 assets/*.css 拼接），断网也能看；
  · canvas 元素转成 base64 图片（图谱/图表是画布画的，不转会是一片空白）。

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v69e_allpages.py            # 隔离空库
    ../.venv/Scripts/python.exe tests/_check_v69e_allpages.py --port 7688  # 连在跑的实例
    ../.venv/Scripts/python.exe tests/_check_v69e_allpages.py --seed       # 隔离库 + 种子数据

**--seed 与不带的区别**：空库只能验"布局没崩、空态文案对"；
有数据才能验图表真的画了、列表真的有内容。两轮都该看
（项目记忆：空库时图表走空态分支不产 SVG，会把"没数据"误判成"功能没做"）。
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIST = BACKEND_DIR.parent / "frontend" / "dist"
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402

PAGES = [
    ("/workbench", "采集区"),
    ("/process", "加工区"),
    ("/original", "原创区"),
    # 注意：`/` 会被 router.beforeEach 首次进入时重定向到 /workbench
    # （v68 用户要求：启动默认页改为采集区）。所以抓整合区要带一个
    # 无害的 query —— 守卫只对"无 query 的根路径"改道。
    ("/?full=1", "整合区"),
    ("/files", "文件管理"),
    ("/stats", "数据看板"),
    ("/status", "任务状态"),
    ("/queue", "队列"),
    ("/manage", "设置"),
]

OUT = BACKEND_DIR.parent / "frontend-preview.html"


# ---------------------------------------------------------------- 抓取

# 在页面里执行：canvas → img，去 script，返回 #app 的 outerHTML。
# 为什么要转 canvas：图谱和图表都是 <canvas> 画的，
# outerHTML 只会留一个空标签，导出后那片区域是黑的。
EXPORT_JS = r"""
(() => {
  const box = document.getElementById('app') || document.body
  // canvas → img（toDataURL 在跨域污染时会抛错，逐张兜住）
  box.querySelectorAll('canvas').forEach((cv) => {
    try {
      const src = cv.toDataURL('image/png')
      if (!src || src === 'data:,') return
      const img = document.createElement('img')
      img.src = src
      const r = cv.getBoundingClientRect()
      img.width = Math.max(1, Math.round(r.width))
      img.height = Math.max(1, Math.round(r.height))
      img.style.width = Math.max(1, Math.round(r.width)) + 'px'
      img.style.height = Math.max(1, Math.round(r.height)) + 'px'
      img.style.display = 'block'
      img.setAttribute('data-from-canvas', '1')
      cv.replaceWith(img)
    } catch (e) { /* 污染的画布留着占位 */ }
  })
  // 视频/音频在静态页里没意义，换成占位块
  box.querySelectorAll('video, audio').forEach((el) => {
    const d = document.createElement('div')
    d.textContent = el.tagName === 'VIDEO' ? '▶ 视频（预览不含媒体本体）' : '♪ 音频'
    d.className = el.className
    d.style.cssText = 'padding:10px;border:1px dashed var(--border);border-radius:8px;' +
      'color:var(--text-dim);font-size:12px'
    el.replaceWith(d)
  })
  return box.innerHTML
})()
"""


async def shoot(base: str) -> list[dict]:
    pages: list[dict] = []
    async with Browser(width=1440, height=900) as b:
        for path, label in PAGES:
            extra = ""
            try:
                await b.goto(f"{base}{path}", settle=2.6)
                await b.wait_for(
                    "!!(document.querySelector('.card') || document.querySelector('main') "
                    "|| document.querySelector('.page') || document.getElementById('app'))",
                    25,
                )
                await asyncio.sleep(1.7)
                # 整合区自带图谱 canvas，单独验一下"真的画了东西"。
                #
                # 注意顺序：必须在**抓 innerHTML 之前**量。
                # 抓取时 EXPORT_JS 会把 canvas 换成 <img> 并移除 canvas，
                # 之后再 document.querySelector('canvas') 自然什么都没有 ——
                # 第一次跑就是这里报 -1（看着像"图谱没渲染"，其实是量晚了一步）。
                if path.startswith("/?full"):
                    try:
                        await b.wait_for("!!document.querySelector('canvas')", 12)
                    except Exception:  # noqa: BLE001
                        pass
                    cnt = await b.eval(
                        """(() => {
                          const cv = document.querySelector('canvas');
                          if (!cv) return -1;
                          const c = cv.getContext('2d');
                          const d = c.getImageData(0, 0, cv.width, cv.height).data;
                          let lit = 0;
                          for (let i = 0; i < d.length; i += 4) {
                            if (d[i] > 60 || d[i+1] > 60 || d[i+2] > 60) lit++;
                          }
                          return lit;
                        })()"""
                    )
                    extra = f" 画布亮点={cnt}"
                    if cnt == -1:
                        print(f"  !! 警告：{label} 没找到 canvas（图谱可能没挂载）")
                    elif isinstance(cnt, int) and cnt < 5000:
                        print(f"  !! 警告：{label} 的画布几乎全黑（{cnt} 个亮点）")

                inner = await b.eval(EXPORT_JS)
                pages.append({"label": label, "path": path, "html": str(inner or "")})
                print(f"  OK   {label:8s} {path:12s} {len(str(inner or '')):>7} 字符{extra}")
            except Exception as exc:  # noqa: BLE001
                print(f"  FAIL {label:8s} {path:12s} {type(exc).__name__}: {exc}")

        # 阅读页：需要真实笔记路径
        try:
            st, tree = _get(f"{base}/api/workbench/vault-tree")
            note = _first_note(tree)
            if note:
                from urllib.parse import quote

                enc = "/".join(
                    quote(seg) for seg in str(note).replace("\\", "/").split("/")
                )
                await b.goto(f"{base}/note/{enc}", settle=3.0)
                await b.wait_for("!!document.querySelector('.card')", 25)
                await asyncio.sleep(1.2)
                inner = await b.eval(EXPORT_JS)
                pages.append(
                    {"label": "阅读页", "path": f"/note/{note}", "html": str(inner or "")}
                )
                print(f"  OK   阅读页   /note/...    {len(str(inner or '')):>7} 字符")
            else:
                print("  SKIP 阅读页（库里没有 md）")
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL 阅读页 {type(exc).__name__}: {exc}")

        errs = list(b.console_errors) + list(b.page_errors)

    # 自检：任何两页的 DOM 完全一样 → 说明抓错了（重定向/未渲染）。
    # 踩过的坑：`/` 被 router 守卫重定向到 /workbench，两页字符数一模一样
    # （都 8060），但脚本只报"OK"，全程静默 —— 预览里就少了一整页。
    seen: dict[str, str] = {}
    for p in pages:
        h = p.get("html") or ""
        # 只比长度+前 400 字符，够识别"同一页面"
        key = f"{len(h)}:{h[:400]}"
        if key in seen:
            print(f"  !! 警告：{p['label']} 与 {seen[key]} 的 DOM 完全相同（疑似重定向）")
        else:
            seen[key] = p["label"]

    return pages, errs


def _get(url: str):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with op.open(url, timeout=30) as r:
        return r.status, json.loads(r.read().decode())


def _first_note(node) -> str | None:
    if isinstance(node, dict):
        p = str(node.get("path") or "")
        if p.lower().endswith(".md"):
            return p
        for key in ("children", "nodes", "files", "tree"):
            got = _first_note(node.get(key))
            if got:
                return got
        return None
    if isinstance(node, list):
        for it in node:
            got = _first_note(it)
            if got:
                return got
    return None


# ---------------------------------------------------------------- 组装

def collect_css() -> str:
    """把构建产物里的全部 CSS 拼起来（去 @charset，避免非首条报错）。"""
    d = FRONTEND_DIST / "assets"
    parts: list[str] = []
    if d.is_dir():
        for f in sorted(d.glob("*.css")):
            try:
                t = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            t = re.sub(r"@charset[^;]+;", "", t)
            parts.append(f"/* {f.name} */\n{t}")
    if not parts:
        return "/* 没找到构建产物的 CSS，样式会退化 */"
    return "\n".join(parts)


def build_html(pages: list[dict], errs: list[str]) -> str:
    css = collect_css()
    tabs = []
    panes = []
    for i, p in enumerate(pages):
        active = " active" if i == 0 else ""
        tabs.append(
            f'<button class="pv-tab{active}" data-i="{i}">{html.escape(p["label"])}'
            f'<i>{html.escape(p["path"])}</i></button>'
        )
        # 页面本体：固定 1440×900 的框，内部可滚动（真实页面本来就能滚）
        panes.append(
            f'<section class="pv-pane{active}" data-i="{i}">'
            f'<div class="pv-frame"><div class="app-root">{p["html"]}</div></div>'
            f"</section>"
        )

    err_block = ""
    if errs:
        items = "".join(f"<li>{html.escape(str(e))}</li>" for e in errs[:20])
        err_block = (
            f'<details class="errs"><summary>控制台错误 {len(errs)} 条</summary>'
            f"<ul>{items}</ul></details>"
        )

    return f"""<!doctype html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SecondBrain · 全页预览</title>
<style>
{css}
</style>
<style>
/* ---- 预览外壳 ----
   放在**所有被测 CSS 之后**，且类名统一 pv- 前缀：
   内嵌页面里也可能有 .tab / .card / .top 这类常见类名，
   不加前缀会互相串（实测外壳原来只有 10 个标签，却选中了 18 个 ——
   另外 8 个来自被截页面的 .tab）。 */

:root {{ color-scheme: dark; }}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; height: 100%; }}
body {{
  background: #0b0e13; color: #e6ecf5;
  font: 13px/1.5 -apple-system, "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
  display: flex; flex-direction: column; height: 100vh;
}}
.pv-top {{
  display: flex; align-items: center; gap: 10px;
  padding: 10px 14px; border-bottom: 1px solid #1e2633;
  background: #0f131a; flex: 0 0 auto; flex-wrap: wrap;
}}
.pv-brand {{ font-weight: 600; font-size: 13.5px; }}
.pv-meta {{ color: #7d8899; font-size: 11.5px; }}
.tabs {{ display: flex; gap: 4px; flex-wrap: wrap; margin-left: auto; }}
.pv-tab {{
  border: 1px solid #232c3a; background: #141a23; color: #aab4c2;
  border-radius: 7px; padding: 5px 10px; cursor: pointer; font: inherit; font-size: 12px;
  display: inline-flex; align-items: baseline; gap: 5px;
}}
.pv-tab i {{ font-style: normal; color: #5d6878; font-size: 10.5px; }}
.pv-tab:hover {{ border-color: #33405a; color: #d8e1ee; }}
.pv-tab.active {{ background: #1b2637; border-color: #3d7eff; color: #fff; }}
.pv-stage {{ flex: 1; min-height: 0; position: relative; overflow: hidden; }}
.pv-pane {{ position: absolute; inset: 0; display: none; overflow: auto; padding: 14px; }}
.pv-pane.active {{ display: block; }}
/* 页面框：模拟 1440×900 视口；缩放让整页能塞进预览宽度 */
.pv-frame {{
  width: 1440px; height: 900px; margin: 0 auto; overflow: hidden;
  border: 1px solid #232c3a; border-radius: 10px; background: #0d1117;
  transform-origin: top center;
}}
.app-root {{ width: 1440px; height: 900px; overflow: hidden; position: relative; }}
.errs {{ padding: 6px 14px; background: #2a1a1a; color: #ffb4a8; font-size: 11.5px; }}
.errs ul {{ margin: 6px 0 6px 18px; }}
.hint {{ padding: 4px 14px 10px; color: #5d6878; font-size: 11px; }}
</style>
</head>
<body>
<div class="pv-top">
  <span class="pv-brand">SecondBrain · 全页预览</span>
  <span class="pv-meta">{len(pages)} 个页面 · 生成于 {time.strftime('%Y-%m-%d %H:%M')}</span>
  <div class="pv-tabs">{''.join(tabs)}</div>
</div>
{err_block}
<div class="pv-stage">{''.join(panes)}</div>
<div class="hint">点上方标签切换页面。每页是 1440×900 的真实渲染结果，框内可滚动；窗口窄时会等比缩放。</div>
<script>
// 标签切换
const tabs = Array.from(document.querySelectorAll('.pv-tab'));
const panes = Array.from(document.querySelectorAll('.pv-pane'));
tabs.forEach((t) => t.addEventListener('click', () => {{
  const i = t.dataset.i;
  tabs.forEach((x) => x.classList.toggle('active', x.dataset.i === i));
  panes.forEach((x) => x.classList.toggle('active', x.dataset.i === i));
  fit();
}}));
// 等比缩放：让 1440 宽的页面框适配预览区宽度
function fit() {{
  const pane = document.querySelector('.pv-pane.active');
  if (!pane) return;
  const avail = pane.clientWidth - 28;
  const s = Math.min(1, avail / 1440);
  document.querySelectorAll('.pv-frame').forEach((f) => {{
    f.style.transform = 'scale(' + s + ')';
    f.style.height = (900 * s) + 'px';
    f.style.marginBottom = '0px';
  }});
}}
window.addEventListener('resize', fit);
fit();
</script>
</body>
</html>"""


# ---------------------------------------------------------------- 实例

def boot_isolated(seed: bool) -> tuple[object, int]:
    """起隔离实例。seed=True 时先灌种子数据（有图表内容可看）。"""
    import shutil
    import tempfile

    import _check_v67_ui as m
    from test_isolation import make_isolated_home

    # 统一隔离（v69l）：以前手写 re.sub 只改 path/data_dir/db_path，
    # 漏了 model_dir（真实 config.toml 里是绝对路径）——
    # 结果涉及模型的操作会落到用户真实目录。见 test_isolation 注释。
    home = make_isolated_home("sb_pv_")

    # **必须把隔离库的模型目录接到真实模型**（v70av）。
    #
    # `make_isolated_home` 造出的 `data/models/` 是**空目录**，而
    # `rewrite_cfg` 把 `model_dir` 指到了那个空目录 → `_model_ready()` 为 False
    # → embedding 退化成 hash → 语义召回完全不生效。
    #
    # 后果不是"预览稍微差点"：整合区的搜索结果里**永远不会出现「语义」标签**，
    # 而截图脚本照样产出 PNG、页面照样能看 —— 预览变成了假绿。
    # 实测就是这么发现的：种子阶段打印 "[warn] embedding 不可用"。
    from _check_v70_flow_ui import link_models

    if not link_models(home):
        print("[warn] 模型软链接失败：语义召回不可用，整合区不会有「语义」标签")

    if seed:
        # 复用 v69d 的种子逻辑（24 篇笔记 + 附件 + 分区 + 向量）
        import _check_v69d_seed as sd

        sd.seed(home)
        print("[preview] 已灌种子数据")

    m.REAL_HOME = home
    port = m.free_port()
    proc = m.start_server(port)
    return proc, port


def main() -> int:
    args = sys.argv[1:]
    port = None
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    seed = "--seed" in args
    # v71z：连**真实库**导一份（用户要"把改完的效果给我看"）。
    # 默认的隔离实例是空库，文件树/图谱全空，看不出这次修的到底是什么。
    # 只读用途 —— 这个文件里不写任何东西。
    real = "--real" in args

    proc = None
    if port is None:
        if real:
            import _check_v67_ui as m

            # 真实库位置由环境变量给，不把开发机路径写进版本库。
            # 没设时退回 _check_v67_ui 自己的默认值（可由使用者按需改）。
            env_real = os.environ.get("SECOND_BRAIN_HOME")
            if env_real:
                m.REAL_HOME = Path(env_real)
            port = m.free_port()
            proc = m.start_server(port)
            print(f"[preview] 真实库实例 @ {port}")
        else:
            proc, port = boot_isolated(seed)
            print(f"[preview] 隔离实例 @ {port}（{'种子库' if seed else '空库'}）")

    base = f"http://127.0.0.1:{port}"
    for _ in range(90):
        try:
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with op.open(f"{base}/api/health", timeout=3) as r:
                if r.status == 200:
                    break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.4)

    print(f"[preview] 开始抓取 {len(PAGES)}+1 个页面")
    try:
        pages, errs = asyncio.run(shoot(base))
    finally:
        if proc is not None:
            proc.terminate()

    if not pages:
        print("!! 一个页面都没抓到")
        return 1

    OUT.write_text(build_html(pages, errs), encoding="utf-8")
    size = OUT.stat().st_size / 1024
    print(f"\n[preview] 已生成 {OUT}（{size:.0f} KB，{len(pages)} 页）")
    if errs:
        print(f"[preview] 控制台错误 {len(errs)} 条（已写进 HTML）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
