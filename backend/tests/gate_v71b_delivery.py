"""交付前闸门：exe 能启动、界面能打开、关键接口能用。

不依赖 90 秒短超时（沙箱加载慢），用 180 秒。
"""
# 一次性验收脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E401, E701, E702, I001

import json, os, socket, subprocess, sys, time, urllib.request
from pathlib import Path

RUN = Path("D:/AllDocument666/Systems666/SecondBrain")
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

port = free_port()
env = os.environ.copy()
env["SECOND_BRAIN_HOME"] = str(RUN)
env["SECOND_BRAIN_CONFIG"] = str(RUN / "config" / "config.toml")
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))

print(f"exe → :{port}")
t0 = time.time()
proc = subprocess.Popen([str(RUN/"SecondBrain.exe"), "--no-browser", "--port", str(port)],
                        cwd=str(RUN), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
base = f"http://127.0.0.1:{port}"
fail = []
try:
    ok = False
    for _ in range(90):
        try:
            with op.open(f"{base}/api/health", timeout=5) as r:
                if r.status == 200: ok = True; break
        except Exception: pass
        time.sleep(2)
    print(f"  {'PASS' if ok else 'FAIL'}  health 响应  ({time.time()-t0:.0f}s)")
    if not ok: fail.append("health"); raise SystemExit(1)

    with op.open(f"{base}/api/health", timeout=10) as r:
        h = json.loads(r.read().decode())
    for c in (h.get("checks") or []):
        if not c.get("ok"):
            print(f"  FAIL  自检项 {c.get('name')}: {c.get('detail')}"); fail.append(c.get("name"))

    # v71d：**入口文件名必须从 index.html 读**，不能硬编码。
    #
    # 原来写死 `index-C4oErg7H.js` —— 每次前端重新构建都会改名，
    # 于是这个闸门对着一份完好的产物报"入口 js 404"。
    # 我自己就被它误导过两次（以为部署坏了，其实是脚本过期）。
    import re as _re
    from pathlib import Path as _P

    _html = (_P(RUN) / "_internal" / "frontend" / "dist" / "index.html").read_text(
        encoding="utf-8"
    )
    _assets = [
        m.group(1) for m in _re.finditer(r'(?:src|href)="/([^"]+)"', _html)
    ]
    _targets = [("/", "首页")]
    for _a in _assets:
        _label = "入口js" if _a.endswith(".js") else ("样式" if _a.endswith(".css") else _a)
        _targets.append(("/" + _a, _label))

    for f, label in _targets:
        try:
            with op.open(base+f, timeout=20) as r:
                n = len(r.read())
                if r.status == 200 and n > 0: print(f"  PASS  {label}  {n:,}B")
                else: print(f"  FAIL  {label}  {r.status} {n}B"); fail.append(label)
        except Exception as e:
            print(f"  FAIL  {label}  {e}"); fail.append(label)

    for path, label in (("/api/workbench/status?limit=5", "任务列表"),
                        ("/api/workbench/progress", "进度"),
                        ("/api/partitions", "分区")):
        try:
            with op.open(base+path, timeout=30) as r:
                json.loads(r.read().decode())
                print(f"  PASS  接口 {label}")
        except Exception as e:
            print(f"  FAIL  接口 {label}: {e}"); fail.append(label)
finally:
    proc.terminate()
    try: proc.wait(timeout=10)
    except Exception: proc.kill()

print()
print(f"结论：{'全部通过' if not fail else '有失败项: ' + ', '.join(fail)}")
sys.exit(0 if not fail else 1)
