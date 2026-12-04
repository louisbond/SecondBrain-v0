"""验证：审阅区轮询在「切走再切回」之后仍然工作（v71r）。

## 要复现的 bug

1. 进采集区 → 轮询启动
2. 切到看板 → ReviewSection 卸载 → 轮询停
3. 切回采集区 → ReviewSection 重新挂载
4. **旧实现**：onMounted 绑在已销毁实例上，不会再执行 → 轮询永久停
   **新实现**：宿主自己的 onMounted 调 activate() → 轮询重启

## 判据

切回后观察 N 秒，`review-queue` 请求次数应 ≈ N/3（轮询间隔 3 秒）。
旧实现这里会是 0。

只读，不写数据。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v67_ui import free_port, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402


async def run(base: str) -> int:
    ok = True
    async with Browser() as b:
        await b.goto(f"{base}/workbench", settle=4.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        await asyncio.sleep(4)

        # 装上请求计数器
        await b.eval(
            """(() => {
              window.__rq = 0;
              const of = window.fetch;
              window.fetch = (...a) => {
                if (String(a[0]||'').includes('review-queue')) window.__rq++;
                return of.apply(window, a);
              };
              return 'ok';
            })()"""
        )

        # 1) 首次进入：确认轮询在跑
        await b.eval("window.__rq = 0")
        await asyncio.sleep(10)
        n1 = await b.eval("window.__rq")
        print(f"首次进入 10 秒: review-queue {n1} 次（期望 ~3）")
        if n1 < 2:
            print("  [FAIL] 首次进入轮询就没在跑")
            ok = False

        # 2) 切到看板（离开采集区）
        await b.eval(
            """(() => {
              const a = Array.from(document.querySelectorAll('.nav-item'))
                .find(e => e.textContent.includes('看板'));
              if (a) a.click();
              return a ? 'clicked' : 'not-found';
            })()"""
        )
        await asyncio.sleep(4)
        cur = await b.eval("location.pathname")
        print(f"切换后路径: {cur}")

        # 3) 切回采集区 —— 这是关键步骤
        await b.eval(
            """(() => {
              const a = Array.from(document.querySelectorAll('.nav-item'))
                .find(e => e.textContent.includes('采集区'));
              if (a) a.click();
              return a ? 'clicked' : 'not-found';
            })()"""
        )
        await asyncio.sleep(3)
        back = await b.eval("location.pathname")
        print(f"切回后路径: {back}")

        # 4) 观察切回后的轮询
        await b.eval("window.__rq = 0")
        await asyncio.sleep(10)
        n2 = await b.eval("window.__rq")
        print(f"切回后 10 秒: review-queue {n2} 次（期望 ~3，旧实现会是不足的）")
        if n2 < 2:
            print("  [FAIL] 切回后轮询没恢复 —— 正是用户在报的问题")
            ok = False

        # 5) 列表是否真的有内容
        has = await b.eval(
            """(() => {
              const t = (document.querySelector('.content')||{}).innerText || '';
              return t.includes('鸽子汤') || t.includes('爱情') || !t.includes('还没有待审阅');
            })()"""
        )
        print(f"列表有内容: {has}")
        if not has:
            print("  [FAIL] 列表为空")
            ok = False

    print("\n结果:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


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
