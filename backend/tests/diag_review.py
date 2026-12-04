"""审阅区诊断：一键导出「为什么这里看不到素材」的全部事实。

## 为什么需要这个（用户 2026-11-23）

用户反复说：「采集完还是到不了（审阅区），而你的测试时能在这显示，
我也不知道你怎么对接上的」。

问题在于**现场会变**：我测的时候库里是 3 条 `extracted`（正常显示），
而用户截图那一刻库里是 1 条 `extracted` + 4 条转写中 —— 不同的数据
表现出不同的症状，用当前库永远复现不了当时的现场。

所以改成**让用户自己抓现场**：

    python backend/tests/diag_review.py

它会：
  1. 读真实数据库，列出每条的 status / staged / md 是否存在 / 显示标题
  2. 用后端逻辑算一遍「审阅区应显示哪几条」
  3. 起真实 exe，抓一遍「界面实际显示什么」
  4. 把 3 和 4 的差异**逐条对比**打印出来
  5. 结果同时写进 `data/logs/review-diag-<时间>.txt`

有差异就是 bug（附上具体是哪条、为什么），没差异就是当时的库确实没有
可审阅素材。用户把输出发出来，结论就直接有了，不用再互相猜。

用法（在项目根目录）：

    .venv/Scripts/python.exe backend/tests/diag_review.py
    .venv/Scripts/python.exe backend/tests/diag_review.py --headless   # 不起窗口
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

DEPLOY = Path(os.environ.get("SECOND_BRAIN_HOME", str(BACKEND_DIR.parent.parent / "SecondBrain")))
PORT = 7688

#: 审阅区可见状态 —— **从后端唯一定义处派生**（v71o，2026-11-30）。
#:
#: 这里原本自己硬编码了一份，注释说"为了发现前后端差异"。但实际情况是：
#: v71d 把 `queued` / `extracting` 移出白名单后，**这份副本没跟上** ——
#: 诊断脚本会把两条本该隐藏的条目判成"应该可见"，得出"审阅区漏显示"的
#: 错误结论。诊断工具给出错误结论，比没有诊断更糟。
#:
#: 现在直接 import 后端常量。前端 `stages.js` 的 REVIEWABLE 保持一致
#: 由 `test_v70at` 系列兜着（后端常量 → 前端常量的单向校验）。
try:
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    REVIEWABLE = set(_REVIEW_QUEUE_STATUSES)
except Exception:  # noqa: BLE001 - 诊断脚本要在任何环境下都能跑
    REVIEWABLE = {"extracted", "pending_review", "ai_failed", "extract_failed"}

OUT: list[str] = []


def say(line: str = "") -> None:
    print(line)
    OUT.append(line)


def dump_db(home: Path) -> list[dict]:
    """把 items 表读出来，附上 md 是否存在。"""
    db = home / "data" / "secondbrain.db"
    if not db.exists():
        say(f"!! 数据库不存在：{db}")
        return []
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = []
    for r in conn.execute(
        "SELECT id, status, title, inbox_path, length(raw_text) AS rl, "
        "asr, audio_path FROM items ORDER BY id DESC"
    ):
        d = dict(r)
        p = str(d.get("inbox_path") or "")
        d["md_exists"] = bool(p) and Path(p).exists()
        rows.append(d)
    conn.close()
    return rows


async def grab_ui() -> dict:
    """起真实 exe，抓审阅区实际渲染出来的东西。"""
    from cdp_client import Browser

    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    base = f"http://127.0.0.1:{PORT}"
    try:
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        else:
            return {"error": "服务没起来"}

        async with Browser() as b:
            await b.goto(f"{base}/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 50)
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(5.0)
            return json.loads(
                str(
                    await b.eval(
                        """JSON.stringify((() => {
                          const names = Array.from(document.querySelectorAll('.rv-name'))
                            .map(x => {
                              const t = x.querySelector('.rv-t');
                              return (t || x).textContent.trim();
                            });
                          const chips = {};
                          document.querySelectorAll('.gtb-cell').forEach(c => {
                            const n = (c.querySelector('.gtb-num')||{}).textContent || '';
                            const l = (c.querySelector('.gtb-label')||{}).textContent || '';
                            if (l) chips[l] = parseInt(n) || 0;
                          });
                          const emptyEl = document.querySelector('.rv-names .dim');
                          const meta = document.querySelector('.rv-meta');
                          return {
                            names,
                            chips,
                            emptyText: emptyEl ? emptyEl.textContent.trim() : '',
                            metaText: meta ? meta.innerText.replace(/\\s+/g,' ').trim() : '',
                            hasBox: !!document.querySelector('.rv-box'),
                            errBadges: Array.from(document.querySelectorAll('.badge.danger'))
                              .map(x => x.textContent.trim()),
                            jsErrors: window.__sbErrors || []
                          };
                        })())"""
                    )
                )
            )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default=str(DEPLOY))
    args = ap.parse_args()
    home = Path(args.home)

    say("=" * 72)
    say(f"审阅区诊断  {datetime.now():%Y-%m-%d %H:%M:%S}")
    say(f"data home: {home}")
    say("=" * 72)

    # ---- 1. 库里的真实状态 ----
    rows = dump_db(home)
    say(f"\n【1】数据库 items（共 {len(rows)} 条，按 id 倒序）")
    for r in rows:
        mark = "✓可见" if r["status"] in REVIEWABLE else "✗不显示"
        say(
            f"  id={r['id']:<4} {r['status']:<14} {mark}  "
            f"md={'有' if r['md_exists'] else '**缺**'}  "
            f"正文={r['rl'] or 0:>5}字  {str(r['title'] or '')[:26]}"
        )

    expect = [r for r in rows if r["status"] in REVIEWABLE]
    say(f"\n【2】按前端规则，审阅区**应该**显示 {len(expect)} 条")
    for r in expect:
        say(f"  · {str(r['title'] or '')[:40]}")

    # ---- 3. 界面实际显示 ----
    say("\n【3】启动真实 exe，抓界面实际渲染…")
    ui = asyncio.run(grab_ui())
    if ui.get("error"):
        say(f"  !! {ui['error']}")
        return 1
    say(f"  任务栏: {ui['chips']}")
    say(f"  审阅区条数: {len(ui['names'])}")
    for n in ui["names"]:
        say(f"    · {n[:44]}")
    if ui["emptyText"]:
        say(f"  空态文案: {ui['emptyText']}")
    if ui["metaText"]:
        say(f"  当前选中: {ui['metaText'][:70]}")
    if ui["errBadges"]:
        say(f"  ⚠ 错误徽标: {ui['errBadges']}")

    # ---- 4. 差异 ----
    say("\n【4】对照结论")
    want = len(expect)
    got = len(ui["names"])
    if want == got:
        say(f"  ✓ 库里应显示 {want} 条，界面显示 {got} 条 —— 一致")
        if want == 0:
            say("  → 当时确实没有可审阅素材（不是 bug）")
    else:
        say(f"  ✗ **不一致**：库里应显示 {want} 条，界面只显示 {got} 条")
        say("  → 这是 bug，请把本文件内容发出来")

    # 逐条对照：库里的可审阅条目，看标题是否出现在界面
    shown = set(ui["names"])
    missing = [r for r in expect if not any(str(r["title"] or "")[:12] in s for s in shown)]
    if missing:
        say(f"\n  界面缺失 {len(missing)} 条：")
        for r in missing:
            why = []
            if not r["md_exists"]:
                why.append("md 文件不存在")
            if r["status"] == "extracting":
                why.append("仍在转写")
            say(f"    · id={r['id']} {str(r['title'] or '')[:30]}  {','.join(why) or '原因待查'}")

    # ---- 写文件 ----
    log_dir = home / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    dst = log_dir / f"review-diag-{datetime.now():%Y%m%d-%H%M%S}.txt"
    dst.write_text("\n".join(OUT), encoding="utf-8")
    say(f"\n已写入 {dst}")
    return 0 if want == got else 1


if __name__ == "__main__":
    raise SystemExit(main())
