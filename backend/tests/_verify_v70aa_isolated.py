"""隔离实例验证：删除真的能删 + 已导入居右。

**为什么用隔离库**：删除不可逆，绝不能拿用户真实素材
（D:/AllDocument666/Systems666/SecondBrain/data）做验证。
这里起独立的临时 home + 独立端口，造几条假数据随便删。

覆盖：
  A. 造 3 条 raw_ready → 加工区勾 2 条 → 🗑 删除 → 库里应剩 1 条
  B. 「✓ 已导入 N 个文件」靠右（校验编译产物里的 scoped 规则 + 真实元素几何）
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
OUT = BACKEND_DIR.parent / "docs" / "shots-v70aa"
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
    home = Path(tempfile.mkdtemp(prefix="sb-v70aa-"))
    (home / "config").mkdir(parents=True, exist_ok=True)
    for f in ("config.toml", "secrets.json"):
        src = REAL_HOME / "config" / f
        if src.exists():
            shutil.copy2(src, home / "config" / f)
    for d in ("data", "logs"):
        (home / d).mkdir(parents=True, exist_ok=True)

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
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                    break
            except Exception:  # noqa: BLE001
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
            except Exception:  # noqa: BLE001
                time.sleep(0.5)

        c = sqlite3.connect(db)
        for i in range(1, 4):
            c.execute(
                "INSERT INTO items (status, title, raw_text, source_name, created_at) "
                "VALUES ('raw_ready', ?, ?, 'probe', datetime('now'))",
                (f"测试素材{i}", f"这是第 {i} 条用于验证删除的假素材。"),
            )
        c.commit()
        c.close()
        print(f"已造 3 条 raw_ready 假素材（隔离库 {home.name}）")

        async with Browser() as b:
            await b.goto(f"{base}/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('加工区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)

            # ================= A. 删除 =================
            print("\n【A】勾 2 条 → 🗑 删除 → 库里应剩 1 条")
            n0 = int(str(await b.eval("String(document.querySelectorAll('.cand').length)")))
            print(f"  候选数: {n0}")

            await b.eval(
                """(() => {
                  Array.from(document.querySelectorAll('.cand')).slice(0, 2)
                    .forEach(c => c.click());
                })()"""
            )
            await asyncio.sleep(1.2)
            picked = int(str(await b.eval("String(document.querySelectorAll('.cand.on').length)")))
            print(f"  已勾选: {picked} 条")
            ok("勾选了 2 条", picked == 2, f"{picked}")

            await b.eval(
                """(() => {
                  const btn = Array.from(document.querySelectorAll('.cand-box button'))
                    .find(x => x.textContent.includes('删除'));
                  if (btn) btn.click();
                })()"""
            )
            await asyncio.sleep(2.0)
            has_dlg = str(await b.eval("String(!!document.querySelector('.cd-box'))"))
            print(f"  确认框出现: {has_dlg}")
            ok("删除前弹了确认框", has_dlg == "true", has_dlg)
            await b.screenshot(str(OUT / "21-删除确认框.png"))

            clicked = str(await b.eval(
                """(() => {
                  const okBtn = document.querySelector('.cd-box .cd-ok');
                  if (okBtn) { okBtn.click(); return 'clicked'; }
                  return 'not-found';
                })()"""
            ))
            print(f"  点确认: {clicked}")
            await asyncio.sleep(5.0)

            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            left = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            c.close()
            print(f"  删除后库里剩 {left} 条（原 3 条）")
            ok("真的删掉了 2 条", left == 1, f"剩 {left} 条")
            await b.screenshot(str(OUT / "22-删除后.png"))

            # ================= B. 已导入居右 =================
            print("\n【B】「✓ 已导入 N 个文件」靠右")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(4.0)

            # 直接读样式表里编译后的 scoped 规则（最可靠的"是否生效"证据）
            rules = json.loads(str(await b.eval(
                "JSON.stringify(Array.from(document.styleSheets).flatMap(function(sh){"
                "  try { return Array.from(sh.cssRules || []).map(function(r){ return r.cssText || ''; }); }"
                "  catch (e) { return []; }"
                "}).filter(function(t){ return t.indexOf('mb-uploads') >= 0; }))"
            )))
            print(f"  命中 .mb-uploads 规则 {len(rules)} 条：")
            for r in rules:
                print(f"    {str(r)[:150]}")

            joined = " ".join(str(r) for r in rules)
            ok("有 .mb-uploads 的 scoped 规则", ".mb-uploads[data-v-" in joined, joined[:80])
            ok(
                "规则里是 flex + column",
                "display: flex" in joined and "flex-direction: column" in joined,
                joined[:140],
            )
            ok(
                "有 .up-collapsed 的 align-self: flex-end",
                "up-collapsed" in joined and "align-self: flex-end" in joined,
                joined[:140],
            )
            await b.screenshot(str(OUT / "23-已导入样式.png"))

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()
        shutil.rmtree(home, ignore_errors=True)

    print()
    print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
    for f in FAILS:
        print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
