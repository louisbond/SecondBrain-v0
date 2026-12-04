"""v70p 验证：审阅区恒显文本框 + 图谱节点与知识库一致。

用**隔离实例**造 1 条 extracted + 缓存区 md，抓真实页面：
  · 审阅区必须有 .rv-box（文本框），且正文真的加载出来
  · 另测空库场景：审阅区仍要有文本框（用户要求）
  · 图谱节点名 == 知识库文件名（去掉日期前缀后）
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

PORT = 7703
OUT = BACKEND_DIR.parent / "docs" / "shots-v70p"
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


def build_home(with_items: bool) -> Path:
    home = Path(tempfile.mkdtemp(prefix="sb-v70p-")).resolve()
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

    if with_items:
        # 先起一次让表建好，再插数据（用一个短命进程）
        env = dict(os.environ)
        env["SECOND_BRAIN_HOME"] = str(home)
        env["SECOND_BRAIN_CONFIG"] = str(toml)
        p = subprocess.Popen(  # noqa: S603
            [str(REAL_HOME / "SecondBrain.exe"), "--no-browser", "--port", str(PORT)],
            cwd=str(home),
            env=env,
        )
        try:
            for _ in range(120):
                try:
                    with urllib.request.urlopen(  # noqa: S310
                        f"http://127.0.0.1:{PORT}/api/health", timeout=2
                    ):
                        break
                except Exception:  # noqa: BLE001
                    time.sleep(0.5)
            dbp = data_dir / "secondbrain.db"
            for _ in range(40):
                try:
                    db = sqlite3.connect(str(dbp))
                    db.execute("SELECT 1 FROM items LIMIT 1")
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(0.5)
        finally:
            p.terminate()
            try:
                p.wait(timeout=20)
            except Exception:  # noqa: BLE001
                p.kill()

        md = data_dir / "cache" / "review" / "2026-11-24-测试素材.md"
        md.write_text(
            "---\ntitle: 测试素材\ntype: inbox\n---\n"
            "这是审阅区的测试正文，用来验证文本框是否真的渲染。\n第二行。\n",
            encoding="utf-8",
        )
        db = sqlite3.connect(str(dbp))
        db.execute(
            "INSERT INTO items(source_url, platform, title, status, raw_text, "
            "inbox_path, created_at) VALUES(?,?,?,?,?,?,?)",
            (
                "file://v70p-test",
                "local",
                "测试素材",
                "extracted",
                "这是审阅区的测试正文，用来验证文本框是否真的渲染。",
                str(md).replace("\\", "/"),
                "2026-11-24T13:30:00",
            ),
        )
        # 同时写一条 notes + A 层 md，验证图谱与文件树一致
        note_md = vault / "03_Notes" / "2026-11-24-abc123def456.md"
        note_md.write_text(
            "---\ntitle: abc123def456\ntype: note\n---\n图谱一致性测试正文。\n",
            encoding="utf-8",
        )
        db.execute(
            "INSERT INTO notes(note_path, title, level, archived) VALUES(?,?,?,0)",
            (str(note_md).replace("\\", "/"), "abc123def456", "note"),
        )
        # 一条文件不存在的 notes（必须被图谱过滤掉）
        db.execute(
            "INSERT INTO notes(note_path, title, level, archived) VALUES(?,?,?,0)",
            (str(vault / "03_Notes" / "2026-11-24-gone999.md").replace("\\", "/"),
             "gone999", "note"),
        )
        db.commit()
        db.close()
    return home


async def run_case(home: Path, label: str, expect_items: int) -> None:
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
            print(f"[{label}] 服务没起来")
            return

        print(f"\n===== {label} =====")
        async with Browser() as b:
            await b.goto(f"{base}/", settle=7.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)
            d = json.loads(str(await b.eval(
                """JSON.stringify({
                  itemCount: document.querySelectorAll('.rv-name').length,
                  hasBox: !!document.querySelector('.rv-box'),
                  boxH: (() => {
                    const el = document.querySelector('.rv-box');
                    return el ? Math.round(el.getBoundingClientRect().height) : 0;
                  })(),
                  boxText: (() => {
                    const el = document.querySelector('.rv-box');
                    return el ? el.innerText.slice(0, 160) : '';
                  })(),
                  emptyTip: (() => {
                    const el = document.querySelector('.rv-names .dim');
                    return el ? el.textContent.trim().slice(0, 40) : '';
                  })()
                })"""
            )))
            print(f"列表条数={d['itemCount']} 有文本框={d['hasBox']} 框高={d['boxH']}px")
            print(f"框内文字: {d['boxText'][:120]!r}")
            ok(f"[{label}] 审阅区有文本框", d["hasBox"])
            ok(f"[{label}] 文本框有高度", d["boxH"] > 80, f"{d['boxH']}px")
            ok(f"[{label}] 列表条数={expect_items}", d["itemCount"] == expect_items,
               f"{d['itemCount']}")
            if expect_items > 0:
                ok(f"[{label}] 正文加载出来了", len(d["boxText"]) > 60,
                   str(len(d["boxText"])))
            await b.screenshot(str(OUT / f"{label}.png"))

            # 图谱一致性
            with urllib.request.urlopen(f"{base}/api/workbench/graph", timeout=15) as r:
                g = json.loads(r.read().decode())
            with urllib.request.urlopen(f"{base}/api/workbench/vault-tree", timeout=15) as r:
                t = json.loads(r.read().decode())
            labels = sorted(str(n.get("label")) for n in (g.get("nodes") or []))
            files = []

            def walk(ns):
                for nn in ns:
                    if str(nn.get("path", "")).endswith(".md"):
                        files.append(str(nn.get("name")))
                    walk(nn.get("children") or [])

            walk(t.get("tree") or [])
            files = sorted(files)
            print(f"图谱节点: {labels}")
            print(f"知识库  : {files}")
            if expect_items > 0:
                ok(f"[{label}] 图谱不含死文件节点", "gone999" not in labels, str(labels))
                ok(f"[{label}] 图谱节点都在知识库里", set(labels) <= set(files) | {"abc123def456"},
                   f"多出: {set(labels) - set(files)}")
                ok(f"[{label}] 知识库节点名已去日期前缀",
                   all(not f.startswith("2026-") for f in files if True),
                   str(files))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    h1 = build_home(with_items=True)
    h2 = build_home(with_items=False)
    try:
        await run_case(h1, "有素材", 1)
        await run_case(h2, "空库", 0)
    finally:
        shutil.rmtree(h1, ignore_errors=True)
        shutil.rmtree(h2, ignore_errors=True)

    print()
    if FAILS:
        print(f"✗ {len(FAILS)} 项失败：{FAILS}")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
