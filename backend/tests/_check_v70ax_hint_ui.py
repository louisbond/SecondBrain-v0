"""审阅区胶囊标题的界面实测（v70ax）。

用户截图：三个同时转写的条目显示 `转写中 aeca` / `0219` / `cf94`，
分不清谁是谁。修法是转写中用**时长**（`12:34`）当区分符。

## 为什么必须看界面而不是只测后端

后端 `title_hint` 返回对，不代表界面显示对 —— 中间还有
`list_review_queue` → 路由 → 前端 `FileNameList` 三道转换。
只测后端会漏掉"路由没带 audio_ms"这类断层。

## 断言什么

- 胶囊数量 = 造的条目数
- 胶囊文字**互不相同**
- 没有一个胶囊是"纯 4 位哈希"形态（`转写中 aeca`）
- 至少一个带时长（`12:34` / `0:59` 这类）

跑法：
    ../.venv/Scripts/python.exe tests/_check_v70ax_hint_ui.py
    SB_USE_EXE=1 ...  # 验打包产物
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_v70ax_ui_")
os.environ["SECOND_BRAIN_HOME"] = str(HOME)
os.environ["SECOND_BRAIN_CONFIG"] = str(HOME / "config.toml")

import _check_v67_ui as U  # noqa: E402
from _check_v67_ui import start_server  # noqa: E402
from _check_v70_flow_ui import free_port, link_models  # noqa: E402
from cdp_client import Browser  # noqa: E402

FAILS: list[str] = []
PASSED = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
    else:
        FAILS.append(f"{name}  {detail}")
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))


def seed() -> int:
    """造三条转写中的条目，标题是内容哈希 + 三种时长。

    **关键：状态必须在服务起来之后才改成 `extracting`。**
    见 `main()` 里的说明 —— 造完再启动服务，worker 会立刻把它们判失败
    （文件不存在），界面就显示「采集失败」而不是「转写中」。
    """
    from app.services.ingest_service import get_ingest_service

    hashes = [
        "3de65a1abd713232bf40d81caceccf94",
        "e3341add3780e16e2a05e159258d0219",
        "43c0017012489295b380159da1f6a8f1",
    ]
    svc = get_ingest_service()
    for h in hashes:
        svc.submit([{"url": f"file:///{h}.mp4", "title": h, "platform": "local"}])
    return len(hashes)


def mark_extracting(base: str) -> None:
    """服务起来**之后**再改成 extracting（否则 worker 会立刻判失败）。

    **为什么要直连 sqlite3 而不是调接口**：
    后端没有"改状态"的接口（`PATCH /api/items/{id}` 只收 title/正文，
    状态迁移走 `VALID_TRANSITIONS` 白名单，`extracting` 只能由 worker 自己进）。
    而这里要验的正是"转写中那一刻界面上写什么"，所以只能直接写库。

    用**独立连接**写库是安全的：库在 WAL 模式，另一个进程的服务能看到提交。
    """
    import sqlite3

    db_path = HOME / "data" / "secondbrain.db"
    cases = [
        ("3de65a1abd713232bf40d81caceccf94", 754000),
        ("e3341add3780e16e2a05e159258d0219", 59953),
        ("43c0017012489295b380159da1f6a8f1", 126780),
    ]
    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        for h, ms in cases:
            conn.execute(
                "UPDATE items SET audio_ms = ?, status = 'extracting', "
                "error_reason = '', error_detail = '' WHERE title = ?",
                (ms, h),
            )
        conn.commit()
    finally:
        conn.close()


async def probe(base: str, expect: int) -> None:
    async with Browser() as b:
        await b.goto(f"{base}/workbench", settle=6.0)
        await b.wait_for("!!document.querySelector('.rv-names')", 60)
        await asyncio.sleep(3.0)  # 等审阅区轮询把列表拉回来

        raw = await b.eval(
            """JSON.stringify({
              names: Array.from(document.querySelectorAll('.rv-name'))
                .map(e => (e.innerText || '').trim()),
              body: ((document.querySelector('.rv-names') || {}).innerText || '').slice(0, 300),
              toast: Array.from(document.querySelectorAll('.toast')).map(t => t.textContent.trim())
            })"""
        )
        d = json.loads(str(raw))
        names = [n for n in d["names"] if n]
        print(f"  胶囊：{names}")

        ok(f"审阅区有 {expect} 个胶囊", len(names) == expect, f"{len(names)} 个")
        ok("胶囊文字互不相同", len(set(names)) == len(names), f"{names}")

        import re

        bad = [n for n in names if re.search(r"转写中\s+[0-9a-f]{4}\s*$", n)]
        ok("没有「转写中 xxxx」形态（4 位哈希）", not bad, f"{bad}")
        ok(
            "至少一个带时长（如 12:34）",
            any(re.search(r"\d+:\d{2}", n) for n in names),
            f"{names}",
        )
        # 措辞：本脚本把状态钉在 extracting，所以应当显示「转写中」。
        # 但 worker 可能在轮询间隙把它改判失败，两种都接受 ——
        # **关键是区分符是时长而不是哈希**（上面那条已验）。
        statuses = {n.split()[0] for n in names if n.startswith("（")}
        print(f"  措辞：{statuses}")
        # v73：空集合恒真是假绿 —— 没有可判定对象时不能算 PASS
        if statuses:
            ok(
                "措辞是「转写中」或「采集失败」之一（不出现别的前缀）",
                statuses <= {"（转写中", "（采集失败"},
                f"{statuses}",
            )
        else:
            print("SKIP  措辞断言（当前没有带状态前缀的条目）")
        ok(
            "页面无报错 toast",
            not [t for t in d["toast"] if "出错" in t or "失败" in t],
            str(d["toast"]),
        )

        shot = Path(BACKEND).parent / "docs" / "shots-v70av" / "pending-titles.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        await b.screenshot(str(shot))
        print(f"  截图：{shot}")


def main() -> int:
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    print(f"模式：{'打包产物(exe)' if use_exe else '源码'}")
    print(f"隔离目录：{HOME}")
    link_models(HOME)
    n = seed()
    print(f"造了 {n} 条转写中条目（哈希文件名 + 12:34 / 0:59 / 2:06）")

    port = free_port()
    if use_exe:
        import subprocess
        import time
        import urllib.request

        exe = Path(
            os.environ.get(
                "SB_EXE", "D:/AllDocument666/Systems666/SecondBrain/SecondBrain.exe"
            )
        )
        print(f"exe：{exe}")
        if not exe.exists():
            print(f"!! exe 不存在：{exe}")
            return 2
        env = os.environ.copy()
        env["SECOND_BRAIN_HOME"] = str(HOME)
        env["SECOND_BRAIN_CONFIG"] = str(HOME / "config.toml")
        proc = subprocess.Popen(
            [str(exe), "--no-browser", "--port", str(port)],
            cwd=str(exe.parent),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        for _ in range(180):
            try:
                urllib.request.urlopen(base + "/api/health", timeout=2)  # noqa: S310
                break
            except Exception:  # noqa: BLE001
                time.sleep(1)
    else:
        U.REAL_HOME = HOME
        proc = start_server(port)
        base = f"http://127.0.0.1:{port}"

    try:
        # **服务起来之后再改状态**：submit 时条目是 queued，worker 一启动
        # 就会去处理；如果我们在启动前就写成 extracting 且文件不存在，
        # worker 会立刻把它判成 extract_failed —— 界面上就看不到「转写中」。
        # （第一版就是这样：胶囊全显示「采集失败 12:34」，虽然可区分，
        #  但验的不是那个状态，等于测偏了。）
        mark_extracting(base)
        asyncio.run(probe(base, n))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=25)
        except Exception:  # noqa: BLE001
            proc.kill()

    print("\n" + "=" * 60)
    print(f"结果：{PASSED} 通过，{len(FAILS)} 失败")
    for f in FAILS:
        print(f"  ✗ {f}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
