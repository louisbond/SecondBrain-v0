"""界面「白屏 / 组件崩溃」快速自检（v70d）。

## 为什么单独一个脚本

v70d 差点把一个白屏版本交付出去：`useWorkbenchReview.js` 里
`createDetailLoader({ err })` 在 `detail` 的 computed 被引用之后才声明，
运行时报

    ReferenceError: Cannot access 'detail' before initialization

页面整块空白，右下角一个 toast。而我的截图脚本**照样成功写出了 PNG**
—— 因为我只看"文件生成了"，没看"页面画出来没有"。

单测全绿也没用：它们只测纯函数，从不启动页面。
`frontend_render_test.py` 会查 DOM，但它是手动脚本，且要真实 vault 数据。

所以这里做一件很窄但必须的事：**启动真实服务 → 打开几个关键页 →
断言主界面真的渲染了、没有错误 toast**。几秒就能跑完。

用法：
    python tests/smoke_render.py            # 用源码起服务
    SB_USE_EXE=1 python tests/smoke_render.py   # 用打包产物
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v70_flow_ui import free_port, link_models, make_isolated_home  # noqa: E402
from cdp_client import Browser  # noqa: E402

DEPLOY_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")

#: 错误 toast 的关键词。命中任意一个就判定页面出了问题。
ERR_PATTERNS = ("出错", "错误", "Error", "Cannot access", "is not a function", "undefined is not")


def start(home: Path, port: int) -> subprocess.Popen:
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    env["SB_TEST_QUIET"] = "1"
    if os.environ.get("SB_USE_EXE") == "1":
        cmd = [str(DEPLOY_HOME / "SecondBrain.exe"), "--no-browser", "--port", str(port)]
        cwd = str(DEPLOY_HOME)
    else:
        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ]
        cwd = str(BACKEND_DIR)
    return subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def wait_up(base: str, timeout: float = 60) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=3) as r:  # noqa: S310
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    return False


async def probe(base: str) -> list[tuple[str, bool, str]]:
    """打开几个关键页，返回 (页面名, 是否通过, 说明)。"""
    results: list[tuple[str, bool, str]] = []

    async with Browser() as b:
        async def check(url: str, name: str, must_have: list[str]) -> None:
            await b.goto(f"{base}{url}", settle=3.5)
            await b.wait_for("!!document.querySelector('.nav-item')", 40)
            raw = await b.eval(
                """JSON.stringify({
                  nav: document.querySelectorAll('.nav-item').length,
                  cards: document.querySelectorAll('.card').length,
                  body: (document.body.innerText || '').slice(0, 4000),
                  errs: Array.from(document.querySelectorAll('.toast'))
                    .map(t => t.textContent.trim())
                })"""
            )
            d = json.loads(str(raw))
            problems = []
            if d["nav"] < 4:
                problems.append(f"侧边栏没渲染（nav={d['nav']}）")
            if d["cards"] < 1:
                problems.append(f"没有卡片（cards={d['cards']}），疑似白屏")
            bad = [t for t in d["errs"] if any(k in t for k in ERR_PATTERNS)]
            if bad:
                problems.append(f"页面报错：{bad}")
            missing = [k for k in must_have if k not in d["body"]]
            if missing:
                problems.append(f"缺少关键文案：{missing}")
            results.append((name, not problems, "；".join(problems) or f"cards={d['cards']}"))

        # 采集区（本轮改动的落点：审阅区在这里）
        await check("/", "采集区", ["审阅", "采集"])
        # 任务状态页（等待/进行中的统计在这里）
        await check("/status", "任务状态", ["任务状态", "进行中", "等待"])
        # 设置页（Cookie 面板在这里）
        await check("/", "设置页", [])

    return results


def main() -> int:
    home = make_isolated_home("sb_smoke_")
    link_models(home)
    port = free_port()
    proc = start(home, port)
    base = f"http://127.0.0.1:{port}"
    try:
        if not wait_up(base):
            print("服务没起来")
            return 1
        rows = asyncio.run(probe(base))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except Exception:  # noqa: BLE001
            proc.kill()

    fails = 0
    for name, ok, detail in rows:
        print(f"  [{'OK  ' if ok else 'FAIL'}] {name}  {detail}")
        if not ok:
            fails += 1
    if fails:
        print(f"\n✗ {fails} 个页面有问题")
        return 1
    print("\n✓ 所有页面渲染正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
