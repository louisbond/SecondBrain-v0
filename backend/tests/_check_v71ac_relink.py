"""v71ac 批次 2 端到端验收：改名/移动后跨层双链同步。

自起源码实例 + 隔离库，构造 A→B→C 三层引用链，通过 API 改名后
验证引用方 md 文本、graph_edges、反向链接都更新。
"""
from __future__ import annotations

import asyncio
import json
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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def api(base: str, path: str, method: str = "GET", body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30) as r:
        return json.loads(r.read().decode())


async def main() -> int:
    home = make_isolated_home("sb_relink_e2e_")
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND_DIR), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(180):
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(base + "/api/health", timeout=2) as r:
                if r.status == 200:
                    break
        except Exception:
            pass
        await asyncio.sleep(0.5)

    ok, fails = [], []
    try:
        vault = home / "vault"
        # A 层素材
        a = vault / "01_Inbox" / "2026-12-02-原始素材.md"
        a.parent.mkdir(parents=True, exist_ok=True)
        a.write_text("---\ntitle: 原始素材\n---\n\n视频原文", encoding="utf-8")
        # B 层成品，source_inbox 指向 A
        b = vault / "02_Processed" / "2026-12-02-提炼成品.md"
        b.parent.mkdir(parents=True, exist_ok=True)
        b.write_text(
            '---\ntitle: 提炼成品\nsource_inbox: "[[01_Inbox/原始素材]]"\n---\n\n摘要',
            encoding="utf-8",
        )
        # C 层笔记，引用 B（含别名与锚点）
        c = vault / "03_Notes" / "2026-12-02-我的笔记.md"
        c.parent.mkdir(parents=True, exist_ok=True)
        c.write_text(
            "---\ntitle: 我的笔记\n---\n\n[[提炼成品]]\n[[提炼成品|别名]]\n[[提炼成品#锚点]]\n",
            encoding="utf-8",
        )

        # 通过 notes.rename 改 B 的名
        res = api(base, "/api/notes/rename", "POST", {
            "note_path": "02_Processed/2026-12-02-提炼成品.md",
            "new_name": "2026-12-02-新成品",
        })
        print("[1] rename 返回:", res.get("ok"), res.get("relink"))
        if res.get("relink", {}).get("links_refreshed"):
            ok.append("改名后重建了 links 表")
        else:
            fails.append(f"没重建 links 表：{res.get('relink')}")

        new_b = vault / "02_Processed" / "2026-12-02-新成品.md"
        if not new_b.exists():
            fails.append("物理改名失败")
        else:
            ok.append("物理改名成功")

        c_text = c.read_text(encoding="utf-8")
        print("[2] C 层引用:", repr(c_text))
        # 改名保留日期前缀（文件名即身份），所以新 target 是 2026-12-02-新成品
        for frag in ("[[2026-12-02-新成品]]", "[[2026-12-02-新成品|别名]]", "[[2026-12-02-新成品#锚点]]"):
            if frag in c_text:
                ok.append(f"双链已更新：{frag}")
            else:
                fails.append(f"双链没更新：{frag}")
        if "提炼成品" in c_text:
            fails.append("旧名残留")

        b_text = new_b.read_text(encoding="utf-8")
        print("[3] B 层 source_inbox:", repr(b_text))
        if "新成品" in b_text or "原始素材" in b_text:
            ok.append("B 层 frontmatter 保留有效引用")
        else:
            fails.append("B 层 frontmatter 引用丢失")

        # 真浏览器打开 C 层笔记确认渲染不报错
        async with Browser(width=1364, height=900) as b:
            await b.goto(f"{base}/note/{c.as_posix()}", settle=3.0)
            await asyncio.sleep(1.5)
            errs = list(b.page_errors)[:3]
            print("[4] 页面错误:", errs)
            if not errs:
                ok.append("阅读页零 JS 错误")
            else:
                fails.append(f"阅读页报错：{errs}")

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
