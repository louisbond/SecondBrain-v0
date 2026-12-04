"""v70af 隔离库验证：审阅通过后按钮能连续前进。

用隔离库（临时 home + 独立端口）造 8 条 extracted，验证能否连续通过。
修复前：通过第 1 条后按钮永久灰掉，剩下全卡在 extracted。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
OUT = BACKEND_DIR.parent / "docs" / "shots-v70af"
FAILS: list[str] = []
PASSES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    (PASSES if cond else FAILS).append(name)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = int(s.getsockname()[1])
    s.close()
    return p


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="sb-approve-"))
    (home / "config").mkdir(parents=True, exist_ok=True)
    for f in ("config.toml", "secrets.json"):
        src = REAL_HOME / "config" / f
        if src.exists():
            shutil.copy2(src, home / "config" / f)
    for d in ("data", "logs"):
        (home / d).mkdir(parents=True, exist_ok=True)

    # 隔离实例跑的是源码，后端会在 SECOND_BRAIN_HOME 下找 frontend/dist。
    # 不复制的话页面只会显示「前端尚未构建」的 JSON 提示
    # （实测踩过：接口返回 8 条、界面空白，一度以为是渲染 bug）。
    src_front = REAL_HOME / "_internal" / "frontend" / "dist"
    dst_front = home / "frontend" / "dist"
    if src_front.exists():
        shutil.copytree(src_front, dst_front, dirs_exist_ok=True)
        print(f"已复制前端产物到隔离库（{len(list(dst_front.rglob('*')))} 项）")
    else:
        print("警告：找不到前端产物，界面会是空的")

    port = free_port()
    env = {
        **os.environ,
        "SECOND_BRAIN_HOME": str(home),
        "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
        "SECOND_BRAIN_PORT": str(port),
    }
    py = str(BACKEND_DIR.parent / ".venv" / "Scripts" / "python.exe")
    proc = subprocess.Popen(
        [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(180):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):
                    break
            except Exception:
                time.sleep(0.5)
        else:
            print("隔离服务没起来")
            return 1

        db = home / "data" / "secondbrain.db"
        for _ in range(120):
            try:
                c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                c.execute("SELECT 1 FROM items LIMIT 1")
                c.close()
                break
            except Exception:
                time.sleep(0.5)

        N = 8
        c = sqlite3.connect(db)
        for i in range(1, N + 1):
            c.execute(
                "INSERT INTO items (status, title, raw_text, source_name, created_at) "
                "VALUES ('extracted', ?, ?, 'probe', datetime('now'))",
                (f"待审阅素材{i}", f"这是第 {i} 条待审阅素材的正文内容，用于验证连续通过。" * 3),
            )
        c.commit()
        c.close()
        print(f"已造 {N} 条 extracted 假素材（隔离库 {home.name}）")

        def stats() -> dict:
            with urllib.request.urlopen(f"{base}/api/collect/stats", timeout=120) as r:
                return json.loads(r.read()).get("by_status", {})

        before = stats().get("extracted", 0)
        print(f"审阅前 extracted={before}")

        # 先确认接口层能看到这 8 条（否则界面当然没有按钮）
        with urllib.request.urlopen(f"{base}/api/workbench/review-queue", timeout=120) as r:
            q = json.loads(r.read())
        print(f"review-queue 返回 {q.get('total')} 条")
        for it in (q.get("items") or [])[:3]:
            print(f"   id={it.get('id')} status={it.get('status')}")

        async with Browser() as b:
            await b.goto(f"{base}/", settle=10.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 120)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(8.0)
            dd = json.loads(str(await b.eval(
                "JSON.stringify({names: document.querySelectorAll('.rv-name').length,"
                " buttons: Array.from(document.querySelectorAll('button')).map(function(x){return x.textContent.trim().slice(0,14)}).slice(0,20),"
                " hasOps: !!document.querySelector('.rv-ops'),"
                " text: (document.body.innerText||'').slice(0,350),"
                " cards: document.querySelectorAll('.card').length})"
            )))
            print(f"  页面: rv-name={dd['names']} 个, rv-ops={dd['hasOps']}, cards={dd['cards']}")
            print(f"  按钮: {dd['buttons']}")
            print("  文本:", dd["text"][:260].replace(chr(10), " | "))
            await b.eval("(() => {const n=document.querySelector('.rv-name'); if(n) n.click()})()")
            await asyncio.sleep(5.0)

            approved = 0
            streak = 0
            for attempt in range(before + 3):
                r = str(await b.eval(
                    """(() => {
                      const btn = Array.from(document.querySelectorAll('button'))
                        .find(x => x.textContent.includes('审阅通过'));
                      if (!btn) return 'no-button';
                      if (btn.disabled) return 'disabled';
                      btn.click();
                      return 'clicked';
                    })()"""
                ))
                print(f"    第 {attempt + 1} 次: {r}")
                if r != "clicked":
                    streak += 1
                    if streak >= 3:
                        break
                    await asyncio.sleep(3.0)
                    continue
                streak = 0
                s = "unknown"
                for _ in range(30):
                    await asyncio.sleep(1.0)
                    s = str(await b.eval(
                        """(() => {
                          const busy = Array.from(document.querySelectorAll('button'))
                            .some(x => /处理中|排版中|生成中/.test(x.textContent));
                          const btn = Array.from(document.querySelectorAll('button'))
                            .find(x => x.textContent.includes('审阅通过'));
                          if (busy) return 'busy';
                          if (!btn) return 'no-button';
                          return btn.disabled ? 'disabled' : 'ready';
                        })()"""
                    ))
                    if s in ("ready", "no-button", "disabled"):
                        break
                approved += 1
                print(f"      -> 已通过 {approved}，按钮={s}")
                if s == "no-button":
                    break

            after = stats().get("extracted", 0)
            moved = before - after
            print(f"\n通过 {approved} 次，extracted: {before} -> {after}（减少 {moved}）")
            ok("连续通过多次（按钮未卡死）", approved >= 2, f"只通过 {approved} 次")
            ok("extracted 全部减少", moved >= N, f"只减少 {moved}/{N}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
        shutil.rmtree(home, ignore_errors=True)

    print()
    print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
    for f in FAILS:
        print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
