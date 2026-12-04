"""v70bd 真机验证：链接与本地文件的功能对等（2026-11-27）。

## 为什么不是 pytest

本批三处修复**全都是界面行为**：

  ① 「保留音频」对链接是否真的生效 —— 后端 `media_available` 的判定；
  ② 任务状态页点条目能否选中**那一条**的原文 —— 跨页面握手；
  ③ 「粘贴文案」在正文薄的条目上能否点开并**看到输入框** —— 按钮 + 面板。

② 和 ③ 的共同点是「看起来改了、其实看不到」：
`requestFocusItem` 写了但审阅区没读、按钮放宽了但面板没放宽 ——
pytest 查源码字符串都能过（测试文件里留着 `canFillBody` 就够了），
只有真的在浏览器里点一下才知道有没有反应。

所以这里起隔离实例 + 真浏览器（CDP），点真按钮、读真 DOM。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v70bd_ui.py
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))
from cdp_client import Browser  # noqa: E402

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> bool:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    if cond:
        PASSED.append(label)
    else:
        FAILED.append((label, detail))
    return cond


# ---------------------------------------------------------------------------
# 造数据
# ---------------------------------------------------------------------------


def wait_tables(db: Path, timeout: float = 60.0) -> bool:
    """等迁移建完表 —— health 通了不代表迁移跑完（踩过）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with sqlite3.connect(db) as conn:
                conn.execute("SELECT 1 FROM items LIMIT 1")
            return True
        except sqlite3.Error:
            time.sleep(0.4)
    return False


def seed_items(db: Path) -> tuple[int, int]:
    """写三条能覆盖三处修复的条目，返回 (薄正文id, 有音频id)。

    · 薄正文 + extracted：验「粘贴文案」能点开（非失败态）
    · 有 audio_path 但文件不存在：验「听音频」不出现（悬空路径）
    · 有 audio_path 且文件存在：验「听音频」出现（对照组，防"全都不显示"假绿）
    """
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    media = db.parent / "cache" / "media"
    media.mkdir(parents=True, exist_ok=True)
    real_audio = media / "v70bd-real.mp3"
    real_audio.write_bytes(b"ID3\x00\x00\x00" + b"\x00" * 64)

    with sqlite3.connect(db) as conn:
        cur = conn.execute(
            "INSERT INTO items(source_url, platform, title, status, raw_text, "
            "extractor, created_at) VALUES(?,?,?,?,?,?,?)",
            (
                "https://www.bilibili.com/video/BV1vd70bd01",
                "bilibili",
                "v70bd-薄正文-只有标题和简介",
                "extracted",
                "简介只有二十来个字。",
                "bilibili",
                now,
            ),
        )
        thin_id = int(cur.lastrowid or 0)

        conn.execute(
            "INSERT INTO items(source_url, platform, title, status, raw_text, "
            "audio_path, audio_ms, extractor, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "https://www.bilibili.com/video/BV1vd70bd02",
                "bilibili",
                "v70bd-悬空音频-文件已被删",
                "extracted",
                "正文够长" + "填充" * 180,
                str(media / "gone-forever.mp3"),
                12000,
                "bilibili",
                now,
            ),
        )
        dangling_id = int(cur.lastrowid or 0)

        conn.execute(
            "INSERT INTO items(source_url, platform, title, status, raw_text, "
            "audio_path, audio_ms, extractor, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "https://www.bilibili.com/video/BV1vd70bd03",
                "bilibili",
                "v70bd-真音频-文件在",
                "extracted",
                "正文够长" + "填充" * 180,
                str(real_audio),
                15000,
                "bilibili",
                now,
            ),
        )
        real_id = int(cur.lastrowid or 0)
        conn.commit()

    print(f"  造数据: 薄正文={thin_id} 悬空音频={dangling_id} 真音频={real_id}")
    return thin_id, real_id


def api(base: str, path: str) -> dict:
    req = urllib.request.Request(base + path)
    with urllib.request.urlopen(req, timeout=30) as r:
        import json

        return json.loads(r.read().decode() or "{}")


# ---------------------------------------------------------------------------
# 浏览器实测
# ---------------------------------------------------------------------------


