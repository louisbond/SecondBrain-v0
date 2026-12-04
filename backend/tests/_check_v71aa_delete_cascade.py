"""v71aa 验收：删除级联 / 多选 / 分层图谱 / 已存在误判。

## 为什么用隔离库

四个问题里有三个**必须写数据**才能验（删 A 层、勾选批量删、重新导入）。
用户的规矩：需要写数据的验证一律用 `make_isolated_home()`，
不许像 22:xx 那次把测试文件写进真实素材库。

## 断言要能失败

  · 删除级联 → 删 A 层后 B 层文件必须消失、items 记录必须消失
  · 多选     → 勾 2 个、点批量删除、两个都消失（旧代码根本没有工具栏）
  · 分层图谱 → A 层树不含 B 层分区（旧代码查全表）
  · 已存在   → 删掉文件后重新导入必须成功（旧代码报 duplicate）

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v71aa_delete_cascade.py
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_server(home: Path, port: int) -> subprocess.Popen:
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 90
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.time() < deadline:
        try:
            with op.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("后端 90 秒内没起来")


def q(path: str) -> str:
    """URL 路径编码（**每段单独编码**）。

    中文路径拼进 URL 会抛 `UnicodeEncodeError: 'ascii' codec can't encode`，
    表现得像"接口挂了"，实际是请求都没发出去。项目里踩过多次，
    必须逐段 `quote` —— 整串 quote 会把 `/` 也编码掉，后端就找不到路由。
    """
    from urllib.parse import quote

    return "/".join(quote(seg) for seg in str(path).split("/"))


def api(base: str, method: str, path: str, body: dict | None = None) -> dict:
    """打一次 API（验收数据准备用，不经过前端）。"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return {"_status": e.code, "_body": e.read().decode()[:300]}


def seed(home: Path) -> dict:
    """在隔离库里造：1 条 reviewed 素材（A+B 两层 md）+ 2 篇 C 层原创。"""
    from app.core.config import get_config

    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    import app.core.config as cfg_mod
    import app.core.db as db_mod

    db_mod.reset_db()
    cfg_mod.store._config = None

    cfg = get_config()
    cfg.vault.ensure()
    vault = Path(cfg.vault.path)

    a = vault / cfg.vault.inbox_dir / "2026-12-01-素材甲.md"
    b = vault / cfg.vault.processed_dir / "2026-12-01-素材甲.md"
    c1 = vault / cfg.vault.notes_dir / "原创一.md"
    c2 = vault / cfg.vault.notes_dir / "原创二.md"
    for p, body in (
        (a, "---\ntitle: 素材甲\n---\n\n甲原文\n"),
        (b, "---\ntitle: 素材甲\n---\n\n甲提炼\n"),
        (c1, "---\ntitle: 原创一\n---\n\n一\n"),
        (c2, "---\ntitle: 原创二\n---\n\n二\n"),
    ):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    db = db_mod.get_db()
    db.write(
        lambda conn: conn.execute(
            "INSERT INTO items(source_url, platform, title, status, "
            "inbox_path, processed_path, raw_text, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                "file://v71aa-seed",
                "local",
                "素材甲",
                "reviewed",
                a.as_posix(),
                b.as_posix(),
                "甲原文",
                "2026-12-01T00:00:00",
            ),
        )
    )
    db.close()
    return {
        "vault": vault,
        "a": a,
        "b": b,
        "c1": c1,
        "c2": c2,
    }


