"""批次 4 界面截图：任务栏浮层里的排队位置 + 队列页徽标（v70aj）。

造 3 个真实排队素材（上限 3），然后 hover 任务栏「等待」那一组，
把「#2 · 约 3 分钟」这一行截下来 —— 这是本批次唯一肉眼可见的改动。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v70aj_queue import (  # noqa: E402
    DESKTOP,
    VIDEOS,
    point_models_to_real,
    set_queue_limit,
    upload,
)
from cdp_client import Browser  # noqa: E402

OUT = BACKEND_DIR.parent / "docs" / "shots-v70aj"
#: 部署目录（`SB_USE_EXE=1` 时用它验**打包产物**：exe 里的前端才是用户看到的）
DEPLOY = Path("D:/AllDocument666/Systems666/SecondBrain")


async def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    OUT.mkdir(parents=True, exist_ok=True)
    home = make_isolated_home("sb_q4ui_")
    point_models_to_real(home / "config.toml")
    set_queue_limit(home / "config.toml", 3)
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    if os.environ.get("SB_USE_EXE") == "1":
        # 用部署目录的 exe，但 HOME 指隔离目录 —— 既验打包产物，又不碰用户库
        env = {
            **os.environ,
            "SECOND_BRAIN_HOME": str(home),
            "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
        }
        proc = subprocess.Popen(
            [str(DEPLOY / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
            cwd=str(DEPLOY),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print("模式：打包产物 exe")
    else:
        proc = ui.start_server(port)
        print("模式：源码 uvicorn")
    base = f"http://127.0.0.1:{port}"
    print(f"隔离库：{home}")

    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(150):
            try:
                with op.open(f"{base}/api/health", timeout=3):
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.4)

        for name in VIDEOS[:3]:
            st, d = upload(base, DESKTOP / name)
            print(f"  上传 {name[:8]}… HTTP {st} id={(d or {}).get('item_id')}")

        async with Browser() as b:
            await b.goto(f"{base}/", settle=4.0)
            # hover「等待」那一组 → 浮层展开（Vue 监听原生 mouseenter）
            await b.eval(
                """(() => {
                  const chip = Array.from(document.querySelectorAll('.gtb-chip'))
                    .find(e => e.textContent.includes('等待'));
                  if (chip && chip.parentElement) {
                    chip.parentElement.dispatchEvent(new MouseEvent('mouseenter'));
                  }
                  return !!chip;
                })()"""
            )
            await asyncio.sleep(1.5)
            rows = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.pop-row'))
                   .map(r => r.innerText.replace(/\\n/g, ' ')))"""
            )
            print("浮层内容：", rows)
            await b.screenshot(str(OUT / "01-任务栏排队.png"))

            await b.goto(f"{base}/queue?stage=idle", settle=3.0)
            await b.screenshot(str(OUT / "02-队列页.png"))
    finally:
        proc.terminate()

    print(f"截图目录：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
