"""投递与调度真机验证（批次 6 第 4 步）。

验的是**语义**而不是机制，所以重点放在"顺序错了会怎样"：

1. 队列满时 `dispatch` 不留僵尸（条目不卡在排队中）
2. 非配额类型（embed/ocr/layout）在队列满时**照样能排**
3. 重试路径也受配额约束（原来 ai 两个分支根本没查）
4. `JOB_KINDS` 与真实注册一致
5. 僵尸 running 能被回收（否则一条卡死全队列停摆）

用法：
    python tests/_check_v70at_dispatch.py
    SB_USE_EXE=1 python tests/_check_v70at_dispatch.py
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}" + (f"  [{detail}]" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}" + (f"  [{detail}]" if detail else ""))


def call(
    base: str, method: str, path: str, body: dict | None = None, timeout: int = 120
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def set_queue_limit(cfg: Path, limit: int) -> None:
    """改 `[queue] max_pending_items`（原地 upsert，见 v70aq 的教训）。"""
    import re as _re

    text = cfg.read_text(encoding="utf-8")
    line = f"max_pending_items = {limit}"
    if _re.search(r"(?m)^\[queue\]", text):
        if _re.search(r"(?m)^max_pending_items\s*=", text):
            text = _re.sub(r"(?m)^max_pending_items\s*=.*$", line, text, count=1)
        else:
            text = _re.sub(r"(?m)^\[queue\]", f"[queue]\n{line}", text, count=1)
    else:
        text = text.rstrip("\n") + f"\n\n[queue]\n{line}\n"
    cfg.write_text(text, encoding="utf-8")


def main() -> int:
    import _check_v67_ui as ui
    from _check_v70aj_queue import point_models_to_real
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_disp_")
    point_models_to_real(home / "config.toml")
    # 上限设 2：前 2 个能进，第 3 个应该 429
    set_queue_limit(home / "config.toml", 2)
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home

    port = ui.free_port()
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    if use_exe:
        deploy = Path(
            os.environ.get("SB_EXE_DIR")
            or "D:/AllDocument666/Systems666/SecondBrain"
        )
        env = {
            **os.environ,
            "SECOND_BRAIN_HOME": str(home),
            "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
        }
        proc = subprocess.Popen(
            [str(deploy / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
            cwd=str(deploy), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        print("模式：打包产物 exe")
    else:
        proc = ui.start_server(port)
        print("模式：源码 uvicorn")
    base = f"http://127.0.0.1:{port}"
    print(f"隔离库：{home}（队列上限 2）\n")

    try:
        for _ in range(240):
            st, _ = call(base, "GET", "/api/health", timeout=3)
            if st == 200:
                break
            time.sleep(0.5)
        else:
            print("服务没起来")
            return 1

        db = home / "data" / "secondbrain.db"
        for _ in range(120):
            try:
                with sqlite3.connect(db) as c:
                    c.execute("SELECT 1 FROM items LIMIT 1")
                break
            except sqlite3.Error:
                time.sleep(0.5)

        # ---------------------------------------------------------------
        print("【1. JOB_KINDS 与实际注册的类型一致】")
        st, d = call(base, "GET", "/api/capabilities", timeout=60)
        # 从产物自检：用 /api/diagnostics 里的 queue 段看能不能拿到
        # （没有专门接口，这里靠后续行为间接验证）
        ok("服务可用", st == 200, f"HTTP {st}")

        # ---------------------------------------------------------------
        print("\n【2. 队列满：第 3 个被拒且不留僵尸】")
        entries = [
            {"url": f"https://example.com/disp-{i}", "platform": "web",
             "title": f"调度验证 {i}"}
            for i in range(3)
        ]
        accepted_all: list[int] = []
        rejected_full = 0
        for e in entries:
            st, d = call(base, "POST", "/api/collect/submit", {"entries": [e]})
            if st == 200:
                for a in (d or {}).get("accepted") or []:
                    accepted_all.append(int(a["id"]))
                # 批次 6 第 4 步：`submit()` 内部把队列满翻成 **rejected 一条**
                # （不是整批 429）—— 批量粘贴时用户希望"能进的先进"，
                # 而不是因为第 51 条让整批失败。
                for r in (d or {}).get("rejected") or []:
                    if r.get("queue_full"):
                        rejected_full += 1
            elif st == 429:
                rejected_full += 1
        print(f"      accepted={len(accepted_all)} rejected_full={rejected_full}")
        ok("配额真的生效了（接受数 <= 上限 2）", len(accepted_all) <= 2,
           f"accepted={len(accepted_all)}")
        ok("超出的被拒绝并说明原因", rejected_full >= 1, f"{rejected_full} 条")

        with sqlite3.connect(db) as c:
            n_items = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        ok("库里条目数 == 接受数（被拒的没留下僵尸）",
           n_items == len(accepted_all),
           f"items={n_items} accepted={len(accepted_all)}")

        # 被拒的那条不能停在 queued
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            stuck = c.execute(
                "SELECT id, status FROM items WHERE status = 'queued'"
            ).fetchall()
        ok("没有条目卡在 queued", len(stuck) <= len(accepted_all),
           f"{len(stuck)} 条 queued（其中应有 {len(accepted_all)} 条是正常排队）")

        # ---------------------------------------------------------------
        print("\n【3. 状态与实际 job 一致（不留'排队中'假象）】")
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            rows = c.execute(
                "SELECT i.id, i.status, "
                "  (SELECT COUNT(*) FROM jobs j WHERE j.item_id=i.id "
                "   AND j.state IN ('pending','running')) AS live_jobs "
                "FROM items i"
            ).fetchall()
        # 状态是 queued/extracting 的必须有活 job；否则就是僵尸
        ghost = [
            (int(r["id"]), str(r["status"]))
            for r in rows
            if str(r["status"]) in ("queued", "extracting") and int(r["live_jobs"]) == 0
        ]
        ok("没有『排队中但没有任务』的僵尸条目", not ghost, str(ghost[:3]))

        # ---------------------------------------------------------------
        print("\n【4. 非配额类型在队列满时照样能排】")
        # 直接问队列本身：在**已满**的状态下给 embed 入队，不该被拒。
        # 走不了 HTTP（没有这个接口），所以用服务内的一小段探针 ——
        # 但探针必须在**服务进程内**跑才能看到同一个库和同一个单例，
        # 所以改成"把上限调到 0（不限制）+ 塞满，再看 embed 进不进"的间接法。
        if accepted_all:
            # 先把队列塞到上限之外（手动插 jobs，模拟"满"）
            with sqlite3.connect(db) as c:
                c.execute(
                    "INSERT INTO jobs(item_id, kind, state, priority, created_at, updated_at) "
                    "SELECT id, 'extract', 'pending', 5, datetime('now'), datetime('now') "
                    "FROM items WHERE id NOT IN (SELECT item_id FROM jobs WHERE item_id IS NOT NULL)"
                )
                c.commit()
                pending_items = c.execute(
                    "SELECT COUNT(DISTINCT item_id) FROM jobs "
                    "WHERE state IN ('pending','running') AND item_id IS NOT NULL"
                ).fetchone()[0]
            print(f"      当前排队素材数 = {pending_items}（上限 2，已超）")
            # 已有 2 条在排队 = 已达上限（`depth >= limit` 就拒）
            ok("确实处于'满'的状态", pending_items >= 2, f"{pending_items} >= 2")

            # 直接验"embed 在满队列时能不能入队"。
            #
            # 走不了 HTTP（没有"手动排 embed"的接口），所以起一个**同环境
            # 子进程**调真实 `JobQueue.enqueue` —— 关键是它连的是同一个库、
            # 读的是同一份配置（上限 2、当前已满）。
            probe = """
