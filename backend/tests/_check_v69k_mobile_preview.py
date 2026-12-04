# ruff: noqa: E501, E402
"""手机端全页预览：390x844 下逐页抓真实 DOM，拼成一个可切换的 HTML。

与 `_check_v69e_allpages.py` 的区别：
  · 视口用 CDP `Emulation.setDeviceMetricsOverride` 真正模拟手机
    （只设 --window-size 会被 Chrome 的窗口最小宽度顶到 518px）；
  · 手机模拟不需要把 canvas 转成整页 base64（图谱本身在手机上就是小图），
    但仍然要转 —— 否则预览里那块是黑的。
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend")
sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend\tests")

import _check_v67_ui as m
from cdp_client import Browser

OUT = Path(r"D:\AllDocument666\Systems666\_new_repo\secondbrain\mobile-preview.html")

PAGES = [
    ("/workbench", "采集区"),
    ("/process", "加工区"),
    ("/original", "原创区"),
    ("/?full=1", "整合区"),
    ("/files", "文件管理"),
    ("/stats", "看板"),
    ("/status", "任务状态"),
    ("/manage", "设置"),
]

# 抓渲染后的 DOM：内联全部 CSS，canvas 转 base64（否则预览里那块是黑）
EXPORT_JS = """
(() => {
  const root = document.querySelector('#app') || document.body;
  // 把 canvas 换成 img（同一位置、同尺寸），否则导出后是空白
  root.querySelectorAll('canvas').forEach(cv => {
    try {
      const img = document.createElement('img');
      img.src = cv.toDataURL('image/png');
      img.width = cv.width; img.height = cv.height;
      img.setAttribute('data-from-canvas', '1');
      const st = getComputedStyle(cv);
      img.style.cssText = `max-width:100%;height:auto;display:block`;
      cv.replaceWith(img);
    } catch (e) {}
  });
  // 收集所有样式表（同源已加载的）
  let css = '';
  for (const sh of document.styleSheets) {
    try {
      for (const r of sh.cssRules) css += r.cssText + '\\n';
    } catch (e) {}
  }
  return JSON.stringify({ html: root.innerHTML, css });
})()
"""


def make_shell(pages: list[dict]) -> str:
    """拼预览外壳。

    **每个页面必须用 `<iframe srcdoc>` 装，不能直接塞进 div**（v69k 踩过）：
    CSS 媒体查询（`@media (max-width: 720px)`）是按**浏览器视口宽度**求值的，
    不是按元素宽度。直接把手机页面塞进 390px 的 div，在桌面浏览器里
    viewport 仍是 1100px → 媒体查询不命中 → 看到的是**桌面布局**
    （侧边栏竖排占左 150px），完全不像手机。

    iframe 有自己的 viewport，宽 390px → 媒体查询按 390 求值 → 真手机布局。
    `srcdoc` 内联 HTML，不产生外部文件依赖，离线可看。
    """
    tabs = "".join(
        f'<button class="mv-tab{" active" if i == 0 else ""}" data-i="{i}">'
        f"{html.escape(p['label'])}</button>"
        for i, p in enumerate(pages)
    )

    panes: list[str] = []
    for i, p in enumerate(pages):
        # 页面文档自带 CSS（内联在 <style> 里），viewport 声明成手机宽度
        doc = (
            "<!DOCTYPE html><html lang=zh-CN><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<style>{p['css']}</style>"
            # 关键：html/body 高度锁死，让 .app-shell 的 height:100% 有依据。
            #
            # 这里用 100vh（而不是写死 844px）—— iframe 的实际高度由 CSS 决定，
            # 写死像素会和外壳的 844 不一致，导致底部导航被切掉一半（实测）。
            # 100vh 在 iframe 里就是 iframe 的高度，永远对得上。
            "<style>html,body{margin:0;height:100%;overflow:hidden}"
            "#app{height:100%}</style>"
            f"</head><body><div id='app'>{p['html']}</div></body></html>"
        )
        panes.append(
            f'<section class="mv-pane{" active" if i == 0 else ""}" data-i="{i}">'
            f'<iframe class="mv-frame" srcdoc="{html.escape(doc, quote=True)}" '
            f'title="{html.escape(p["label"])}"></iframe></section>'
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SecondBrain 手机端预览</title>
<style>
/* 外壳样式：mv- 前缀避免与被测页面类名撞车。
   外壳**不引入被测页面的 CSS**（会被 iframe 隔离），所以这里只用固定色。 */
html,body{{margin:0;padding:0;background:#0f1115;color:#e6e8ee;
  font-family:system-ui,-apple-system,"Segoe UI",sans-serif}}
.mv-top{{position:sticky;top:0;z-index:99;background:#171a21;
  border-bottom:1px solid #2a2e37;padding:8px 10px}}
.mv-brand{{font-size:12px;color:#9aa0ad;margin-bottom:6px}}
.mv-tabs{{display:flex;gap:4px;overflow-x:auto;scrollbar-width:none}}
.mv-tabs::-webkit-scrollbar{{display:none}}
.mv-tab{{flex:none;padding:5px 10px;border-radius:999px;border:1px solid #2a2e37;
  background:#1d2129;color:#c7cbd4;font-size:12px;cursor:pointer}}
.mv-tab.active{{background:#4c6ef5;border-color:#4c6ef5;color:#fff}}
.mv-stage{{padding:14px;display:flex;justify-content:center}}
.mv-pane{{display:none}}
.mv-pane.active{{display:block}}
/* 手机机身：390x844 + 圆角 + 边框，iframe 内部自己处理布局 */
.mv-frame{{width:390px;height:844px;border:1px solid #2a2e37;
  border-radius:14px;background:#12151b;display:block;max-width:100%}}
</style></head>
<body>
<div class="mv-top">
  <div class="mv-brand">SecondBrain 手机端预览 · 390×844（iframe 独立视口，真机媒体查询生效）</div>
  <div class="mv-tabs">{tabs}</div>
</div>
<div class="mv-stage">{"".join(panes)}</div>
<script>
document.querySelectorAll('.mv-tab').forEach(t => {{
  t.onclick = () => {{
    document.querySelectorAll('.mv-tab').forEach(x => x.classList.remove('active'));
    document.querySelectorAll('.mv-pane').forEach(x => x.classList.remove('active'));
    t.classList.add('active');
    document.querySelector('.mv-pane[data-i="' + t.dataset.i + '"]').classList.add('active');
  }};
}});
</script>
</body></html>"""


