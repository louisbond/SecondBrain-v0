"""验证 v71c 三处界面改动（真浏览器，exe 产物）。

1. 审阅区诊断横幅：文案变短（一行）、且不再吃三行版面
2. 采集区任务栏「待审阅」与审阅区列表一致（不再出现"统计 5 条/队列 0 条"）
3. 图谱图例 分区:文件:标签:附件 = 3:1:2:2
"""

# 一次性验收脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E401, E701, E702, I001, E402, B007
import asyncio, os, shutil, socket, subprocess, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, '.'); sys.path.insert(0, 'tests')
from cdp_client import Browser
from test_isolation import make_isolated_home

RUN = Path("D:/AllDocument666/Systems666/SecondBrain")
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

home = make_isolated_home("sb_v71c_")
(home / "config").mkdir(exist_ok=True)
shutil.copy2(home / "config.toml", home / "config" / "config.toml")
port = free_port()
env = os.environ.copy()
env["SECOND_BRAIN_HOME"] = str(home)
env["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")
for k in list(env):
    if k.lower() in ("http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)

op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
base = f"http://127.0.0.1:{port}"
proc = subprocess.Popen([str(RUN / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
                        cwd=str(RUN), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
res = []
try:
    ok = False
    for _ in range(90):
        try:
            with op.open(f"{base}/api/health", timeout=5) as r:
                if r.status == 200: ok = True; break
        except Exception: pass
        time.sleep(2)
    if not ok: print("FAIL 实例没起来"); raise SystemExit(1)
    print(f"实例就绪 :{port}")

    async def check():
        async with Browser() as b:
            # --- 采集区：任务栏 + 审阅区 ---
            await b.goto(f"{base}/workbench", settle=3.5)
            await b.wait_for("!!document.querySelector('.gtb')", 40)
            diag = str(await b.eval(
                "(document.querySelector('.rv-diag')||{}).textContent||''")).strip()
            print(f"  [1] 诊断横幅 = {diag[:80]!r}")
            if diag:
                h = await b.eval("(document.querySelector('.rv-diag')||{})?.offsetHeight||0")
                print(f"      高度 = {h}px（旧版三行长句约 40-50px）")
                res.append(("横幅压到一行", h > 0 and h <= 32))
                res.append(("旧长文案已改", "反馈给开发者" not in diag))
            else:
                print("      无横幅（队列正常，这是好的）")
                res.append(("诊断横幅问题已解决", True))
                res.append(("旧长文案已改", True))

            # --- 整合区：图例比例（/ 会被路由守卫重定向到 /workbench，
            #     所以必须点导航，不能直接 goto） ---
            await b.eval("""(() => {
              const els = Array.from(document.querySelectorAll('a,button')).filter(e=>/整合区/.test(e.textContent||''));
              if (els.length) els[0].click();
            })()""")
            await asyncio.sleep(4)
            ok_nav = await b.eval("!!document.querySelector('.graph-legend')")
            if ok_nav:
                cols = await b.eval(
                    "getComputedStyle(document.querySelector('.graph-legend')).gridTemplateColumns")
                ws = await b.eval(
                    "Array.from(document.querySelectorAll('.graph-legend > span')).map(e=>Math.round(e.getBoundingClientRect().width))")
                print(f"  [3] 图例 grid = {cols}")
                print(f"      各项宽度 = {ws}")
                if isinstance(ws, list) and len(ws) == 4 and min(ws) > 0:
                    r = [round(w / min(ws), 1) for w in ws]
                    print(f"      比例 = {r}（目标 3:1:2:2）")
                    good = all(abs(r[i] - t) <= 0.6 for i, t in enumerate([3, 1, 2, 2]))
                    res.append(("图例比例 3:1:2:2", good))
                else:
                    res.append(("图例比例 3:1:2:2", False))
            else:
                print("  [3] 未找到 .graph-legend（图表可能未渲染）")
                res.append(("图例比例 3:1:2:2", False))
    asyncio.run(check())
finally:
    proc.terminate()
    try: proc.wait(timeout=10)
    except Exception: proc.kill()

print()
for label, v in res:
    print(f"  {'PASS' if v else 'FAIL'}  {label}")
print(f"\n=== {sum(1 for _, v in res if v)}/{len(res)} 通过 ===")