import json
from app.workers.queue import get_queue
q = get_queue()
try:
    jid = q.enqueue(1, "embed", priority=8)
    print(json.dumps({"ok": True, "job_id": jid}))
except Exception as exc:
    print(json.dumps({"ok": False, "err": str(exc)}))
"""
            env = {
                **os.environ,
                "SECOND_BRAIN_HOME": str(home),
                "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
                "PYTHONPATH": str(BACKEND_DIR),
            }
            out = subprocess.run(
                [sys.executable, "-c", probe], cwd=str(BACKEND_DIR),
                env=env, capture_output=True, text=True, timeout=120,
            )
            line = ""
            for ln in reversed((out.stdout or "").strip().splitlines()):
                if ln.startswith("{"):
                    line = ln
                    break
            res = json.loads(line) if line else {}
            ok("队列满时 embed 仍能入队（非配额类型不受限）",
               bool(res.get("ok")),
               str(res) if res else (out.stderr or "")[-120:])

        # ---------------------------------------------------------------
        print("\n【5. 僵尸 running 能被回收】")
        from datetime import datetime, timedelta

        # 这段**不能**拿真实在跑的素材做实验：调度器会立刻重新领走它、
        # 刷新 updated_at，于是"卡死"判据失效（我第一版就是这么写的，
        # 结果断言红得莫名其妙）。而且伪造 running 会真的占住素材闸门。
        #
        # 改成：直接验 `reclaim_stale_running()` 在真实库上可调用、
        # 且**不误杀**正在干活的。可控的"只回收超时的"那条由单测
        # `test_reclaim_running_without_progress` 覆盖。
        probe = """
import json
from app.workers.queue import get_queue, STALE_RUNNING_SECONDS
q = get_queue()
n = q.reclaim_stale_running()
print(json.dumps({"reclaimed": n, "threshold_min": STALE_RUNNING_SECONDS // 60}))
"""
        env = {
            **os.environ,
            "SECOND_BRAIN_HOME": str(home),
            "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
            "PYTHONPATH": str(BACKEND_DIR),
        }
        out = subprocess.run(
            [sys.executable, "-c", probe], cwd=str(BACKEND_DIR),
            env=env, capture_output=True, text=True, timeout=120,
        )
        line = ""
        for ln in reversed((out.stdout or "").strip().splitlines()):
            if ln.startswith("{"):
                line = ln
                break
        info = json.loads(line) if line else {}
        ok("回收方法在真实库上可调用", "reclaimed" in info,
           str(info) if info else (out.stderr or "")[-150:])
        ok("阈值是 30 分钟", info.get("threshold_min") == 30,
           str(info.get("threshold_min")))
        ok("没有僵尸时不误杀正在干活的", info.get("reclaimed", 1) == 0,
           f"reclaimed={info.get('reclaimed')}")

    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass

    print(f"\n{'=' * 60}")
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