async def main() -> tuple[list[dict], list[str]]:
    home = Path(tempfile.mkdtemp(prefix="sb_mprev_"))
    (home / "data").mkdir(parents=True)
    (home / "vault").mkdir(parents=True)
    real = Path(r"D:\AllDocument666\Systems666\SecondBrain\config\config.toml")
    cfg = real.read_text(encoding="utf-8") if real.exists() else ""
    for key, val in (
        ("path", (home / "vault").as_posix()),
        ("data_dir", (home / "data").as_posix()),
        ("db_path", (home / "data").as_posix() + "/secondbrain.db"),
    ):
        cfg = re.sub(rf'(?m)^{key}\s*=\s*".*"', f'{key} = "{val}"', cfg, count=1)
    (home / "config.toml").write_text(cfg, encoding="utf-8")
    sec = Path(r"D:\AllDocument666\Systems666\SecondBrain\config\secrets.json")
    if sec.exists():
        shutil.copy2(sec, home / "secrets.json")

    # 灌种子（让页面有内容，否则全是空态）
    try:
        sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend\tests")
        import _check_v69d_seed as seedmod

        seedmod.seed(home)
        print("[preview] 种子已灌")
    except Exception as exc:  # noqa: BLE001
        print(f"[preview] 种子失败（继续，页面会是空态）: {type(exc).__name__}: {exc}")

    m.REAL_HOME = home
    port = m.free_port()
    proc = m.start_server(port)
    base = f"http://127.0.0.1:{port}"

    pages: list[dict] = []
    try:
        async with Browser(width=390, height=844) as b:
            await b.send(
                "Emulation.setDeviceMetricsOverride",
                {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True},
            )
            for path, label in PAGES:
                await b.goto(f"{base}{path}", settle=3.0)
                await asyncio.sleep(1.3)
                raw = await b.eval(EXPORT_JS)
                d = json.loads(raw) if raw else {"html": "", "css": ""}
                pages.append(
                    {"label": label, "path": path, "html": d.get("html", ""), "css": d.get("css", "")}
                )
                print(f"  OK   {label:8s} {path:12s} {len(d.get('html', '')):>7} 字符")
            errs = list(b.console_errors) + list(b.page_errors)
    finally:
        proc.terminate()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(make_shell(pages), encoding="utf-8")
    print(f"[preview] 已生成 {OUT}（{OUT.stat().st_size // 1024} KB，{len(pages)} 页）")
    return pages, errs


if __name__ == "__main__":
    t0 = time.time()
    pages, errs = asyncio.run(main())
    if errs:
        print(f"[warn] 控制台错误 {len(errs)} 条: {errs[:3]}")
    print(f"耗时 {time.time() - t0:.1f}s")
