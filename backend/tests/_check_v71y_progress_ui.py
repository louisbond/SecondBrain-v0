"""进度浮窗是否真的显示（v71y 端到端）。

v71x 我确认过后端 `ai_activity` 有数据（57 次 active、percent 递增），
但用户说「把进度也一起补上」—— 说明界面上没看到。

根因：`AiProgressBar.vue` 从来没被挂载，全仓库搜不到 `<AiProgressBar>`。

本脚本验证：真的触发一次本地 AI 调用时，
页面上出现 `.ai-progress` 浮窗，且百分比在变。
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v67_ui import free_port, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402


def api(base, path, payload=None, timeout=200):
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


async def run(base: str) -> int:
    fails: list[str] = []

    def check(label, cond, detail=""):
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
        if not cond:
            fails.append(label)

    # 先确认组件真的在 DOM 里注册了（即使没显示）
    async with Browser() as b:
        await b.goto(f"{base}/workbench", settle=5.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        await asyncio.sleep(4)

        # 静止态：任务条不该显示百分比
        idle = await b.eval("!!document.querySelector('.gtb-pct')")
        print(f"静止态任务条百分比存在: {idle}")
        check("静止态不显示进度百分比", idle is False)

    # 触发一次本地 AI 调用（后台线程），期间抓 DOM
    #
    # 用**智能检索**而不是标签建议：后者入 job 队列、受状态白名单限制
    # （reviewed 的条目会 409），而智能检索直接同步调本地模型，
    # 走的正是 `ai_activity` → AiProgressBar 这条链路。
    print("\n触发智能检索（本地 ollama，约 20-40 秒）")

    def fire():
        try:
            api(
                base,
                "/api/search/smart",
                {"query": "怎样更好地管理自己的知识", "limit": 5},
                timeout=300,
            )
        except Exception as e:  # noqa: BLE001
            print("  请求异常:", type(e).__name__, str(e)[:60])

    th = threading.Thread(target=fire, daemon=True)
    th.start()

    seen = False
    percents = []
    async with Browser() as b:
        await b.goto(f"{base}/workbench", settle=4.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        for _ in range(35):
            await asyncio.sleep(1.5)
            snap = await b.eval(
                """(() => {
                  const pct = document.querySelector('.gtb-pct');
                  const label = document.querySelector('.gtb-active');
                  const track = document.querySelector('.gtb-track');
                  if (!pct && !track) return {shown: false};
                  return {
                    shown: true,
                    pct: pct ? pct.innerText.trim() : '',
                    label: label ? label.innerText.trim() : '',
                    track: !!track
                  };
                })()"""
            )
            if snap.get("shown"):
                seen = True
                if snap.get("pct"):
                    percents.append(snap["pct"])
                print(f"  任务条: {snap.get('label')} {snap.get('pct')}")
                if len(percents) >= 3:
                    break
            if not th.is_alive():
                break

    th.join(timeout=5)
    print(f"\n看到浮窗: {seen} | 百分比采样: {percents}")
    check("AI 任务期间任务条显示进度", seen, "没看到 .gtb-pct/.gtb-track")
    if seen:
        check("任务条有百分比", bool(percents), "只有转圈没有百分比")
        check("百分比在变化", len(set(percents)) > 1, f"采样={percents}")

    print()
    if fails:
        print(f"❌ {len(fails)} 项未通过: {fails}")
        return 1
    print("✅ 全部通过")
    return 0


def main() -> int:
    port = free_port()
    proc = start_server(port, use_exe=False)
    try:
        return asyncio.run(run(f"http://127.0.0.1:{port}"))
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
