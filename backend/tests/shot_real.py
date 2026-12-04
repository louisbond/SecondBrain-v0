
# 一次性验收脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E401, E701, E702, I001, E402, B007
"""用**真实库**截图审阅区，看那条诊断横幅是否还出现。"""
import asyncio, os, socket, subprocess, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, '.'); sys.path.insert(0, 'tests')
from cdp_client import Browser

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
    async def go():
        async with Browser() as b:
            await b.goto(f"{base}/workbench", settle=6.0)
            await b.wait_for("!!document.querySelector('.gtb')", 40)
            await asyncio.sleep(3)
            diag = str(await b.eval("(document.querySelector('.rv-diag')||{}).textContent||''")).strip()
            cnt = await b.eval("document.querySelectorAll('.rv-name').length")
            bar = await b.eval("""Array.from(document.querySelectorAll('.gtb-pill,.gtb-stat')).map(e=>e.textContent.trim()).filter(t=>/待审阅|采集|加工/.test(t))""")
            print(f"  诊断横幅: {diag[:70]!r}")
            print(f"  文件胶囊数: {cnt}")
            print(f"  任务栏: {bar}")
            await b.screenshot(str(Path("_shot_real.png").resolve()))
    asyncio.run(go())
finally:
    proc.terminate()
    try: proc.wait(timeout=8)
    except Exception: proc.kill()
