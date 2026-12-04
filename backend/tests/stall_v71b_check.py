"""在 exe 产物上验证「卡住出口」：造 12 分钟无进展的任务，看界面给不给出口。

注意时序：**服务起来之后再种数据**。启动时 `_recover_stale()` 会把停滞
job 判死（这是正确行为），所以先种就永远看不到"卡住"这个中间态。
"""

# 一次性验收脚本：紧凑写法优先于风格一致性，不参与产品 lint。
# ruff: noqa: E701, E702, E401, I001
import asyncio
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, '.'); sys.path.insert(0, 'tests')
from cdp_client import Browser
from test_isolation import make_isolated_home

RUN = Path("D:/AllDocument666/Systems666/SecondBrain")

home = make_isolated_home("sb_stallchk_")
(home / "config").mkdir(exist_ok=True)
shutil.copy2(home / "config.toml", home / "config" / "config.toml")

with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]

env = os.environ.copy()
env["SECOND_BRAIN_HOME"] = str(home)
env["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
base = f"http://127.0.0.1:{port}"

proc = subprocess.Popen([str(RUN / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
                        cwd=str(RUN), env=env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
r = []
try:
    ok = False
    for _ in range(60):
        try:
            with op.open(f"{base}/api/health", timeout=5) as resp:
                if resp.status == 200:
                    ok = True
                    break
        except Exception:
            pass
        time.sleep(2)
    if not ok:
        print("FAIL 实例没起来")
        raise SystemExit(1)
    print(f"实例就绪 :{port}  隔离库 {home.name}")

    db = home / "data" / "secondbrain.db"
    for _ in range(60):
        try:
            with sqlite3.connect(db) as c:
                c.execute("SELECT 1 FROM items LIMIT 1")
            break
        except sqlite3.Error:
            time.sleep(0.5)

    old = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 12 * 60))
    with sqlite3.connect(db) as c:
        cur = c.execute(
            "INSERT INTO items(source_url,platform,title,status,raw_text,extractor,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            ("https://www.bilibili.com/video/BV1stallchk", "bilibili",
             "卡住出口验证-12分钟", "extracting", "简介", "bilibili", old))
        iid = int(cur.lastrowid)
        c.execute(
            "INSERT INTO jobs(item_id,kind,state,progress,priority,attempts,"
            "created_at,updated_at,message) VALUES(?,?,?,?,?,?,?,?,?)",
            (iid, "asr", "running", 0.45, 5, 1, old, old, "下载中…"))
        c.commit()
    print(f"已种 item={iid}（12 分钟无进展，服务已起来之后种的）")
    time.sleep(2)

    async def check():
        async with Browser() as b:
            await b.goto(f"{base}/workbench", settle=3.0)
            await b.wait_for("!!document.querySelector('.gtb')", 30)
            await b.wait_for("!!document.querySelector('.gtb-stallbox')", 25)
            stall = str(await b.eval("(document.querySelector('.gtb-stall')||{}).textContent||''")).strip()
            fixes = await b.eval("Array.from(document.querySelectorAll('.gtb-fix')).map(e=>e.textContent.trim())")
            timer = str(await b.eval("(document.querySelector('.gtb-timer')||{}).textContent||''")).strip()
            print(f"  卡住块 = {stall!r}")
            print(f"  出口   = {fixes}")
            print(f"  计时   = {timer!r}")
            r.append(("卡住提示", "没有进展" in stall))
            r.append(("重试出口", any("重试" in str(x) for x in (fixes or []))))
            r.append(("清除出口", any("清除" in str(x) for x in (fixes or []))))
            await b.screenshot(str(Path("_shot_stall_final.png").resolve()))
    asyncio.run(check())
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()

for label, okv in r:
    print(f"  {'PASS' if okv else 'FAIL'}  {label}")
print(f"\n=== {sum(1 for _, x in r if x)}/{len(r)} 通过 ===")
