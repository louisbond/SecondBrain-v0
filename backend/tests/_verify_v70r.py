"""v70r 验证：状态变化秒级同步 + 配图只在编辑态。

用隔离实例：先造 extracting，页面打开后再改成 extracted，
测量审阅区跟上需要多久（旧实现最坏 3s+，新实现应在下一个任务栏周期内）。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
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

from _isolation_guard import REAL_HOME, assert_isolated  # noqa: E402
from cdp_client import Browser  # noqa: E402

PORT = 7706
OUT = BACKEND_DIR.parent / "docs" / "shots-v70r"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="sb-v70r-")).resolve()
    assert_isolated(home / "data")
    data_dir = home / "data"
    data_dir.mkdir(parents=True)
    vault = home / "vault"
    for d in ("01_Inbox", "02_Processed", "03_Notes", "_reports", "assets"):
        (vault / d).mkdir(parents=True, exist_ok=True)
    (data_dir / "cache" / "review").mkdir(parents=True, exist_ok=True)

    shutil.copytree(REAL_HOME / "config", home / "config", dirs_exist_ok=True)
    toml = home / "config" / "config.toml"
    lines = []
    for ln in toml.read_text(encoding="utf-8").splitlines():
        st = ln.strip()
        if st.startswith("path =") and "ChaoNaoKu" in ln:
            lines.append(f'path = "{vault.as_posix()}"')
        elif st.startswith("data_dir ="):
            lines.append(f'data_dir = "{data_dir.as_posix()}"')
        elif st.startswith("db_path ="):
            lines.append(f'db_path = "{(data_dir / "secondbrain.db").as_posix()}"')
        elif st.startswith("allow_lan ="):
            lines.append("allow_lan = false")
        else:
            lines.append(ln)
    toml.write_text("\n".join(lines) + "\n", encoding="utf-8")

    env = dict(os.environ)
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(toml)

    proc = subprocess.Popen(  # noqa: S603
        [str(REAL_HOME / "SecondBrain.exe"), "--no-browser", "--port", str(PORT)],
        cwd=str(home),
        env=env,
    )
    base = f"http://127.0.0.1:{PORT}"
    try:
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        else:
            print("服务没起来")
            return 1

        dbp = data_dir / "secondbrain.db"
        for _ in range(60):
            try:
                db = sqlite3.connect(str(dbp))
                db.execute("SELECT 1 FROM items LIMIT 1")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)

        md = data_dir / "cache" / "review" / "2026-11-24-同步测试.md"
        md.write_text(
            "---\ntitle: 同步测试\n---\n这是同步测试的正文内容，用于验证状态同步。\n",
            encoding="utf-8",
        )
        db = sqlite3.connect(str(dbp))
        cur = db.execute(
            "INSERT INTO items(source_url, platform, title, status, raw_text, "
            "inbox_path, created_at) VALUES(?,?,?,?,?,?,?)",
            ("file://r70r", "local", "同步测试.mp4", "extracting",
             "这是同步测试的正文内容。", str(md).replace("\\", "/"),
             "2026-11-24T15:00:00"),
        )
        iid = int(cur.lastrowid or 0)
        db.execute(
            "INSERT INTO jobs(item_id, kind, state, progress) VALUES(?,?,?,?)",
            (iid, "asr", "running", 0.4),
        )
        db.commit()
        db.close()
        print(f"造了 1 条 extracting（id={iid}）")

        async with Browser() as b:
            await b.goto(f"{base}/", settle=7.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)

            state0 = json.loads(str(await b.eval(
                """JSON.stringify({
                  label: (() => {const e=document.querySelector('.rv-box');
                    return e ? e.innerText.slice(0, 30).replace(/\\n/g,' ') : '';})(),
                  chip: (() => {
                    let v = '';
                    document.querySelectorAll('.gtb-cell').forEach(c => {
                      if ((c.querySelector('.gtb-label')||{}).textContent?.includes('采集中'))
                        v = (c.querySelector('.gtb-num')||{}).textContent || '';
                    });
                    return v;
                  })()
                })"""
            )))
            print(f"  改前：正文框={state0['label']!r} 采集中={state0['chip']}")

            # ===== ① 配图模块：阅读态不该有 =====
            print("\n【2】配图模块只在编辑态")
            shot_read = str(await b.eval(
                "String(document.querySelectorAll('.shot-bar, .ms-shot').length)"
            ))
            shot_text = str(await b.eval(
                """(() => {
                  const t = (document.querySelector('.rv-box')?.parentElement||{}).innerText || '';
                  return /配图 0/.test(t) ? '有配图栏' : '无配图栏';
                })()"""
            ))
            print(f"  阅读态：配图元素={shot_read}，{shot_text}")
            ok("阅读态没有配图模块", shot_text == "无配图栏", shot_text)

            # 点编辑
            await b.eval(
                """(() => {
                  const btns = Array.from(document.querySelectorAll('.rv-box button'));
                  const e = btns.find(x => x.textContent.includes('编辑'));
                  if (e) e.click();
                })()"""
            )
            await asyncio.sleep(2.5)
            shot_edit = str(await b.eval(
                """(() => {
                  const t = document.body.innerText || '';
                  return /配图/.test(t) ? '有配图栏' : '无配图栏';
                })()"""
            ))
            print(f"  编辑态：{shot_edit}")
            ok("编辑态有配图模块", shot_edit == "有配图栏", shot_edit)
            await b.screenshot(str(OUT / "01-编辑态配图.png"))

            # 退出编辑
            await b.eval(
                """(() => {
                  const btns = Array.from(document.querySelectorAll('button'));
                  const e = btns.find(x => /完成|保存/.test(x.textContent));
                  if (e) e.click();
                })()"""
            )
            await asyncio.sleep(2.0)

            # ===== ② 状态同步速度 =====
            print("\n【1】状态变了，审阅区要立刻跟上")
            db = sqlite3.connect(str(dbp))
            db.execute("UPDATE items SET status='extracted' WHERE id=?", (iid,))
            db.execute("UPDATE jobs SET state='done' WHERE item_id=?", (iid,))
            db.commit()
            db.close()
            t0 = time.monotonic()
            print(f"  已在 {time.strftime('%H:%M:%S')} 把状态改成 extracted")

            synced_at = None
            for _ in range(30):  # 最多等 15 秒
                await asyncio.sleep(0.5)
                cur_state = json.loads(str(await b.eval(
                    """JSON.stringify({
                      label: (() => {const e=document.querySelector('.rv-box');
                        return e ? e.innerText.slice(0, 30).replace(/\\n/g,' ') : '';})()
                    })"""
                )))
                lbl = cur_state["label"]
                if "转写中" not in lbl and "排队" not in lbl:
                    synced_at = time.monotonic() - t0
                    print(f"  审阅区已跟上：{lbl!r}")
                    break
            if synced_at is None:
                print(f"  超时未跟上，当前标签={cur_state['label']!r}")

            ok("审阅区在 5 秒内跟上状态变化",
               synced_at is not None and synced_at <= 5.0,
               f"{synced_at:.1f}s" if synced_at else "超时")
            await b.screenshot(str(OUT / "02-同步后.png"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()
        shutil.rmtree(home, ignore_errors=True)

    print()
    if FAILS:
        print(f"✗ {len(FAILS)} 项失败：{FAILS}")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