async def check(base: str, thin_id: int, real_id: int) -> None:
    async with Browser() as b:
        # ============ ③ 任务状态页：薄正文能点开「粘贴文案」 ============
        print("\n【③ 粘贴文案 · 正文薄（非失败态）也能补】")
        await b.goto(f"{base}/status", settle=2.5)
        await b.wait_for("document.querySelectorAll('.task-item').length>0", 20)

        await b.click_text(".task-item button", "粘贴文案")
        opened = await b.wait_for("!!document.querySelector('.fill-box')", 6)
        ok("薄正文条目点「粘贴文案」后出现输入框", opened,
           "" if opened else "fill-box 没出现 —— 按钮条件放宽了但面板没放宽")

        if opened:
            ph = await b.eval(
                "document.querySelector('.fill-box textarea')?.getAttribute('placeholder')||''"
            )
            ok("输入框有提示文案", "粘贴" in str(ph), str(ph))

        # ============ ① has_audio 判文件存在 ============
        print("\n【① 听音频 · 悬空路径不显示 / 真文件显示】")
        await b.goto(f"{base}/status", settle=2.5)
        await b.wait_for("document.querySelectorAll('.task-item').length>0", 20)

        listen = await b.eval(
            "Array.from(document.querySelectorAll('.task-item')).map(e=>({"
            "  title:(e.querySelector('.title')?.textContent||'').trim(),"
            "  hasListen:Array.from(e.querySelectorAll('button'))"
            "    .some(b=>b.textContent.trim()==='听音频')"
            "}))"
        )
        rows = list(listen or [])
        dangling = next((r for r in rows if "悬空音频" in r["title"]), None)
        real = next((r for r in rows if "真音频" in r["title"]), None)
        ok("悬空路径条目不显示「听音频」", dangling is not None and not dangling["hasListen"],
           str(dangling))
        ok("真文件条目**仍**显示「听音频」（防全都不显示的假绿）",
           real is not None and real["hasListen"], str(real))

        # ============ ② 点条目 → 审阅区选中那一条 ============
        print("\n【② 任务状态页点进去要看到**这条**的原文】")
        # 先记住要点的是哪条（薄正文那条，标题特征明显）
        clicked = await b.eval(
            """(() => {
              const rows = Array.from(document.querySelectorAll('.task-item'));
              const t = rows.find(e => (e.querySelector('.title')?.textContent||'').includes('薄正文'));
              if (!t) return null;
              t.click();
              return 'clicked';
            })()"""
        )
        ok("找到并点击薄正文条目", clicked == "clicked", str(clicked))

        await b.wait_for("location.pathname.includes('workbench')", 12)
        path_now = await b.eval("location.pathname")
        ok("跳到了采集区", "workbench" in str(path_now), str(path_now))

        # 等审阅区渲染完，读当前选中的标题
        # 选择器必须用 `.rv-name.on`：审阅区文件名条是 FileNameList，
        # 选中态是 `.rv-name.on`（踩过：写成 .review-item.selected 永远空 → 假红）
        await b.wait_for("!!document.querySelector('.rv-name.on')", 20)
        sel = await b.eval(
            """(() => {
              const el = document.querySelector('.rv-name.on');
              return el ? el.textContent.trim().slice(0,60) : '';
            })()"""
        )
        ok("采集区选中的是**刚才点的那条**", "薄正文" in str(sel),
           f"selected={sel!r}" if "薄正文" in str(sel) else
           f"selected={sel!r} —— 不是目标条目，用户会以为「看不了原文」")

        # 原文框里也该是这条的正文。
        # 审阅区走的是 ContentEditor 的**阅读态 B**（`RawTextBlock`，带行号），
        # 不是 `.ce-md-body`（那是原创区 renderImages 分支）——
        # 改 A 组件跑 B 页面验会得出"改了没用"的错误结论（踩过）。
        await b.wait_for(
            "!!document.querySelector('.ce .rtb-box')"
            "&&document.querySelector('.ce .rtb-box').textContent.trim().length>0",
            15,
        )
        body = await b.eval(
            """(() => {
              const el = document.querySelector('.ce .rtb-box');
              return el ? el.textContent.slice(0,120) : '';
            })()"""
        )
        ok("原文框内容属于这条（含简介那几个字）", "简介" in str(body),
           f"body={body!r}")


# ---------------------------------------------------------------------------


def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_v70bd_")
    (home / "config").mkdir(exist_ok=True)
    import shutil

    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home  # 必须改模块级常量，构造函数里是硬编码的
    port = ui.free_port()
    proc = ui.start_server(port)
    base = f"http://127.0.0.1:{port}"

    print("=" * 74)
    print("v70bd 真机验证：链接与本地文件的功能对等")
    print(f"隔离库：{home}")
    print("=" * 74)

    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.time() + 120
        up = False
        while time.time() < deadline:
            try:
                with op.open(f"{base}/api/health", timeout=3) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.4)
        if not ok("隔离实例启动", up, base):
            return 1

        db = home / "data" / "secondbrain.db"
        if not ok("数据库迁移完成", wait_tables(db)):
            return 1

        thin_id, real_id = seed_items(db)

        # 经接口确认 has_audio 真的按文件存在判定（后端层，不只是前端模板）
        scene = api(base, "/api/workbench/status?limit=200")
        rows = list((scene or {}).get("items") or [])
        by_title = {str(r.get("title") or ""): r for r in rows}
        dangling = by_title.get("v70bd-悬空音频-文件已被删") or {}
        real = by_title.get("v70bd-真音频-文件在") or {}
        ok("接口: 悬空 audio_path → has_audio=false", dangling.get("has_audio") is False,
           str(dangling.get("has_audio")))
        ok("接口: 真音频文件 → has_audio=true", real.get("has_audio") is True,
           str(real.get("has_audio")))
        ok("接口: 薄正文条目 raw_len 很小", int((by_title.get("v70bd-薄正文-只有标题和简介") or {}).get("raw_len") or 0) < 200,
           str((by_title.get("v70bd-薄正文-只有标题和简介") or {}).get("raw_len")))

        asyncio.run(check(base, thin_id, real_id))
    finally:
        proc.terminate()

    print("\n" + "=" * 74)
    print(f"v70bd 真机验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
