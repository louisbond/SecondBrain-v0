
# 一次性诊断脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E401, E701, E702, I001, E402, B007, F841
"""真浏览器验证 v71d/v71e 三处界面改动（exe 产物 + 真实库）。"""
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
res = []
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
            await b.wait_for("!!document.querySelector('.rv-name')", 40)
            await asyncio.sleep(2)
            names = await b.eval("document.querySelectorAll('.rv-name').length")
            empty = await b.eval("!!document.querySelector('.rv-empty')")
            diag = str(await b.eval("(document.querySelector('.rv-diag')||{}).textContent||''")).strip()
            warn = str(await b.eval("(document.querySelector('.rv-warn')||{}).textContent||''")).strip()
            print(f"[1] 审阅区文件名: {names} 个")
            print(f"    空态显示: {empty}   诊断横幅: {diag[:50]!r}")
            print(f"    内容不完整提示条: {warn[:50]!r}")
            res.append(("文件名正常显示", names > 0))
            res.append(("无空态/无诊断横幅", not empty and not diag))

            # 图例
            await b.eval("""(() => {
              const els = Array.from(document.querySelectorAll('a')).filter(e=>/整合区/.test(e.textContent||''));
              els.forEach(e=>e.click());
            })()""")
            await asyncio.sleep(4)
            ws = await b.eval("""(() => {
              const g = document.querySelector('.graph-legend');
              if (!g) return null;
              return Array.from(g.querySelectorAll('i')).map(e=>Math.round(e.getBoundingClientRect().width));
            })()""")
            print(f"[2] 图例圆点宽度: {ws}")
            if ws and len(ws) == 4 and min(ws) > 0:
                r = [round(w/min(ws), 1) for w in ws]
                print(f"    比例: {r}  (目标 3:1:2:2)")
                res.append(("图例圆点 3:1:2:2", all(abs(r[i]-t) <= 0.5 for i, t in enumerate([3,1,2,2]))))
            else:
                res.append(("图例圆点 3:1:2:2", False))
            await b.screenshot(str(Path("_final_ui.png").resolve()))
    asyncio.run(go())
finally:
    proc.terminate()
    try: proc.wait(timeout=10)
    except Exception: proc.kill()

print()
for label, v in res:
    print(f"  {'PASS' if v else 'FAIL'}  {label}")
print(f"\n=== {sum(1 for _,v in res if v)}/{len(res)} ===")
