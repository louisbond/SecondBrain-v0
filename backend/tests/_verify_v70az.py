"""v70az 验收：三个用户报的问题。

1. 心跳是否真的在跑（决定"软件前台会不会弹系统通知"）
2. B 站字幕：没配 Cookie 时正文里必须有"为什么走转写"的说明
3. 审阅区「N 篇」与任务栏「N 待审阅」是否一致

用**真实库 + 部署产物**（用户的现场）。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
os.environ["SECOND_BRAIN_HOME"] = str(REAL_HOME)
os.environ["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")

from _check_v70_flow_ui import free_port  # noqa: E402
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


async def main() -> int:
    port = free_port()
    exe = REAL_HOME / "SecondBrain.exe"
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(REAL_HOME)
    env["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config" / "config.toml")
    proc = subprocess.Popen(
        [str(exe), "--no-browser", "--port", str(port)],
        cwd=str(REAL_HOME),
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

    try:
        async with Browser() as b:
            await b.goto(f"{base}/workbench", settle=8.0)
            await b.wait_for("!!document.querySelector('.rv-names')", 60)
            await asyncio.sleep(5.0)

            print("\n【1. 心跳：必须持续上报】")
            n1 = await _attention_count(REAL_HOME)
            print(f"    上报次数（5 秒窗口后）：{n1}")
            # 再等 20 秒（心跳间隔 15 秒），应该至少多 1 次
            await asyncio.sleep(20.0)
            n2 = await _attention_count(REAL_HOME)
            print(f"    20 秒后再数：{n2}")
            ok("心跳在上报（次数 > 0）", n2 > 0, f"{n2} 次")
            ok("心跳持续上报（20 秒内新增 ≥1）", n2 > n1, f"{n1} → {n2}")

            # 后端判定：用户在看
            r = await b.eval(
                """fetch('/api/system/attention', {method:'POST',
                     headers:{'Content-Type':'application/json'},
                     body: JSON.stringify({visible: true})})
                   .then(r => r.json()).then(j => JSON.stringify(j))"""
            )
            print(f"    后端 watching: {r}")

            print("\n【2. 审阅区篇数 vs 任务栏待审阅】")
            rq = json.loads(
                urllib.request.urlopen(
                    base + "/api/workbench/review-queue?limit=500", timeout=30
                ).read()
            )
            st = json.loads(
                urllib.request.urlopen(base + "/api/workbench/status?limit=200", timeout=30).read()
            )
            n_queue = len(rq.get("items") or [])
            n_review = int((st.get("stats") or {}).get("review") or 0)

            dom = await b.eval(
                """JSON.stringify({
                  pills: document.querySelectorAll('.rv-name').length,
                  badge: ((document.querySelector('.rv-title .badge') ||
                           document.querySelector('.card-title .badge') ||
                           {}).innerText || '').trim(),
                  allText: (document.querySelector('.rv-bar') || {}).innerText || ''
                })"""
            )
            d = json.loads(str(dom))
            print(f"    接口 review-queue={n_queue}  stats.review={n_review}")
            print(f"    界面胶囊={d['pills']}  标题徽标={d['badge']!r}")

            ok("接口两处一致", n_queue == n_review, f"{n_queue} vs {n_review}")
            ok("界面胶囊数 = 接口条数", d["pills"] == n_queue, f"{d['pills']} vs {n_queue}")
            ok(
                "「N 篇」徽标与胶囊数一致",
                not d["badge"] or str(n_queue) in d["badge"],
                f"badge={d['badge']!r}",
            )

            print("\n【3. B 站字幕来源说明】")
            # 从库里取一条 B 站条目，看正文有没有说明
            import sqlite3

            conn = sqlite3.connect(str(REAL_HOME / "data" / "secondbrain.db"))
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id,title,extractor,substr(raw_text,1,180) AS head "
                "FROM items WHERE platform='bilibili' ORDER BY id"
            ).fetchall()
            conn.close()
            print(f"    B 站条目 {len(rows)} 条")
            for r2 in rows:
                ex = str(r2["extractor"])
                has_hint = "语音转写" in str(r2["head"]) or "未获取到字幕" in str(r2["head"])
                print(
                    f"      id={r2['id']} ext={ex:14} 有来源说明={has_hint} "
                    f"{str(r2['title'])[:18]!r}"
                )
            # **配了 Cookie 时不该有"未配登录态"的说明**（v70az 修正）。
            #
            # 这条断言原来写成"转写来的必须有说明"，但那是**没配 Cookie**时的
            # 语义。现在 Cookie 已配好，8/9 是"视频本身没字幕"的正常转写，
            # 不该被加提示（加了才是错 —— 会误导用户去查一个没问题的配置）。
            from app.workers.pipeline import _read_cookie

            has_ck = bool((_read_cookie("bilibili") or "").strip())
            asr_rows = [r2 for r2 in rows if "asr" in str(r2["extractor"])]
            if has_ck:
                ok(
                    "已配 Cookie → 不该出现「未配登录态」的误导说明",
                    all("未获取到字幕" not in str(r2["head"]) for r2 in asr_rows),
                    f"{[r2['id'] for r2 in asr_rows]}",
                )
            else:
                ok(
                    "未配 Cookie → 转写条目应说明原因",
                    all(
                        "语音转写" in str(r2["head"]) or "未获取到字幕" in str(r2["head"])
                        for r2 in asr_rows
                    ),
                    f"{[r2['id'] for r2 in asr_rows]}",
                )

            shot = REAL_HOME / "docs" / "shots-v70az" / "review-count.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            await b.screenshot(str(shot))
            print(f"    截图: {shot}")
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


async def _attention_count(home: Path) -> int:
    """数日志里 `/api/system/attention` 的条数。"""
    log = home / "logs" / "app.log"
    if not log.is_file():
        return 0
    try:
        txt = log.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    return txt.count("/api/system/attention")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
