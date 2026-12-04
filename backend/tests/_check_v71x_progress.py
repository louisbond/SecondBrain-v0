"""本地链路的进度是否可见（v71x 端到端）。

用户：「只有创作走 API，其余走本地 ollama，时间长点没关系
（**但得让人看到进度**），但用不了就禁用吧」。

本脚本真的触发一次标签建议（走本地 ollama），
在等待期间反复查 `/api/workbench/progress`，确认：
1. 进度字段 `ai.active` 会变成 True
2. `ai.label` 能说明在干什么
3. `ai.elapsed_s` 在增长（说明是活着的，不是卡死）

不写数据（只请求标签建议，不落库）。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v67_ui import free_port, start_server  # noqa: E402


def api(base: str, path: str, payload=None, timeout=180):
    url = base + path
    if payload is None:
        req = urllib.request.Request(url)
    else:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def main() -> int:
    port = free_port()
    proc = start_server(port, use_exe=False)
    base = f"http://127.0.0.1:{port}"
    fails: list[str] = []
    try:
        time.sleep(3)

        # 找一个有正文的条目
        st = api(base, "/api/workbench/status?limit=50")
        items = [i for i in (st.get("items") or []) if (i.get("raw_length") or 0) > 200]
        if not items:
            print("跳过：库里没有足够长的素材（隔离库是空的）")
            return 0

        iid = items[0]["id"]
        print(f"用条目 id={iid}（{items[0].get('raw_length')} 字）触发标签建议")

        # 后台线程发请求（它会阻塞几十秒）
        import threading

        result: dict = {}

        def call():
            try:
                result["data"] = api(
                    base, f"/api/review/{iid}/suggest", {}, timeout=300
                )
            except Exception as e:  # noqa: BLE001
                result["error"] = f"{type(e).__name__}: {e}"

        th = threading.Thread(target=call, daemon=True)
        th.start()

        # 等待期间轮询 progress
        seen_active = False
        labels = set()
        elapsed_samples = []
        for _ in range(40):
            time.sleep(1)
            try:
                p = api(base, "/api/workbench/progress", timeout=10)
            except Exception:
                continue
            ai = p.get("ai") or {}
            if ai.get("active"):
                seen_active = True
                if ai.get("label"):
                    labels.add(str(ai["label"]))
                if ai.get("elapsed_s") is not None:
                    elapsed_samples.append(float(ai["elapsed_s"]))
            if not th.is_alive():
                break

        th.join(timeout=5)

        print(f"\n看到进度 active: {seen_active}")
        print(f"进度文案: {sorted(labels)}")
        print(f"elapsed 采样: {elapsed_samples[:6]}{' …' if len(elapsed_samples) > 6 else ''}")
        print(f"请求结果: {'成功' if 'data' in result else result.get('error', '?')}")

        if not seen_active:
            fails.append("本地 AI 调用期间 progress 没有 active —— 用户看不到进度")
        if seen_active and not labels:
            fails.append("进度没有 label —— 用户只看到转圈不知道在干什么")
        if len(elapsed_samples) >= 2 and max(elapsed_samples) <= min(elapsed_samples):
            fails.append("elapsed 没增长 —— 计时器没在跑")

    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    if fails:
        print(f"❌ {len(fails)} 项未通过:")
        for f in fails:
            print("   -", f)
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
