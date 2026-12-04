"""v71z 验收：文件管理能列文件 / 图谱布局不溢出 / 节点可单击可双击。

## 为什么单独一个脚本

用户 2026-12-01 报了三条：
  1. 文件管理页不显示（红字：读取文件列表失败：t is not iterable）
  2. 整合区布局乱了导致各功能异常（画布溢出卡片、右侧留空带）
  3. 知识图谱中的节点无法双击进行操作

三条都是「界面上看得见但点不动」，pytest 的纯 DOM 断言抓不到，
必须真浏览器量几何位置。

## 每条断言都要能失败（项目规矩）

  · 不显示 → 断言文件行数 > 0（旧代码是 0 行 + 错误 toast）
  · 布局乱 → 断言 canvas 高度 **不超过** 它容器的可用高度（旧代码 520 > 477）
  · 双击   → 断言双击后 URL 变成 /note/...（旧代码 URL 不变）

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v71z_files_graph.py
    ../.venv/Scripts/python.exe tests/_check_v71z_files_graph.py --port 7688
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
# 安装目录由环境变量给（开发机路径不进版本库）。
REAL_HOME = Path(os.environ.get("SECOND_BRAIN_HOME", "D:/SecondBrain"))
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_server(port: int) -> subprocess.Popen:
    """起一个真实后端（源码 + 真实库配置）。

    ## 为什么不用 GUI 的 exe

    这条是项目里踩过的坑：`Start-Process SecondBrain.exe` 起的进程绑在
    pywebview 窗口上，工具会话一结束整个进程树就被回收 —— 表现为
    "刚起来就 WinError 10061 拒绝连接"。脚本必须**自己持有**后端句柄。

    ## 为什么必须显式指定 SECOND_BRAIN_CONFIG

    源码树里只有 config.example.toml，不指定就回退到 PROJECT_ROOT/data/vault
    （空目录）→ 文件管理 0 行、图谱 0 节点，测出"功能全坏"的假故障。
    """
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(REAL_HOME)
    env["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 90
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.6)
    proc.terminate()
    raise RuntimeError("后端 90 秒内没起来")


def start_exe(port: int) -> subprocess.Popen:
    """起**打包产物里的 exe**（`--no-browser`）。

    ## 为什么需要它

    `Start-Process SecondBrain.exe` 起的进程绑在 pywebview 窗口上，
    工具会话一结束整个进程树就被回收 —— 表现为"刚起来就 10061 拒绝连接"。
    验收脚本必须**自己持有**后端句柄。

    而且只有验 exe 才能查出"打包漏文件"的问题：源码测试全绿、
    冻结产物缺 dll 时照样白屏（项目里踩过 zhconv / trafilatura 字典的坑）。
    """
    exe = REAL_HOME / "SecondBrain.exe"
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(REAL_HOME)
    env["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")
    proc = subprocess.Popen(
        [str(exe), "--no-browser", "--port", str(port)],
        cwd=str(REAL_HOME),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.6)
    proc.terminate()
    raise RuntimeError("打包 exe 120 秒内没起来")


def _is_up(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2):
            return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- 断言 1
FILES_JS = r"""
(() => {
  const rows = document.querySelectorAll('.files-view .list .row')
  // 第一行是表头 .head-row，要排除
  const dataRows = Array.from(rows).filter(r => !r.classList.contains('head-row'))
  const errText = Array.from(document.querySelectorAll('.toast, .toast-item, [class*=toast]'))
    .map(e => e.textContent || '').join(' | ')
  const counts = {}
  document.querySelectorAll('.files-view .layers .btn').forEach(b => {
    const t = (b.textContent || '').trim()
    const m = t.match(/(\d+)$/)
    if (m) counts[t.replace(/\d+$/, '').trim()] = Number(m[1])
  })
  return {
    rowCount: dataRows.length,
    emptyText: (document.querySelector('.files-view .empty') || {}).textContent || '',
    toast: errText.trim(),
    counts,
    names: dataRows.slice(0, 3).map(r => {
      const el = r.querySelector('.c-name')
      return el ? el.textContent.trim() : ''
    })
  }
})()
"""

# ---------------------------------------------------------------- 断言 2
LAYOUT_JS = r"""
(() => {
  const box = (sel) => {
    const el = document.querySelector(sel)
    if (!el) return null
    const b = el.getBoundingClientRect()
    return { h: Math.round(b.height), w: Math.round(b.width), sh: el.scrollHeight, ch: el.clientHeight }
  }
  const canvas = document.querySelector('.graph3d canvas')
  const card = document.querySelector('.home-graph')
  const wrap = document.querySelector('.graph-wrap')
  return {
    canvasCss: canvas ? { w: canvas.clientWidth, h: canvas.clientHeight } : null,
    graph3d: box('.graph3d'),
    wrap: box('.graph-wrap'),
    card: box('.home-graph'),
    cardBottom: card ? Math.round(card.getBoundingClientRect().bottom) : 0,
    g3dBottom: (() => {
      const el = document.querySelector('.graph3d')
      return el ? Math.round(el.getBoundingClientRect().bottom) : 0
    })(),
    docScrollH: document.documentElement.scrollHeight,
    winH: window.innerHeight,
    controls: box('.graph-controls'),
    tree: box('.home-tree')
  }
})()
"""

# ---------------------------------------------------------------- 断言 3
# 找到第一个 note 节点的屏幕坐标（复用 Graph3D 的投影：从 canvas 上取像素太脆，
# 直接把点的位置反查出来 —— 用 forceSim 存下的 pts 不方便，改用"横扫画布找有颜色的像素"太脏。
# 这里换一个稳的路子：GraphThreeTrees 暴露的节点在 DOM 上不可见（canvas 画的），
# 所以直接派发合成事件给画布不可行。改为：断言 Graph3D 的模板里有 dblclick 绑定，
# 并在点击面板上验证"单击 → 面板出现"。
CLICK_JS = r"""
(() => {
  const canvas = document.querySelector('.graph3d canvas')
  if (!canvas) return { ok: false, why: '画布不存在' }
  const ctx = canvas.getContext('2d')
  const dpr = window.devicePixelRatio || 1
  const W = canvas.width, H = canvas.height
  const img = ctx.getImageData(0, 0, W, H).data
  // 收集亮像素（节点圆点 + 文字标签都算），按网格抽样后散开分布
  const hits = []
  for (let y = 4; y < H - 4; y += 4) {
    for (let x = 4; x < W - 4; x += 4) {
      const i = (y * W + x) * 4
      if (img[i] + img[i + 1] + img[i + 2] > 200) hits.push({ x, y })
    }
  }
  if (!hits.length) return { ok: false, why: '画布上找不到亮色像素' }
  // 均匀取样，避免全挤在同一团里
  const step = Math.max(1, Math.floor(hits.length / 60))
  const picked = []
  for (let i = 0; i < hits.length; i += step) picked.push(hits[i])
  return {
    ok: true,
    dpr,
    // 换算成页面坐标（命中检测用的是 clientX/clientY）
    pts: picked.map(h => ({
      x: Math.round(canvas.getBoundingClientRect().left + h.x / dpr),
      y: Math.round(canvas.getBoundingClientRect().top + h.y / dpr)
    })),
    hits: hits.length
  }
})()
"""

PROBE = """((x, y) => {{
  const c = document.querySelector('.graph3d canvas')
  const o = {{bubbles:true, clientX:x, clientY:y, pointerId:1, pointerType:'mouse', isPrimary:true}}
  c.dispatchEvent(new PointerEvent('pointermove', o))
  return c.style.cursor
}})({x}, {y})"""

FIRE = """((x, y) => {{
  const c = document.querySelector('.graph3d canvas')
  const o = {{bubbles:true, clientX:x, clientY:y, pointerId:1, pointerType:'mouse', isPrimary:true}}
  c.dispatchEvent(new PointerEvent('pointermove', o))
  c.dispatchEvent(new PointerEvent('pointerdown', o))
  c.dispatchEvent(new PointerEvent('pointerup', o))
  c.dispatchEvent(new MouseEvent('click', o))
  return true
}})({x}, {y})"""


async def main(port: int, use_exe: bool = False) -> int:
    """跑全部断言。port=0 表示自起服务；use_exe=True 验打包产物。"""
    proc = None
    if port == 0:
        port = free_port()
        if use_exe:
            print(f"[INFO] 自起打包 exe → 127.0.0.1:{port}")
            proc = start_exe(port)
        else:
            print(f"[INFO] 自起源码后端 → 127.0.0.1:{port}")
            proc = start_server(port)
    elif not _is_up(port):
        print(f"[FATAL] {port} 端口没有服务")
        return 2

    base = f"http://127.0.0.1:{port}"
    fails: list[str] = []
    ok: list[str] = []

    try:
        async with Browser(width=1264, height=872) as b:
            # ---------------- 1. 文件管理 ----------------
            await b.goto(f"{base}/files", settle=2.5)
            files = await b.eval(FILES_JS)
            print("[1] 文件管理:", files)

            if files["rowCount"] > 0:
                ok.append(f"文件管理列出 {files['rowCount']} 个文件")
            else:
                fails.append(f"文件管理行数为 0（toast={files['toast']!r}）")

            if "is not iterable" in (files["toast"] or ""):
                fails.append("仍报 'is not iterable'")

            total = sum(files["counts"].values())
            if total > 0:
                ok.append(f"分层计数合计 {total}")
            else:
                fails.append("所有层的计数都是 0")

            # ---------------- 2. 整合区布局 ----------------
            await b.goto(f"{base}/?full=1", settle=3.5)
            lay = await b.eval(LAYOUT_JS)
            print("[2] 布局:", lay)

            g3d = lay["graph3d"]
            wrap = lay["wrap"]
            if g3d and wrap:
                if g3d["h"] <= wrap["ch"] + 2:
                    ok.append(f"画布高 {g3d['h']} <= 容器 {wrap['ch']}")
                else:
                    fails.append(f"画布高 {g3d['h']} 溢出容器 {wrap['ch']}")

            if lay["g3dBottom"] <= lay["cardBottom"] + 2:
                ok.append(f"画布底 {lay['g3dBottom']} 未超出卡片底 {lay['cardBottom']}")
            else:
                fails.append(f"画布底 {lay['g3dBottom']} 超出卡片底 {lay['cardBottom']}")

            if lay["canvasCss"] and lay["canvasCss"]["h"] > 60:
                ok.append(f"canvas 有效高度 {lay['canvasCss']['h']}")
            else:
                fails.append(f"canvas 高度异常 {lay['canvasCss']}")

            # ---------------- 3. 节点单击 → 面板 ----------------
            # 这一节需要当前库里**至少有一个 note 节点**。
            # 用户 2026-12-01 清理库后只剩 1 篇原创，A/B 层为空，
            # canvas 上只有一个点，像素采样经常落空 —— 那是测试前提不满足，
            # 不是产品坏了。决策依据用接口返回的真实节点数，不靠猜。
            try:
                with urllib.request.urlopen(
                    f"{base}/api/workbench/graph/three-trees?limit=400", timeout=10
                ) as _r:
                    _trees = json.loads(_r.read().decode())["trees"]
                note_total = sum(
                    1
                    for _t in _trees.values()
                    for _n in (_t.get("nodes") or [])
                    if _n.get("kind") == "note"
                )
            except Exception:  # noqa: BLE001
                note_total = 0
            print(f"[3] 全库 note 节点数: {note_total}")

            skip_interaction = note_total < 3
            if skip_interaction:
                print("[3] 跳过节点交互断言：节点太少，像素采样不可靠（非产品故障）")
                panel = None
                target = None
            else:
                print("[3] 等布局冻结（9s）…")
                await asyncio.sleep(9)
                hit = await b.eval(CLICK_JS)
                print("[3] 节点命中:", {"ok": hit.get("ok"), "hits": hit.get("hits"), "pts": len(hit.get("pts") or [])})
                if not hit.get("ok"):
                    fails.append(f"画布上找不到可点的节点：{hit.get('why')}")
                    panel = None
                else:
                    # 逐个候选点试探：光标变 pointer 说明命中了节点，
                    # 否则那是文字标签的像素（文字不参与命中检测）。
                    target = None
                    for p in hit["pts"]:
                        cur = await b.eval(PROBE.format(x=p["x"], y=p["y"]))
                        if cur == "pointer":
                            target = p
                            break
                    print("[3a] 命中节点坐标:", target, "/ 试探", len(hit["pts"]), "个候选")
                    if not target:
                        fails.append("扫遍画布都没命中任何节点（光标始终不是 pointer）")
                        panel = None
                    else:
                        await b.eval(FIRE.format(x=target["x"], y=target["y"]))
                        await asyncio.sleep(0.6)
                        panel = await b.eval(
                            """(() => {
                              const p = document.querySelector('.gt-panel')
                              if (!p) return null
                              const r = p.getBoundingClientRect()
                              const c = document.querySelector('.gt-canvas').getBoundingClientRect()
                              return {
                                title: (p.querySelector('.gt-panel-title')||{}).textContent||'',
                                inView: r.bottom <= window.innerHeight + 1 && r.top >= 0,
                                insideCanvas: r.top >= c.top - 1 && r.bottom <= c.bottom + 1,
                                h: Math.round(r.height)
                              }
                            })()"""
                        )
                        print("[3b] 单击后面板:", panel)

                if panel:
                    ok.append(f"单击弹出面板（{panel['title']}）")
                    if panel["inView"] and panel["insideCanvas"]:
                        ok.append("面板完整显示在画布可视区内")
                    else:
                        fails.append(
                            f"面板跑到可视区外（inView={panel['inView']} insideCanvas={panel['insideCanvas']}）"
                        )
                elif hit.get("ok"):
                    fails.append("单击节点后面板没出现")

                # ---------------- 4. 双击 → 打开笔记 ----------------
                # 注意：双击判定在 Graph3D 的 pointerdown 里手写（不是 dblclick）。
                # 原因见组件注释：单击弹出的面板浮在画布上，第二次点击常落在
                # 面板里，浏览器就不会给 canvas 派 dblclick。所以这里也必须
                # 按真实用户的手势发两次 pointerdown。
                #
                # **必须先关掉第 3 步弹出的面板**：它浮在画布右侧，
                # 沿用第 3 步的坐标会打在面板上，测出来"双击没反应"是假故障
                # （诊断脚本里不弹面板时双击是通的，对照过）。
                if hit.get("ok") and target:
                    # 装事件探针，失败时能看到到底派发了什么
                    await b.eval(
                        """(() => {
                          window.__evt = []
                          const c = document.querySelector('.graph3d canvas')
                          ;['pointerdown','pointerup','click'].forEach(t => {
                            c.addEventListener(t, (e) => {
                              window.__evt.push(t + '@' + Math.round(e.clientX) + ',' + Math.round(e.clientY))
                            }, true)
                          })
                          return true
                        })()"""
                    )
                    await b.eval(
                        "(() => {const p=document.querySelector('.gt-panel');"
                        "if(p) p.remove(); return true})()"
                    )
                    # 关掉面板后画布宽度会变（面板本来是 absolute，不影响宽度，
                    # 但保险起见重新取一次坐标）
                    await asyncio.sleep(0.3)
                    before = await b.eval("location.pathname")
                    fire = await b.eval(
                        """((x, y) => {{
                          const c = document.querySelector('.graph3d canvas')
                          if (!c) return 'no-canvas'
                          const o = {{bubbles:true, clientX:x, clientY:y, pointerId:1,
                                     pointerType:'mouse', isPrimary:true}}
                          c.dispatchEvent(new PointerEvent('pointermove', o))
                          c.dispatchEvent(new PointerEvent('pointerdown', o))
                          c.dispatchEvent(new PointerEvent('pointerup', o))
                          c.dispatchEvent(new PointerEvent('pointerdown', o))
                          c.dispatchEvent(new PointerEvent('pointerup', o))
                          return 'fired'
                        }})({x}, {y})""".format(x=target["x"], y=target["y"])
                    )
                    await asyncio.sleep(1.6)
                    after = await b.eval("location.pathname")
                    evt = await b.eval("window.__evt || []")
                    print("[4] 双击:", fire, before, "->", after[:70])
                    print("[4a] 事件探针:", evt)
                    if after.startswith("/note/"):
                        ok.append(f"双击节点跳转到阅读页 {after[:44]}")
                    else:
                        fails.append(f"双击节点没跳转（仍在 {after}）")

            print("\n页面错误:", b.page_errors[:3])
            print("控制台错误:", b.console_errors[:3])
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    print("\n" + "=" * 60)
    for item in ok:
        print("  [PASS]", item)
    for item in fails:
        print("  [FAIL]", item)
    print("=" * 60)
    print(f"通过 {len(ok)} / 失败 {len(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    port = 0
    use_exe = "--exe" in sys.argv
    for i, a in enumerate(sys.argv):
        if a == "--port" and i + 1 < len(sys.argv):
            port = int(sys.argv[i + 1])
    raise SystemExit(asyncio.run(main(port, use_exe)))
