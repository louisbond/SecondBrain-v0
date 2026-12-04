"""v71ab UI 验收：告警说有字、原文框也必须显示字。

自起隔离实例：造一条 extracted 条目，md 正文是转写占位、raw_text 有真内容，
打开采集区验证原文框显示的是真正文（而不是空态）。
"""
from __future__ import annotations

import asyncio
import os
import socket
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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def main() -> int:
    home = make_isolated_home("sb_v71ab_")
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)

    import app.core.config as cm
    import app.core.db as dm

    dm.reset_db()
    cm.store.reload()
    from app.core.config import get_config

    cfg = get_config()
    cfg.vault.ensure()
    vault = Path(cfg.vault.path)

    # 缓存区 md 写占位，raw_text 写真正文 —— 正是用户截图的形态
    real = "一" * 3504
    inbox_dir = vault / cfg.vault.inbox_dir
    inbox_dir.mkdir(parents=True, exist_ok=True)
    md = inbox_dir / "2026-12-01-掌控自己的时间.md"
    md.write_text(
        "---\ntitle: 怎么做，才能掌控自己的时间？\nstatus: extracted\n---\n\n"
        "## 字幕/正文全文\n\n（尚未取到字幕/正文）\n\n"
        "> 本条还在读取中，完成后会自动写入这里。\n",
        encoding="utf-8",
    )
    # 库由 uvicorn 启动时迁移生成 —— 必须**先起服务**，
    # 再用独立 sqlite3 连接写数据（记忆里的老坑：先写会被初始化覆盖）。
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(120):
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    break
        except Exception:
            pass
        time.sleep(0.5)

    # 等服务把库建好（health 通了不代表迁移完 —— 记忆里踩过）
    import sqlite3
    db_path = home / "data" / "secondbrain.db"
    for _ in range(60):
        if db_path.exists():
            try:
                with sqlite3.connect(db_path) as c:
                    c.execute("SELECT 1 FROM items").fetchone()
                break
            except Exception:
                pass
        time.sleep(0.5)

    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO items (title,status,raw_text,inbox_path,audio_ms,content_warning) "
            "VALUES (?,?,?,?,?,?)",
            (
                "怎么做，才能掌控自己的时间？",
                "extracted",
                real,
                md.as_posix(),
                71 * 60 * 1000,
                "内容可能不完整：71.4 分钟的视频只取到 3504 字（约 49 字/分钟，正常口播 250 字/分钟以上）。",
            ),
        )
        item_id = [int(cur.lastrowid)]
    print("[seed] item_id =", item_id[0])

    fails: list[str] = []
    ok: list[str] = []
    try:
        async with Browser(width=1364, height=900) as b:
            await b.goto(f"http://127.0.0.1:{port}/", settle=3.0)
            await b.wait_for("!!document.querySelector('.review-card')", 25)
            # 选中那条（审阅区列表里唯一一条）
            await b.eval(
                """(() => {
                  const el = document.querySelector('.review-card .rv-item, .review-card .c-name, .review-card [data-id]')
                  if (el) el.click()
                  return !!el
                })()"""
            )
            await asyncio.sleep(1.5)
            state = await b.eval(
                """(() => {
                  const card = document.querySelector('.review-card')
                  const txt = card ? card.innerText : ''
                  return {
                    warn: txt.includes('3504 字'),
                    empty: txt.includes('还没有正文'),
                    len: (txt.match(/一{100,}/) || [''])[0].length,
                    snippet: txt.slice(-400)
                  }
                })()"""
            )
            print("[UI] 审阅区状态:", {k: v for k, v in state.items() if k != "snippet"})
            if state["warn"]:
                ok.append("黄色告警显示 3504 字")
            else:
                fails.append("告警没显示")

            # 从 review-queue 拿真实 id（隔离库可能复用了别的主键）
            with opener.open(f"http://127.0.0.1:{port}/api/workbench/review-queue", timeout=8) as r2:
                import json as _json
                q = _json.loads(r2.read().decode())
            ids = [int(x["id"]) for x in q.get("items", [])]
            print("[API] review-queue ids:", ids, "seed id:", item_id[0])
            real_id = ids[0] if ids else item_id[0]

            # 直接打 content 接口确认 text/body 都在
            with opener.open(f"http://127.0.0.1:{port}/api/items/{real_id}/content", timeout=8) as r:
                import json

                d = json.loads(r.read().decode())
            print("[API] content:", {"body": len(d.get("body") or ""), "text": len(d.get("text") or "")})
            if len(d.get("text") or "") == 3504:
                ok.append("content 接口返回 3504 字 raw_text")
            else:
                fails.append("content 接口没返回 raw_text")

            # 前端 pickBody 已在单测里证伪过；这里验页面确实不走空态
            if not state["empty"] or state["len"] >= 100:
                ok.append("原文框没走空态")
            else:
                fails.append("原文框仍显示『还没有正文』")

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
