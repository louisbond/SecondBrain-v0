"""exe 产物验证 v71d：审阅区只放采集完成的素材。

用**真实库**（只读）验证 —— 这是用户最关心的场景。
"""

# 一次性验收脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E401, E701, E702, I001, E402
import asyncio, os, socket, subprocess, sys, time, urllib.request, json
from pathlib import Path
sys.path.insert(0, '.'); sys.path.insert(0, 'tests')

RUN = Path("D:/AllDocument666/Systems666/SecondBrain")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
env = os.environ.copy()
env["SECOND_BRAIN_HOME"] = str(RUN)
env["SECOND_BRAIN_CONFIG"] = str(RUN / "config" / "config.toml")
for k in list(env):
    if k.lower() in ("http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
base = f"http://127.0.0.1:{port}"
proc = subprocess.Popen([str(RUN / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
                        cwd=str(RUN), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(90):
        try:
            with op.open(f"{base}/api/health", timeout=5) as r:
                if r.status == 200: break
        except Exception: pass
        time.sleep(2)

    with op.open(f"{base}/api/workbench/review-queue?limit=100", timeout=30) as r:
        q = json.loads(r.read().decode())
    items = q.get("items") or []
    print(f"审阅队列: {len(items)} 条")
    for it in items:
        print(f"  id={it['id']} {it['status']:14s} {str(it.get('title'))[:26]}")

    with op.open(f"{base}/api/workbench/status?limit=100", timeout=30) as r:
        st = json.loads(r.read().decode())
    stats = st.get("stats") or {}
    by = stats.get("by_status") or {}
    print(f"\n任务栏 stats.review = {stats.get('review')}")
    print(f"by_status = {dict(sorted(by.items()))}")

    bad = [i for i in items if i["status"] in ("queued", "extracting")]
    r1 = ("审阅区无采集中/排队中", len(bad) == 0)
    r2 = ("任务栏与队列同数", stats.get("review") == len(items))
    r3 = ("无空正文", all((it.get("raw_text") or "").strip() or it["status"] != "extracted" for it in items))
    print()
    for label, v in (r1, r2, r3):
        print(f"  {'PASS' if v else 'FAIL'}  {label}")
finally:
    proc.terminate()
    try: proc.wait(timeout=10)
    except Exception: proc.kill()
