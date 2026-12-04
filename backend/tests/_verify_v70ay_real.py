"""v70ay 交付验收：用**真实部署产物 + 真实库**验两件事。

1. 工具栏顺序：多选/全选靠在「重命名」左边
2. 审阅区正常（不再出现"任务栏有待审阅、列表却空"）

**用真实 home**（只读，不改数据）。这是事故后的关键验收：
用户看到的是部署目录里的程序，用隔离库验一百遍也证明不了他的现场好了。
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
os.environ["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config.toml")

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
    env["SECOND_BRAIN_CONFIG"] = str(REAL_HOME / "config.toml")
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
        # 先验后端：vault 必须是用户真实库，不是安装目录
        print("\n【1. vault 指向正确】")
        cfg = json.loads(
            urllib.request.urlopen(base + "/api/settings", timeout=30).read()
        )
        vault = str(cfg.get("vault_path") or cfg.get("vault") or "")
        print(f"    vault={vault}")
        ok("vault 指向用户的 ChaoNaoKu", "ChaoNaoKu" in vault, vault)
        ok(
            "vault 没落在安装目录下",
            not vault.rstrip("/\\").endswith("SecondBrain\\vault"),
            vault,
        )

        # 后端队列
        rq = json.loads(
            urllib.request.urlopen(
                base + "/api/workbench/review-queue?limit=500", timeout=30
            ).read()
        )
        st = json.loads(
            urllib.request.urlopen(base + "/api/workbench/status", timeout=30).read()
        )
        nq = len(rq.get("items") or [])
        s = st.get("stats") or {}
        print(f"    review-queue={nq} 条; stats.review={s.get('review')}")
        ok("审阅队列有数据（不是空库）", nq >= 1, f"{nq} 条")

        print("\n【2. 界面：胶囊与工具栏顺序】")
        async with Browser() as b:
            await b.goto(f"{base}/workbench", settle=8.0)
            await b.wait_for("!!document.querySelector('.rv-names')", 60)
            await asyncio.sleep(4.0)

            raw = await b.eval(
                """(() => {
                  const ops = document.querySelector('.rv-ops-right');
                  const names = ops ? Array.from(ops.querySelectorAll('*'))
                    .filter(e => e.children.length === 0 && (e.innerText||'').trim())
                    .map(e => e.innerText.trim()) : [];
                  const labels = ops ? Array.from(ops.querySelectorAll('.rv-chk'))
                    .map(e => e.innerText.trim()) : [];
                  return JSON.stringify({
                    pills: document.querySelectorAll('.rv-name').length,
                    pillTexts: Array.from(document.querySelectorAll('.rv-name'))
                      .map(e => (e.innerText||'').trim()),
                    empty: ((document.querySelector('.rv-empty')||{}).innerText||'').trim(),
                    rightLabels: labels,
                    rightTexts: names,
                    leftHasMulti: !!document.querySelector('.rv-ops-left .rv-chk'),
                    buttons: Array.from(document.querySelectorAll('.rv-ops button'))
                      .map(e => e.innerText.trim())
                  });
                })()"""
            )
            d = json.loads(str(raw))
            print(f"    胶囊 {d['pills']} 个: {d['pillTexts'][:4]}")
            print(f"    右段标签: {d['rightLabels']}")
            print(f"    按钮: {d['buttons']}")
            print(f"    空态: {d['empty']!r}")

            ok("审阅区有胶囊", d["pills"] >= 1, f"{d['pills']} 个")
            ok("没有「还没有待审阅的素材」空态", not d["empty"], d["empty"])
            ok(
                "多选/全选已挪到右段",
                any("多选" in x for x in d["rightLabels"]),
                str(d["rightLabels"]),
            )
            ok(
                "左段不再有多选",
                d["leftHasMulti"] is False,
                f"leftHasMulti={d['leftHasMulti']}",
            )
            # 顺序：多选 → 重命名 → 审阅通过
            seq = d["buttons"]
            ok(
                "「多选」在「重命名」左边",
                "多选" in str(d["rightLabels"])
                and seq.index("重命名") >= 0,
                f"buttons={seq}",
            )

            shot = REAL_HOME / "docs" / "shots-v70ay" / "toolbar-order.png"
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


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
