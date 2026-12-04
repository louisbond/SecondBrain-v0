"""批次 9 界面截图：设置 → 常规设置里的「回收站」卡（v70am）。

用**部署目录的 exe**，HOME 用隔离库 —— 需要造两条已删记录，
不该往用户的真实回收站里塞演示数据。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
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

DEPLOY = Path(os.environ.get("SB_EXE") or "D:/AllDocument666/Systems666/SecondBrain")
OUT = BACKEND_DIR.parent / "docs" / "shots-v70am"


def call(base: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode())
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def seed(home: Path) -> None:
    """造两条素材 + 各自的 A 层 md，然后把它们删掉（产生回收站记录）。

    走真实接口删（`DELETE /api/items/{id}`），这样进回收站的是
    真实的快照与文件搬运结果，不是手搓的假数据。
    """
    inbox = home / "vault" / "01_Inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    db = home / "data" / "secondbrain.db"
    conn = sqlite3.connect(db)
    ids: list[int] = []
    try:
        for title, body in (
            ("演示-一篇被删的视频笔记.mp4", "这是一段被误删的转写正文，用来演示回收站。"),
            ("演示-另一条误删素材.mp4", "第二条演示素材。"),
        ):
            md = inbox / f"{title}.md"
            md.write_text(f"# 原始内容：{title}\n\n## 字幕/正文全文\n{body}\n", encoding="utf-8")
            cur = conn.execute(
                "INSERT INTO items(source_url, platform, title, status, raw_text, "
                "inbox_path, extractor, created_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"file://{title}",
                    "local",
                    title,
                    "raw_ready",
                    body,
                    md.as_posix(),
                    "file_upload",
                    time.strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
            ids.append(int(cur.lastrowid or 0))
        conn.commit()
    finally:
        conn.close()
    return ids


async def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    OUT.mkdir(parents=True, exist_ok=True)
    home = make_isolated_home("sb_trashui_")
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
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
    base = f"http://127.0.0.1:{port}"
    ready = False
    for _ in range(150):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                ready = True
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    if not ready:
        print("服务没起来")
        proc.terminate()
        return 1

    try:
        for _ in range(120):
            try:
                with sqlite3.connect(home / "data" / "secondbrain.db") as c:
                    c.execute("SELECT 1 FROM items LIMIT 1")
                break
            except sqlite3.Error:
                time.sleep(0.5)

        ids = seed(home)
        print("造了 2 条素材：", ids)
        for iid in ids:
            st, d = call(base, "DELETE", f"/api/items/{iid}")
            print(f"  删除 {iid} → HTTP {st} trash={d.get('trash_id')}")
        st, d = call(base, "GET", "/api/trash")
        print("回收站：", json.dumps(d, ensure_ascii=False)[:200])

        async with Browser() as b:
            await b.goto(f"{base}/manage", settle=4.0)
            found = await b.eval(
                """(() => {
                  const titles = Array.from(document.querySelectorAll('.card-title'));
                  const hit = titles.find(e => e.textContent.includes('回收站'));
                  if (!hit) return false;
                  hit.closest('.card').scrollIntoView({ block: 'center' });
                  return true;
                })()"""
            )
            print("找到回收站卡：", found)
            await asyncio.sleep(1.2)
            rows = await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.tr-row'))
                   .map(r => r.innerText.replace(/\\n/g, ' ')))"""
            )
            print("卡片内容：", rows)
            await b.screenshot(str(OUT / "01-回收站.png"))
    finally:
        proc.terminate()
    print(f"截图目录：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
