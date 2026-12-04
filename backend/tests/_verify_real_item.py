"""用**用户真实那条数据**验证新前端审阅区能显示。

用户报「审阅还是没改好，采集的文字还是没显示」。
实测发现他跑的是旧版前端（U_HZtKYh），而修好的版本是 D7Adbjfg。
这个脚本把真实库的那条 extracted 数据复制到隔离库，
用**新版前端**渲染，证明代码本身是对的。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v70_flow_ui import free_port, link_models, make_isolated_home, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
OUT = BACKEND_DIR.parent / "docs" / "shots-v70e"


def copy_real_item(home: Path) -> None:  # noqa: D103
    """把真实库那条 extracted 数据搬到隔离库（含 md 文件）。"""
    db = home / "data" / "secondbrain.db"
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            c = sqlite3.connect(str(db))
            c.execute("SELECT 1 FROM items LIMIT 1")
            c.close()
            break
        except sqlite3.Error:
            time.sleep(0.4)

    real_db = REAL_HOME / "data" / "secondbrain.db"
    src = sqlite3.connect(str(real_db))
    src.row_factory = sqlite3.Row
    rows = [dict(r) for r in src.execute("SELECT * FROM items")]
    src.close()

    conn = sqlite3.connect(str(db))
    for r in rows:
        cols = [k for k in r if k != "id"]
        ph = ",".join(["?"] * len(cols))
        conn.execute(
            f"INSERT INTO items({','.join(cols)}) VALUES({ph})",
            [r[k] for k in cols],
        )
        # 把 md 也拷过去，并把 inbox_path 改指隔离库
        old = Path(str(r.get("inbox_path") or ""))
        if old.exists():
            dst_dir = home / "data" / "cache" / "review"
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / old.name
            shutil.copy2(old, dst)
            conn.execute(
                "UPDATE items SET inbox_path=? WHERE source_url=?",
                (dst.as_posix(), r["source_url"]),
            )
    conn.commit()
    conn.close()
    print(f"已复制 {len(rows)} 条真实数据")


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    home = make_isolated_home("sb_v70e_verify_")
    link_models(home)
    port = free_port()
    proc = start_server(home, port)
    base = f"http://127.0.0.1:{port}"
    try:
        copy_real_item(home)
        async with Browser() as b:
            await b.goto(f"{base}/", settle=5.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 40)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)

            probe = await b.eval(
                """JSON.stringify((() => {
                  const names = Array.from(document.querySelectorAll('.rv-name'))
                    .map(x => x.textContent.trim());
                  const box = document.querySelector('.rv-box');
                  // 阅读态是 RawTextBlock：.rtb-box > .rtb-line > .rtb-lt
                  const lines = box ? Array.from(box.querySelectorAll('.rtb-lt'))
                    .map(x => x.textContent) : [];
                  const emptyEl = box ? box.querySelector('.rtb-empty') : null;
                  return {
                    nav: document.querySelectorAll('.nav-item').length,
                    names,
                    hasBox: !!box,
                    lineCount: lines.length,
                    boxText: lines.slice(0, 6).join(' | ').slice(0, 200),
                    emptyText: emptyEl ? emptyEl.textContent.trim() : '',
                    meta: (document.querySelector('.rv-meta')||{}).innerText || '',
                    errs: Array.from(document.querySelectorAll('.toast'))
                      .map(t => t.textContent.trim())
                  };
                })())"""
            )
            d = json.loads(str(probe))
            print("\n=== 审阅区实测 ===")
            print("  胶囊:", d["names"])
            print("  正文框存在:", d["hasBox"])
            print("  正文行数:", d["lineCount"])
            print("  正文前几行:", repr(d["boxText"]))
            print("  空态文案:", repr(d["emptyText"]))
            print("  元信息:", repr(d["meta"][:80]))
            print("  错误:", d["errs"])

            ok = (
                len(d["names"]) >= 1
                and d["hasBox"]
                and d["lineCount"] >= 3
                and len(d["boxText"]) > 20
                and not d["errs"]
            )
            print("\n结论:", "✓ 审阅区能正常显示标题和正文" if ok else "✗ 仍有问题")
            await b.screenshot(str(OUT / "01-真实数据-审阅区.png"))
            return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except Exception:  # noqa: BLE001
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
