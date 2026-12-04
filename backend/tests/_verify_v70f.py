"""验证 v70f 三条：①强制转写不自动勾保留音频 ②状态口径对齐 ③审阅区显示所有未入库条目。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v70_flow_ui import free_port, link_models, make_isolated_home, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402

OUT = BACKEND_DIR.parent / "docs" / "shots-v70f"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    home = make_isolated_home("sb_v70f_")
    link_models(home)
    port = free_port()
    proc = start_server(home, port)
    base = f"http://127.0.0.1:{port}"
    try:
        async with Browser() as b:
            await b.goto(f"{base}/", settle=5.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 40)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(4.0)

            # ①「保留音频」不再被「强制转写」自动勾上
            print("\n【1】强制转写与保留音频解耦")
            for tab in ("强制转写", "优先读字幕"):
                await b.eval(
                    f"""(() => {{
                      const els=Array.from(document.querySelectorAll('button,.seg-item,.chip'));
                      const t=els.find(e=>e.textContent.trim()==='{tab}');
                      if(t) t.click();
                    }})()"""
                )
                await asyncio.sleep(0.8)
                st = await b.eval(
                    """JSON.stringify({
                      audio: (() => {
                        const lbl = Array.from(document.querySelectorAll('label'))
                          .find(l => l.textContent.includes('保留音频'));
                        const cb = lbl ? lbl.querySelector('input[type=checkbox]') : null;
                        return cb ? cb.checked : null;
                      })()
                    })"""
                )
                d = json.loads(str(st))
                ok(f"选「{tab}」后保留音频={d['audio']}", d["audio"] is False, str(d))

            # ② 任务栏分组名：等待（不再是空闲）
            print("\n【2】任务栏分组名")
            chips = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.gtb-cell'))
                   .map(c=>c.textContent.replace(/\\s+/g,' ').trim()).slice(0,3))"""
            )
            chips_l = json.loads(str(chips))
            ok("第一组叫「等待」", any("等待" in c for c in chips_l), str(chips_l))
            ok("不再出现「空闲」", not any("空闲" in c for c in chips_l), str(chips_l))

            # ③ 审阅区显示所有未入库条目
            print("\n【3】审阅区收录 queued/extracting/extracted")
            import sqlite3
            import time as _t

            db = home / "data" / "secondbrain.db"
            for _ in range(50):
                try:
                    _c = sqlite3.connect(str(db))
                    _c.execute("SELECT 1 FROM items LIMIT 1")
                    _c.close()
                    break
                except sqlite3.Error:
                    _t.sleep(0.3)
            conn = sqlite3.connect(str(db))
            for n, st in enumerate(("queued", "extracting", "extracted")):
                conn.execute(
                    "INSERT INTO items(source_url, platform, title, status, extractor, raw_text) "
                    "VALUES(?,?,?,?,?,?)",
                    (f"file://f{n}", "local", f"验证素材-{st}", st, "file_upload",
                     "真正文" if st == "extracted" else ""),
                )
            conn.commit()
            conn.close()
            await asyncio.sleep(4.0)  # 等轮询（3 秒一次）
            probe = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                   .map(x=>x.textContent.trim()))"""
            )
            names = json.loads(str(probe))
            ok("queued 出现在审阅区", any("queued" in n for n in names), str(names))
            ok("extracting 出现在审阅区", any("extracting" in n for n in names), str(names))
            ok("extracted 出现在审阅区", any("extracted" in n for n in names), str(names))
            await b.screenshot(str(OUT / "01-审阅区-三种状态都在.png"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    if FAILS:
        print(f"✗ {len(FAILS)} 项失败：{FAILS}")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
