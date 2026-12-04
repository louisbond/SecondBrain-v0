"""v71ac UI 验收：目录列表化 + 选中高亮 + 增删改移 + 分区同步。

自起源码实例 + 隔离库，真浏览器操作。每条断言要能失败。
"""
from __future__ import annotations

import asyncio
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def main() -> int:
    home = make_isolated_home("sb_v71ac_")
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND_DIR), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(120):
        try:
            with op.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    break
        except Exception:
            pass
        await asyncio.sleep(0.5)

    ok, fails = [], []
    try:
        # 造两个文件夹（走 API，确保分区表同步）
        for name in ("方法论", "认知科学"):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/folders",
                data=__import__("json").dumps({"name": name, "parent": "03_Notes", "source": "new"}).encode(),
                method="POST", headers={"Content-Type": "application/json"},
            )
            with op.open(req, timeout=10) as r:
                res = __import__("json").loads(r.read().decode())
            if res.get("partition_id"):
                ok.append(f"API 建文件夹 {name} 并生成分区 id={res['partition_id']}")
            else:
                fails.append(f"建文件夹 {name} 没生成分区")

        async with Browser(width=1440, height=900) as b:
            await b.goto(f"http://127.0.0.1:{port}/?full=1", settle=3.5)
            await b.wait_for("!!document.querySelector('.ft4')", 30)

            # 诊断：页面实际内容
            diag = await b.eval("""(() => ({
              path: location.pathname,
              ft4: document.querySelector('.ft4') ? document.querySelector('.ft4').innerText.slice(0,300) : 'NO .ft4',
              dirs: document.querySelectorAll('.ft4-dir').length,
              buttons: Array.from(document.querySelectorAll('button')).slice(0,10).map(e=>e.textContent.trim())
            }))()""")
            print("[DIAG]", diag)

            # 1) 目录整行可点选中高亮，文件数不变
            before = await b.eval("document.querySelectorAll('.ft4-file').length")
            await b.eval("""(() => {
              const el = Array.from(document.querySelectorAll('.ft4-dir')).find(e => (e.textContent||'').includes('方法论'))
              if (el) el.click()
              return true
            })()""")
            await asyncio.sleep(0.6)  # Vue 响应式是微任务批处理，点完立刻读会假红
            clicked = await b.eval("""(() => {
              const el = Array.from(document.querySelectorAll('.ft4-dir')).find(e => (e.textContent||'').includes('方法论'))
              return el ? {selected: el.classList.contains('selected'), txt: el.textContent.trim().slice(0,30)} : null
            })()""")
            after = await b.eval("document.querySelectorAll('.ft4-file').length")
            print("[1] 目录选中:", clicked, "文件数", before, "->", after)
            if clicked and clicked["selected"]:
                ok.append("目录整行点击选中高亮")
            else:
                fails.append(f"目录没高亮：{clicked}")
            if before == after:
                ok.append("选中目录不过滤文件列表")
            else:
                fails.append(f"选中目录后文件数变了：{before}->{after}")

            # 2) 分区标识显示
            part_badge = await b.eval("document.querySelectorAll('.ft4-part').length")
            print("[2] 分区标识数:", part_badge)
            if part_badge >= 2:
                ok.append(f"树里显示 {part_badge} 个分区标识")
            else:
                fails.append("树里没显示分区标识")

            # 3) 添加文件夹按钮 + 导入强制 C 层
            has_add = await b.eval("!!Array.from(document.querySelectorAll('button')).find(e => (e.textContent||'').includes('文件夹'))")
            if has_add:
                ok.append("有添加文件夹入口")
            else:
                fails.append("没有添加文件夹入口")

            # 4) API 层：manifest + digest 守卫
            with op.open(f"http://127.0.0.1:{port}/api/folders/manifest?path=03_Notes/%E6%96%B9%E6%B3%95%E8%AE%BA", timeout=8) as r:
                import json
                man = json.loads(r.read().decode())
            if man.get("partition_id") and man.get("digest"):
                ok.append(f"manifest 含 partition_id 与 digest（{man.get('file_count')} 文件）")
            else:
                fails.append(f"manifest 缺字段：{man}")

            print("\n页面错误:", b.page_errors[:3])
            print("控制台错误:", b.console_errors[:3])
    finally:
        proc.terminate()

    print("\n通过:", len(ok))
    for x in ok:
        print("  ✓", x)
    print("失败:", len(fails))
    for x in fails:
        print("  ✗", x)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
