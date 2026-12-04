"""审阅区 / 核准区职责分离的端到端验证（v71u）。

用户：「你全放审阅区，那核准区是干什么用的，你能不能弄清各部分的职责在更改啊」

验证两件事：
1. 采集区审阅**只列**还没入 A 层的（extracted / extract_failed）
2. 加工区核准**只列**已在 A 层的（pending_review / ai_failed）
3. 两个列表**没有交集**（同一条素材不能同时出现在两边）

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
    fails: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
        if not cond:
            fails.append(label)

    async with Browser() as b:
        # ---- 采集区审阅 ----
        await b.goto(f"{base}/workbench", settle=5.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        await asyncio.sleep(6)

        review = await b.eval(
            """(() => {
              // 文件名胶囊：审阅区 .rv-name / .name-chip 之类，
              // 用更稳的办法 —— 取审阅区标题下方所有可点击的名字按钮
              const card = Array.from(document.querySelectorAll('.card-title'))
                .find(x => (x.innerText || '').includes('审阅'));
              if (!card) return {ok: false, names: [], badge: ''};
              const badge = (card.querySelector('.badge') || {}).innerText || '';
              // 名字胶囊在 card 之后的兄弟容器里，用整块 innerText 兜底
              const sec = card.closest('.card') || card.parentElement;
              const btns = Array.from(sec.querySelectorAll('button'))
                .map(x => (x.innerText || '').trim())
                .filter(t => t && t.length > 2 && !/审阅通过|删除|刷新|详情|编辑|重命名|多选|全选/.test(t));
              return {ok: true, names: btns, badge: badge.replace(/\\s+/g, ' ')};
            })()"""
        )
        print(f"\n[1] 审阅区徽标: {review.get('badge')!r}")
        print(f"    审阅区条目: {review.get('names')}")

        # ---- 加工区核准 ----
        await b.goto(f"{base}/process", settle=5.0)
        await asyncio.sleep(6)

        approve = await b.eval(
            """(() => {
              const card = Array.from(document.querySelectorAll('.card-title'))
                .find(x => (x.innerText || '').includes('核准'));
              if (!card) return {ok: false, names: []};
              const sec = card.closest('.card') || card.parentElement;
              const btns = Array.from(sec.querySelectorAll('button'))
                .map(x => (x.innerText || '').trim())
                .filter(t => t && t.length > 2 && !/重命名|多选|重新分析|发送到原创区|删除|详情|编辑|核准入库/.test(t));
              return {ok: true, names: btns};
            })()"""
        )
        print(f"[2] 核准区条目: {approve.get('names')}")

        rn = set(review.get("names") or [])
        an = set(approve.get("names") or [])
        overlap = rn & an
        print(f"[3] 交集: {overlap or '（无）'}")
        check("两个区域无交集", not overlap, f"重叠={sorted(overlap)}")

        # ---- 直接用接口核状态（比 DOM 更可靠）----
        api = await b.eval(
            """(async () => {
              const [rq, pd] = await Promise.all([
                fetch('/api/workbench/review-queue?limit=200').then(r => r.json()),
                fetch('/api/review/pending?limit=200').then(r => r.json())
              ]);
              const rs = (rq.items || []).map(i => i.status);
              const as = [
                ...(pd.items || []).map(i => i.status),
                ...(pd.manual || []).map(i => i.status),
                ...(pd.ai_failed || []).map(i => i.status)
              ];
              return {reviewStatuses: rs, approveStatuses: as};
            })()"""
        )
        rs = set(api.get("reviewStatuses") or [])
        as_ = set(api.get("approveStatuses") or [])
        print(f"[4] 接口 review-queue 里出现的状态: {sorted(rs)}")
        print(f"    接口 review/pending 里出现的状态: {sorted(as_)}")
        check(
            "审阅区只含未入A层状态",
            rs <= {"extracted", "extract_failed"},
            f"越界={sorted(rs - {'extracted', 'extract_failed'})}",
        )
        check(
            "核准区只含已入A层状态",
            as_ <= {"pending_review", "ai_failed"},
            f"越界={sorted(as_ - {'pending_review', 'ai_failed'})}",
        )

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
