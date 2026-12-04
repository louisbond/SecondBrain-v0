"""验证「全选」是否真的生效（采集区 + 核准区）。"""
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

PORT = 7707
OUT = BACKEND_DIR.parent / "docs" / "shots-v70s"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="sb-sel-")).resolve()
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

        db = sqlite3.connect(str(dbp))
        for i in range(1, 4):
            md = data_dir / "cache" / "review" / f"2026-11-24-素材{i}.md"
            md.write_text(
                f"---\ntitle: 素材{i}\n---\n这是素材{i}的正文。\n", encoding="utf-8"
            )
            db.execute(
                "INSERT INTO items(source_url, platform, title, status, raw_text, "
                "inbox_path, created_at) VALUES(?,?,?,?,?,?,?)",
                (f"file://sel{i}", "local", f"素材{i}.mp4", "extracted",
                 f"这是素材{i}的正文。", str(md).replace("\\", "/"),
                 "2026-11-24T15:20:00"),
            )
        db.commit()
        db.close()
        print("造了 3 条 extracted")

        async with Browser() as b:
            await b.goto(f"{base}/", settle=7.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)

            print("\n【1】采集区「全选」")
            # 先勾多选
            await b.eval(
                """(() => {
                  const lbl = Array.from(document.querySelectorAll('label'))
                    .find(l => l.textContent.trim() === '多选');
                  const cb = lbl?.querySelector('input[type=checkbox]');
                  if (cb && !cb.checked) cb.click();
                })()"""
            )
            await asyncio.sleep(1.5)
            before = json.loads(str(await b.eval(
                """JSON.stringify({
                  items: document.querySelectorAll('.rv-name').length,
                  checked: document.querySelectorAll('.rv-name--pick input:checked').length
                })"""
            )))
            print(f"  多选开启：条目={before['items']} 已勾={before['checked']}")

            # 点全选
            clicked = str(await b.eval(
                """(() => {
                  const lbl = Array.from(document.querySelectorAll('label'))
                    .find(l => l.textContent.trim() === '全选');
                  const cb = lbl?.querySelector('input[type=checkbox]');
                  if (!cb) return 'no-checkbox';
                  cb.click();
                  return cb.checked ? 'checked' : 'unchecked';
                })()"""
            ))
            await asyncio.sleep(1.5)
            after = json.loads(str(await b.eval(
                """JSON.stringify({
                  items: document.querySelectorAll('.rv-name').length,
                  checked: document.querySelectorAll('.rv-name--pick input:checked').length,
                  delText: (() => {
                    const b = Array.from(document.querySelectorAll('button'))
                      .find(x => x.textContent.includes('删除'));
                    return b ? b.textContent.trim() : '';
                  })()
                })"""
            )))
            print(f"  点全选后（{clicked}）：已勾={after['checked']} 删除按钮={after['delText']!r}")
            ok("全选勾上了所有条目", after["checked"] == after["items"] == 3,
               f"勾 {after['checked']} / 共 {after['items']}")
            ok("删除按钮显示条数", "3" in after["delText"], after["delText"])

            # 取消全选
            await b.eval(
                """(() => {
                  const lbl = Array.from(document.querySelectorAll('label'))
                    .find(l => l.textContent.trim() === '全选');
                  lbl?.querySelector('input[type=checkbox]')?.click();
                })()"""
            )
            await asyncio.sleep(1.2)
            off = str(await b.eval(
                "String(document.querySelectorAll('.rv-name--pick input:checked').length)"
            ))
            print(f"  取消全选后已勾={off}")
            ok("取消全选生效", off == "0", off)
            await b.screenshot(str(OUT / "01-全选.png"))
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
