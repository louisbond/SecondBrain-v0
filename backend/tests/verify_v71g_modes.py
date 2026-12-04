
# 一次性验收脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E401, E701, E702, I001, E402, B007, F841
"""验证编辑器三模式真的切换（v71g，用户报「源码/阅读没起作用」）。"""
import asyncio, os, shutil, socket, subprocess, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, '.'); sys.path.insert(0, 'tests')
from cdp_client import Browser
from test_isolation import make_isolated_home

RUN = Path("D:/AllDocument666/Systems666/SecondBrain")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
home = make_isolated_home("sb_modes_")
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
            await b.goto(f"{base}/original", settle=5.0)
            await asyncio.sleep(2)
            # 点「编辑」进编辑态
            ok = await b.eval("""(() => {
              const btn = Array.from(document.querySelectorAll('button')).find(e=>/编辑/.test(e.textContent||''));
              if (btn) { btn.click(); return true } return false
            })()""")
            print("进入编辑态:", ok)
            await asyncio.sleep(3)

            # 找模式按钮
            modes = await b.eval("""(() => {
              const els = Array.from(document.querySelectorAll('button, span, div'))
                .filter(e => ['实时','源码','阅读'].includes((e.textContent||'').trim()));
              return els.map(e => ({t: e.textContent.trim(), cls: e.className}));
            })()""")
            print("模式按钮:", modes)

            # Vditor 是否初始化
            vd = await b.eval("!!document.querySelector('.vditor')")
            print("Vditor 已挂载:", vd)
            async def snap(label):
                info = await b.eval("""(() => {
                  const c = document.querySelector('.vditor-content');
                  if (!c) return null;
                  const kids = {};
                  Array.from(c.children).forEach(e => {
                    const k = e.className.split(' ')[0].replace('vditor-','');
                    if (['sv','ir','wysiwyg','preview'].includes(k)) kids[k] = getComputedStyle(e).display;
                  });
                  return kids;
                })()""")
                print(f"  [{label}] {info}")
                return info

            r0 = await snap('初始=实时')
            # 点源码
            await b.eval("Array.from(document.querySelectorAll('.sb-mode')).find(e=>e.textContent.trim()==='源码').click()")
            await asyncio.sleep(3)
            r1 = await snap('点源码后')
            # 点阅读
            await b.eval("Array.from(document.querySelectorAll('.sb-mode')).find(e=>e.textContent.trim()==='阅读').click()")
            await asyncio.sleep(3)
            r2 = await snap('点阅读后')
            print()
            ok1 = r1 and r1.get('sv') == 'block' and r1.get('ir') == 'none'
            ok2 = r2 and r2.get('preview') == 'block' and r2.get('ir') == 'none' and r2.get('sv') == 'none'
            print(f"  {'PASS' if ok1 else 'FAIL'}  源码模式：sv 显示、ir 隐藏")
            print(f"  {'PASS' if ok2 else 'FAIL'}  阅读模式：preview 显示、编辑区全隐藏")
    asyncio.run(go())
finally:
    proc.terminate()
    try: proc.wait(timeout=10)
    except Exception: proc.kill()
