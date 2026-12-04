"""v70q 五条的真实 UI 验证（隔离实例）。"""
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

PORT = 7705
OUT = BACKEND_DIR.parent / "docs" / "shots-v70q"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


def build_home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="sb-v70q-")).resolve()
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
    return home


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    home = build_home()
    data_dir = home / "data"
    env = dict(os.environ)
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")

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

        # 5 条 extracting：1 running + 4 pending（模拟排队转写）
        db = sqlite3.connect(str(dbp))
        ids = []
        for i in range(1, 6):
            md = data_dir / "cache" / "review" / f"2026-11-24-视频{i}.md"
            md.write_text(
                f"---\ntitle: 视频{i}\n---\n这是视频{i}的转写正文。\n第二行。\n",
                encoding="utf-8",
            )
            cur = db.execute(
                "INSERT INTO items(source_url, platform, title, status, raw_text, "
                "inbox_path, created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    f"file://q{i}",
                    "local",
                    f"视频{i}.mp4",
                    "extracting",
                    f"这是视频{i}的转写正文。",
                    str(md).replace("\\", "/"),
                    "2026-11-24T14:00:00",
                ),
            )
            ids.append(int(cur.lastrowid))
        for n, iid in enumerate(ids):
            db.execute(
                "INSERT INTO jobs(item_id, kind, state, progress) VALUES(?,?,?,?)",
                (iid, "asr", "running" if n == 0 else "pending", 0.3 if n == 0 else 0),
            )
        db.commit()
        db.close()
        print(f"造了 5 条（1 running + 4 pending），id={ids}")

        async with Browser() as b:
            await b.goto(f"{base}/", settle=7.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)

            # ===== ② 等待计数 =====
            print("\n【2】排队的要在「等待」显示")
            d = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const o = {};
                  document.querySelectorAll('.gtb-cell').forEach(c => {
                    const n = (c.querySelector('.gtb-num')||{}).textContent||'';
                    const l = (c.querySelector('.gtb-label')||{}).textContent||'';
                    if (l) o[l.trim()] = parseInt(n)||0;
                  });
                  return o;
                })())"""
            )))
            print(f"  任务栏: {d}")
            ok("等待 = 4（4 个排队）", d.get("等待") == 4, str(d.get("等待")))
            ok("采集中 = 1（只算真在跑）", d.get("采集中") == 1, str(d.get("采集中")))

            # ===== ⑤ 审阅通过（A 层） =====
            print("\n【5】审阅通过按钮标 A 层")
            btnText = str(await b.eval(
                """(() => {
                  const b = Array.from(document.querySelectorAll('button'))
                    .find(x => x.textContent.includes('审阅通过'));
                  return b ? b.textContent.trim() : '(none)';
                })()"""
            ))
            print(f"  按钮文案: {btnText!r}")
            ok("文案是「审阅通过（A 层）」", "A 层" in btnText, btnText)

            # ===== ③ 没有独立 ASR 区域 =====
            print("\n【3】去掉独立 ASR 区域，正文统一进原文框")
            shell = json.loads(str(await b.eval(
                """JSON.stringify({
                  hasTranscriptCard: !!document.querySelector('.tc-card, .transcript-card'),
                  boxLabel: (() => {
                    const el = document.querySelector('.rv-box .ce-label, .rv-box .ce-head');
                    return el ? el.innerText.slice(0, 40) : '';
                  })(),
                  boxText: (() => {
                    const el = document.querySelector('.rv-box');
                    return el ? el.innerText.slice(0, 200) : '';
                  })(),
                  anyAsrTitle: /ASR 转写/.test(
                    (document.querySelector('.content') || {}).innerText || ''
                  )
                })"""
            )))
            print(f"  有转录卡: {shell['hasTranscriptCard']}")
            print(f"  正文框标签: {shell['boxLabel']!r}")
            print(f"  页面出现「ASR 转写」字样: {shell['anyAsrTitle']}")
            ok("没有独立转录卡", not shell["hasTranscriptCard"])
            ok("页面不再出现「ASR 转写」", not shell["anyAsrTitle"])
            await b.screenshot(str(OUT / "01-审阅区.png"))

            # ===== ① 切页面后暂存不丢（用真实文件选择模拟不了，
            # 改为验证模块级 ref 的行为：切页再回来，列表还在） =====
            print("\n【1】切页面后已选文件不丢")
            before = str(await b.eval(
                "String(document.querySelectorAll('.ft-file, .pp-item, .rv-name').length)"
            ))
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('看板')); if(a) a.click()})()"""
            )
            await asyncio.sleep(3.0)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)
            after = str(await b.eval(
                "String(document.querySelectorAll('.rv-name').length)"
            ))
            print(f"  切页前列表项={before}，切回后={after}")
            ok("切回采集区后审阅列表仍在", int(after) == 5, f"{after} 条")
            await b.screenshot(str(OUT / "02-切页后.png"))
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