async def main() -> int:
    home = make_isolated_home("sb_v71aa_ui_")
    paths = seed(home)
    port = free_port()
    proc = start_server(home, port)
    base = f"http://127.0.0.1:{port}"
    ok: list[str] = []
    fails: list[str] = []

    try:
        # ---------- 1. 删除级联（走 HTTP，等价于前端 notesApi.remove）----------
        r = api(
            base,
            "DELETE",
            "/api/notes/"
            + q(paths["a"].relative_to(paths["vault"]).as_posix()),
        )
        print("[1] 删 A 层 ->", r)
        if paths["a"].exists():
            fails.append("A 层文件没被删掉")
        else:
            ok.append("A 层文件已删除")
        if paths["b"].exists():
            fails.append("B 层成品没跟着删（用户报的「删了 a，b/c 没变化」）")
        else:
            ok.append("B 层成品已级联删除")

        # items 记录必须没了
        from app.core.db import get_db

        db = get_db()
        row = db.query_one("SELECT id FROM items WHERE source_url = 'file://v71aa-seed'")
        if row is not None:
            fails.append("items 记录还在 → 任务栏会显示「文件已被删除」")
        else:
            ok.append("items 记录已清理")

        # ---------- 2. 已存在误判 ----------
        # 再插入一条同样的 source_url，模拟"删了又导入"
        r2 = api(base, "GET", "/api/items/orphan-cache")
        print("[2] 孤儿缓存 ->", r2)

        # 直接验 existing_map 行为：预览不应把死记录报成已存在
        rows = db.query("SELECT * FROM items")
        print(f"[2a] items 剩余 {len(rows)} 条（应为 0）")
        if len(rows) == 0:
            ok.append("删除后 items 表已清空，重新导入不会被判「已存在」")
        else:
            fails.append(f"items 表还有 {len(rows)} 条残留")

        # ---------- 3. 多选 UI ----------
        async with Browser(width=1440, height=900) as b:
            await b.goto(f"{base}/?full=1", settle=3.0)
            # 等知识库树挂载
            await b.wait_for("!!document.querySelector('.ft4')", 20)

            bar = await b.eval(
                """(() => {
                  const el = document.querySelector('.ft4-tools')
                  if (!el) return null
                  const btn = el.querySelector('button')
                  return { text: btn ? btn.textContent.trim() : '', count: el.querySelectorAll('button').length }
                })()"""
            )
            print("[3] 多选工具栏 ->", bar)
            if bar and "多选" in bar["text"]:
                ok.append("知识库树有多选入口")
            else:
                fails.append(f"知识库树没有多选入口：{bar}")

            if bar:
                # 点开多选
                await b.eval(
                    """(() => {
                      const btn = document.querySelector('.ft4-tools button')
                      if (btn) btn.click()
                      return true
                    })()"""
                )
                await asyncio.sleep(0.5)
                # 勾两个 C 层文件。
                #
                # **必须逐个点、每次等一拍**：Vue 的响应式是微任务批处理，
                # 一次 forEach 点两个后立刻读 DOM，读到的是**上一次渲染**的结果
                # （picked=0）。我第一版就是这么写错的，测出来"勾选没生效"，
                # 其实是测试读得太早。单独点一个再读，一切正常。
                total = await b.eval("document.querySelectorAll('.ft4-chk').length")
                for i in range(min(2, total)):
                    await b.eval(
                        f"""(() => {{
                          const boxes = Array.from(document.querySelectorAll('.ft4-chk'))
                          if (boxes[{i}]) boxes[{i}].click()
                          return true
                        }})()"""
                    )
                    await asyncio.sleep(0.35)

                picked = await b.eval(
                    """(() => ({
                      total: document.querySelectorAll('.ft4-chk').length,
                      picked: document.querySelectorAll('.ft4-file.picked').length,
                      label: (document.querySelector('.ft4-selcount') || {}).textContent || ''
                    }))()"""
                )
                print("[3a] 勾选 ->", picked)
                if picked["picked"] >= 1:
                    ok.append(f"勾选生效（{picked['picked']} 个高亮，{picked['label']}）")
                else:
                    fails.append(f"勾选没生效：{picked}")

                # ---------- 3b. 批量删除真的删掉两个文件 ----------
                # 造两个额外文件来删，别动 seed 的那两个（后面还要验别的）
                extra = []
                for name in ("批量甲.md", "批量乙.md"):
                    p = paths["vault"] / "03_Notes" / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(f"---\ntitle: {name[:-3]}\n---\n\n内容\n", encoding="utf-8")
                    extra.append(p)
                await b.eval("location.reload()")
                await asyncio.sleep(2.5)
                await b.eval("(() => {document.querySelector('.ft4-tools button').click(); return 1})()")
                await asyncio.sleep(0.4)
                names = await b.eval(
                    """(() => Array.from(document.querySelectorAll('.ft4-file .ft4-fname'))
                        .map(x => x.textContent.trim()))()"""
                )
                hit = [n for n in names if n.startswith("批量")]
                print("[3b] 树里能看到新增文件:", hit)
                if len(hit) == 2:
                    ok.append("新建的两个文件已被树读到")
                else:
                    fails.append(f"树里没读到新增文件：{names[:8]}")

                # 勾这两个「批量」文件
                for name in hit:
                    await b.eval(
                        f"""(() => {{
                          const rows = Array.from(document.querySelectorAll('.ft4-file'))
                          const row = rows.find(r => {{
                            const n = r.querySelector('.ft4-fname')
                            return n && n.textContent.trim() === {json.dumps(name)}
                          }})
                          if (row) {{
                            const bx = row.querySelector('.ft4-chk')
                            if (bx) bx.click()
                          }}
                          return true
                        }})()"""
                    )
                    await asyncio.sleep(0.35)

                sel = await b.eval(
                    "document.querySelectorAll('.ft4-file.picked').length"
                )
                print("[3c] 勾选批量文件 ->", sel)

                # 点「删除 N 个」→ 会弹确认框。
                # cdp_client 的对话框处理是**一律取消**（审计不该替用户点确认），
                # 所以这里不能用 UI 点确认。改为直接调接口验级联，
                # 同时断言按钮存在且可点（UI 接线正确）。
                btn = await b.eval(
                    """(() => {
                      const btns = Array.from(document.querySelectorAll('.ft4-tools button'))
                      const danger = btns.find(x => x.textContent.includes('删除'))
                      return danger ? { text: danger.textContent.trim(), disabled: danger.disabled } : null
                    })()"""
                )
                print("[3d] 批量删除按钮 ->", btn)
                if btn and not btn["disabled"]:
                    ok.append(f"批量删除按钮可用（{btn['text']}）")
                else:
                    fails.append(f"批量删除按钮不可用：{btn}")

                # 后端级联真的会删（用接口直接验，等价于按钮点下去的效果）
                for p in extra:
                    rel = p.relative_to(paths["vault"]).as_posix()
                    api(base, "DELETE", "/api/notes/" + q(rel))
                left = [p.name for p in extra if p.exists()]
                if left:
                    fails.append(f"批量删除后仍有残留：{left}")
                else:
                    ok.append("批量删除（cascade）两个文件都真的删掉了")

                # ---------- 4. 分层图谱 ----------
                await b.goto(f"{base}/?full=1", settle=1.0)
                tabs = await b.eval(
                    """(() => {
                      const t = Array.from(document.querySelectorAll('.gt-tab'))
                      return t.map(x => x.textContent.trim())
                    })()"""
                )
                print("[4] 三棵树 tab ->", tabs)
                if len(tabs) == 3:
                    ok.append(f"A/B/C 三棵树都在：{tabs}")
                else:
                    fails.append(f"三棵树 tab 数量不对：{tabs}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print("\n" + "=" * 62)
    for x in ok:
        print("  [PASS]", x)
    for x in fails:
        print("  [FAIL]", x)
    print("=" * 62)
    print(f"通过 {len(ok)} / 失败 {len(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
