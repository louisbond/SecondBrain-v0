"""验证「排队等 ASR 的条目显示为等待」—— 用户第 2 条抱怨的实证。

用户原话：「不是说多任务不是并行的吗，至少不是 5 个并行的吧，
怎么没有任务在【空闲】排队」。

根因：`item_state` 只认 `job.state == 'running'` 算在跑，而 `extracting`
在 STAGE_MAP 里恒为 `run`。于是 5 个视频导入时（ASR 池只有 1 个 worker），
1 条真在跑、4 条在排队，界面却把 5 条全画成「进行中」。

这个脚本**不调真实 ASR**（那要几分钟），而是直接在隔离库里造出
「1 running + 4 pending」的 job 组合，然后打 /api/workbench/status
看统计口径对不对。这样几秒就能跑完，且结论确定。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v70_flow_ui import free_port, make_isolated_home, start_server  # noqa: E402


def call(base: str, path: str) -> dict:
    url = f"{base}{path}"
    with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310
        return json.loads(r.read().decode("utf-8"))


def wait_up(base: str, timeout: float = 40) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            call(base, "/api/health")
            return True
        except Exception:  # noqa: BLE001
            time.sleep(0.3)
    return False


def main() -> int:
    home = make_isolated_home("sb_v70c_wait_")
    port = free_port()
    proc = start_server(home, port)
    base = f"http://127.0.0.1:{port}"
    fails: list[str] = []

    def ok(name: str, cond: bool, detail: str = "") -> None:
        mark = "OK  " if cond else "FAIL"
        print(f"  [{mark}] {name}" + (f"  {detail}" if not cond and detail else ""))
        if not cond:
            fails.append(name)

    try:
        if not wait_up(base):
            print("服务没起来")
            return 1

        # 造 5 条素材：状态都是 extracting（模拟"5 个视频刚导入、正在转写"）
        db_path = home / "data" / "secondbrain.db"
        print(f"\n【造数据】{db_path}")
        import sqlite3

        # 服务启动是异步的：/api/health 通了不代表迁移跑完了。
        # 等 items 表出现（最多 20 秒）—— 直接插会 no such table。
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                probe = sqlite3.connect(str(db_path))
                probe.execute("SELECT 1 FROM items LIMIT 1")
                probe.close()
                break
            except sqlite3.Error:
                time.sleep(0.4)
        else:
            print("items 表一直没建出来")
            return 1

        conn = sqlite3.connect(str(db_path))
        ids = []
        for i in range(5):
            cur = conn.execute(
                "INSERT INTO items(source_url, platform, title, status, extractor) "
                "VALUES(?,?,?,?,?)",
                (f"file://waittest{i}", "local", f"测试视频 {i + 1}", "extracting", "media_asr"),
            )
            ids.append(int(cur.lastrowid))
        # 1 条 running，4 条 pending —— 正是 ASR 串行的真实样子
        for n, iid in enumerate(ids):
            conn.execute(
                "INSERT INTO jobs(item_id, kind, state, progress, message) VALUES(?,?,?,?,?)",
                (iid, "asr", "running" if n == 0 else "pending", 0.4 if n == 0 else 0.0, ""),
            )
        conn.commit()
        conn.close()

        # 等快照缓存过期（1.2 秒）
        time.sleep(1.6)
        d = call(base, "/api/workbench/status?limit=100")
        its = [i for i in d.get("items", []) if str(i.get("title", "")).startswith("测试视频")]

        print(f"\n【检查】拿到 {len(its)} 条测试条目")
        states = {}
        for i in its:
            states.setdefault(i["state"], []).append(i)

        ok("5 条都在", len(its) == 5, f"实际 {len(its)}")
        ok(
            "只有 1 条是「进行中」",
            len(states.get("run", [])) == 1,
            f"run={len(states.get('run', []))}（ASR 池只有 1 个 worker）",
        )
        ok(
            "其余 4 条是「等待」",
            len(states.get("wait", [])) == 4,
            f"wait={len(states.get('wait', []))}",
        )
        ok(
            "等待的条目文案说明在排队",
            all("等待" in i["stage"] or "排队" in i["stage"] for i in states.get("wait", [])),
            str([i["stage"] for i in states.get("wait", [])]),
        )
        ok(
            "等待的条目不显示已跑时长",
            all(i["elapsed_s"] is None for i in states.get("wait", [])),
        )

        # 状态页统计也要对上
        stats = d.get("stats", {})
        print(f"\n【统计】running={stats.get('running')} wait={stats.get('wait')}")
        ok("stats.running == 1", stats.get("running") == 1, str(stats))
        ok("stats.wait == 4", stats.get("wait") == 4, str(stats))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    if fails:
        print(f"✗ {len(fails)} 项失败：{fails}")
        return 1
    print("✓ 全部通过：1 个在转、4 个在排队")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
