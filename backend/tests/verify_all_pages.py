"""逐页验证所有路由都能加载（真浏览器 + exe 产物）。

用户反复报「有几个页面都加载不出来」—— 每次根因都是同一个：
**运行目录里有 0 字节或缺失的 chunk**。静态检查（数文件）查不出来，
必须真打开每一页看有没有报错。

## 判据（这是踩过坑的地方）

第一版只看 `document.body.innerText.length`，结果每页都"通过"——
因为侧边栏和顶栏就有一两百字，**正文区全白也照样有文字**。
现在改成量**主体区域**（main/.content）的长度 + 检查元素数。
"""

# 一次性验收脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E401, E701, E702, I001, E402, B007
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, '.')
sys.path.insert(0, 'tests')
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402

RUN = Path("D:/AllDocument666/Systems666/SecondBrain")

with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    port = _s.getsockname()[1]

home = make_isolated_home("sb_pages_")
(home / "config").mkdir(exist_ok=True)
shutil.copy2(home / "config.toml", home / "config" / "config.toml")

env = os.environ.copy()
env["SECOND_BRAIN_HOME"] = str(home)
env["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")
for k in list(env):
    if k.lower() in ("http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)

op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
base = f"http://127.0.0.1:{port}"
proc = subprocess.Popen(
    [str(RUN / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
    cwd=str(RUN), env=env,
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)

# 路由表来自 `frontend/src/router/index.js`（**不要凭记忆写**：
# 我一开始写了 `/board`，而看板实际是 `/stats` —— 于是报了一个假故障）。
PAGES = [
    ("采集区", "/workbench"),
    ("加工区", "/process"),
    ("原创区", "/original"),
    ("整合区", "/"),
    ("看板", "/stats"),
    ("文件", "/files"),
    ("管理", "/manage"),
    ("设置", "/settings"),
    ("状态", "/status"),
    ("队列", "/queue"),
]

# 量主体区域：不用正则字面量（CDP eval 里转义容易踩坑），全用 split/indexOf
PROBE = """(function () {
  var nodes = document.querySelectorAll('main, .main, .content, .page');
  var main = nodes.length ? nodes[nodes.length - 1] : document.body;
  var mt = (main && main.innerText) ? main.innerText : '';
  var lines = mt.split(String.fromCharCode(10));
  var head = '';
  for (var i = 0; i < lines.length; i++) {
    var t = lines[i].trim();
    if (t) { head = t.substring(0, 50); break; }
  }
  var titleEl = document.querySelector('.card-title, h1, h2');
  return {
    mainLen: mt.length,
    title: titleEl ? titleEl.textContent.trim().substring(0, 30) : '',
    head: head,
    navs: document.querySelectorAll('a, button').length,
    bodyLen: (document.body.innerText || '').length
  };
})()"""

try:
    ok_up = False
    for _ in range(90):
        try:
            with op.open(f"{base}/api/health", timeout=5) as r:
                if r.status == 200:
                    ok_up = True
                    break
        except Exception:
            pass
        time.sleep(2)
    if not ok_up:
        print("FAIL 实例没起来")
        raise SystemExit(1)

    async def go():
        out = []
        async with Browser() as b:
            for name, path in PAGES:
                try:
                    await b.goto(f"{base}{path}", settle=3.5)
                    await asyncio.sleep(1.5)
                    info = await b.eval(PROBE) or {}
                    out.append(
                        (
                            name,
                            path,
                            int(info.get("mainLen") or 0),
                            int(info.get("navs") or 0),
                            str(info.get("title") or ""),
                            str(info.get("head") or ""),
                        )
                    )
                except Exception as e:  # noqa: BLE001
                    out.append((name, path, -1, 0, "", f"异常: {str(e)[:40]}"))
        return out

    rows = asyncio.run(go())

    print(f"{'页面':9s} {'路径':12s} {'主体字':6s} {'元素':5s} {'结果':5s} 标题/首行")
    print("-" * 78)
    passed = 0
    for name, path, mlen, navs, title, head in rows:
        good = mlen >= 40 and navs > 3
        if good:
            passed += 1
        label = title or head
        print(
            f"{name:9s} {path:12s} {mlen:6d} {navs:5d} "
            f"{'PASS' if good else 'FAIL':5s} {label[:36]}"
        )
    print()
    print(f"=== {passed}/{len(rows)} 页面主体有内容 ===")
    if passed < len(rows):
        bad = [f"{r[0]}({r[1]}) 主体{r[2]}字/元素{r[3]}" for r in rows if r[2] < 40 or r[3] <= 3]
        print("失败:", bad)
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()
