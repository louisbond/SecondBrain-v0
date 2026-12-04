"""探测首页搜索区的真实 DOM（批次 2 界面验证辅助）。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

import _check_v67_ui as U  # noqa: E402
from _check_v67_ui import start_server  # noqa: E402
from _check_v70_flow_ui import free_port  # noqa: E402
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402


async def main() -> int:
    home = make_isolated_home("sb_probe_")
    U.REAL_HOME = home
    port = free_port()
    proc = start_server(port)
    base = f"http://127.0.0.1:{port}"
    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            raw = await b.eval(
                """JSON.stringify({
                  url: location.href,
                  inputs: Array.from(document.querySelectorAll('input')).map(i => ({
                    type: i.type, ph: i.placeholder, cls: i.className
                  })),
                  buttons: Array.from(document.querySelectorAll('button'))
                    .map(x => x.textContent.trim()).filter(Boolean).slice(0, 25),
                  cards: Array.from(document.querySelectorAll('.card'))
                    .map(c => c.className).slice(0, 10),
                  text: (document.body.innerText || '').slice(0, 600)
                })"""
            )
            print(json.dumps(json.loads(str(raw)), ensure_ascii=False, indent=2))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
