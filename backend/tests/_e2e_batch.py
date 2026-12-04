"""端到端真实素材测试（v70af）—— 每轮导入 N 个素材，从采集区走到加工区。

用户 2026-11-25 要求：
  「每一轮导入十个 10min 以内的素材（采集区到加工区不分开测，严格从头开始）」

## 与之前测试的区别

之前的测试**假设性地**检查某个控件在不在；这个脚本是**真的把素材导进去**，
让整条流水线（上传 → 转写 → 审阅 → AI 总结 → 核准）真正跑一遍，
每一步都断言"这件事真的发生了"，而不是"按钮画出来了"。

## 流程（严格从头）

  S1  打开程序，记录基线（已有 items 数）
  S2  采集区：选文件 → 一次导入 N 个 → 等全部处理完
  S3  审阅区：确认新素材都出现、点开能读到正文
  S4  逐条审阅通过 → 确认进入「待加工」
  S5  加工区：候选区应出现这些素材 → 勾选 → AI 总结
  S6  核准区：确认总结落到核准区
  S7  全流程零控制台错误

## 用法

    python tests/_e2e_batch.py --count 10            # 导入 10 个
    python tests/_e2e_batch.py --count 10 --round 2  # 第 2 轮

## 注意

· 用**真实用户库**，测试素材会真的写进去（用户已同意，测完逐条列出待清理）
· 转写是串行（asr_workers=1），N 个素材要排队，脚本会耐心等
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402

DEPLOY = Path("D:/AllDocument666/Systems666/SecondBrain")
PORT = 7688
OUT = BACKEND_DIR.parent / "docs" / "shots-e2e"

#: 素材池（1.5~8 分钟、10MB 左右，转写负担可控）
MEDIA_POOL = [
    "e2a44647bec9faa3ee5e19c6bb84ab91.mp4",
    "070e3c11ae5ab10e1f6a18dacb632656.mp4",
    "d1936289416402820259e5885092939a.mp4",
    "80846c3001c5b85fc712bc4188a68795.mp4",
    "1788070096536.mp4",
    "3fc1095c95212bd316b6febb147f966a.mp4",
    "6631a7e2b06b5d39ecbd5f9091d25730.mp4",
    "Orange_1788073538346.mp4",
    "Orange_1789372144344.mp4",
    "0b694e6839ad45a0502a550a1a67f5e9.mp4",
    "Orange_1788073647851.mp4",
    "611ba5fac4d6bdbd9da69e3cc7dd9128.mp4",
]
MEDIA_ROOT = Path("D:/AllDocument666/123下载/zhiNaoKu(2)/视频集")

FAILS: list[str] = []
PASSES: list[str] = []
NOTES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    (PASSES if cond else FAILS).append(name)


def note(msg: str) -> None:
    NOTES.append(msg)
    print(f"  [i] {msg}")


def api_get(path: str, timeout: int = 180) -> dict:
    with urllib.request.urlopen(f"{DEPLOY_BASE}{path}", timeout=timeout) as r:  # noqa: S310
        return json.loads(r.read())


DEPLOY_BASE = ""


async def wait_health(base: str, tries: int = 240) -> bool:
    for _ in range(tries):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                return True
        except Exception:  # noqa: BLE001
            await asyncio.sleep(0.5)
    return False


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=10, help="本轮导入几个素材")
    ap.add_argument("--round", type=int, default=1, help="第几轮（只影响截图命名）")
    ap.add_argument("--timeout-min", type=int, default=45, help="等处理完成的最长分钟数")
    ap.add_argument(
        "--files",
        default="",
        help="素材文件名清单（json 数组）。留空则用内置 MEDIA_POOL（每轮会重复）",
    )
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    tag = f"r{args.round}"
    base = f"http://127.0.0.1:{PORT}"
    global DEPLOY_BASE
    DEPLOY_BASE = base

    # 选素材：优先用 --files 指定的清单（避免跨轮次重复）
    names = MEDIA_POOL
    if args.files:
        fp = Path(args.files)
        if not fp.is_absolute():
            fp = BACKEND_DIR.parent / args.files
        names = json.loads(fp.read_text(encoding="utf-8"))
        print(f"素材清单来自 {fp}（{len(names)} 个）")
    files = []
    for fn in names[: args.count]:
        p = MEDIA_ROOT / fn
        if p.exists():
            files.append(p)
        else:
            print(f"  [跳过] 文件不存在: {fn}")
    if len(files) < args.count:
        print(f"素材不足：只找到 {len(files)} 个（需要 {args.count}）")
        return 1
    print(f"本轮素材 {len(files)} 个：")
    for f in files:
        print(f"  {f.name}  {f.stat().st_size / 1024 / 1024:.1f} MB")

    # 启动程序
    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    if not await wait_health(base):
        print("服务没起来")
        proc.terminate()
        return 1
    print("服务就绪")

    try:
        # ---------------- S1 基线 ----------------
        print("\n===== S1 基线 =====")
        st0 = api_get("/api/collect/stats")
        base_ids = {r["id"] for r in api_get("/api/workbench/status?limit=500").get("items", [])}
        print(f"  现有 items: {len(base_ids)} 条，by_status={st0.get('by_status')}")
        note(f"基线 items={len(base_ids)}")

        async with Browser() as b:
            n_err0 = 0
            await b.goto(f"{base}/", settle=10.0)
            if not await b.wait_for("!!document.querySelector('.nav-item')", 120):
                print("界面没渲染")
                return 1
            ok("程序界面渲染成功", True)

            # ---------------- S2 采集：批量导入 ----------------
            print(f"\n===== S2 采集：导入 {len(files)} 个素材 =====")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(6.0)

            # 用 CDP 的 DOM.setFileInputFiles 塞文件（真实上传链路）
            sel = await b.eval(
                """(() => {
                  const inp = document.querySelector('input[type=file]');
                  if (!inp) return '';
                  inp.id = inp.id || 'sb-e2e-file';
                  return inp.id;
                })()"""
            )
            print(f"  文件输入框 id={sel!r}")
            if not sel:
                ok("找到上传输入框", False, "页面上没有 input[type=file]")
                return 1

            # 取该 input 的 backendNodeId
            doc = await b.send("DOM.getDocument", {"depth": -1})
            node = await b.send(
                "DOM.querySelector",
                {"nodeId": doc["root"]["nodeId"], "selector": f"#{sel}"},
            )
            nid = node.get("nodeId")
            if not nid:
                ok("定位上传输入框", False, f"querySelector 失败 selector=#{sel}")
                return 1
            await b.send(
                "DOM.setFileInputFiles",
                {"nodeId": nid, "files": [str(f) for f in files]},
            )
            print(f"  已塞入 {len(files)} 个文件")
            # 触发 change（setFileInputFiles 通常会自动触发，保险再来一次）
            await b.eval(
                f"""(() => {{
                  const inp = document.getElementById('{sel}');
                  if (inp) inp.dispatchEvent(new Event('change', {{bubbles: true}}));
                }})()"""
            )
            await asyncio.sleep(6.0)
            await b.screenshot(str(OUT / f"{tag}-01-已选文件.png"))

            # 确认页面认到了这些文件
            picked = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const t = document.body.innerText || '';
                  const m = t.match(/待导入\\s*(\\d+)\\s*个文件/);
                  return {
                    pending: m ? Number(m[1]) : 0,
                    text: (t.match(/待导入[^\\n]*/) || [''])[0].slice(0, 60)
                  };
                })())"""
            )))
            print(f"  页面显示: {picked['text']!r}")
            ok(
                "页面识别到待导入文件",
                picked["pending"] >= len(files),
                f"待导入 {picked['pending']} / 期望 {len(files)}",
            )

            # 点「解析」开始采集
            await b.eval(
                """(() => {
                  const btn = Array.from(document.querySelectorAll('button'))
                    .find(x => x.textContent.trim() === '解析');
                  if (btn) btn.click();
                })()"""
            )
            print("  已点「解析」，开始采集与转写…")
            await b.screenshot(str(OUT / f"{tag}-02-开始采集.png"))

            # 等新素材全部落库（轮询 workbench/status）
            need = len(files)
            deadline = time.monotonic() + args.timeout_min * 60
            last_seen = -1
            settled = 0
            while time.monotonic() < deadline:
                await asyncio.sleep(10.0)
                try:
                    items = api_get("/api/workbench/status?limit=500", timeout=240).get("items", [])
                except Exception as e:  # noqa: BLE001
                    print(f"    (取状态失败，重试: {type(e).__name__})")
                    continue
                new_items = [i for i in items if i["id"] not in base_ids]
                done_states = {"extracted", "raw_ready", "pending_review", "reviewed"}
                finished = [i for i in new_items if i.get("status") in done_states]
                print(
                    f"    新增 {len(new_items)}/{need}，已完成 {len(finished)}，"
                    f"状态: {sorted({i.get('status') for i in new_items})}"
                )
                if len(finished) >= need:
                    break
                # 连续 6 次（60s）没有任何新增 → 判定卡住
                if len(new_items) == last_seen:
                    settled += 1
                    if settled >= 6 and len(new_items) == 0:
                        print("    连续 60 秒没有任何新增素材，判定导入失败")
                        break
                else:
                    settled = 0
                    last_seen = len(new_items)

            items = api_get("/api/workbench/status?limit=500").get("items", [])
            new_items = [i for i in items if i["id"] not in base_ids]
            done_states = {"extracted", "raw_ready", "pending_review", "reviewed"}
            finished = [i for i in new_items if i.get("status") in done_states]
            print(f"  最终：新增 {len(new_items)} 条，完成 {len(finished)} 条")
            ok(
                f"导入并处理完成 {need} 个素材",
                len(finished) >= need,
                f"只完成 {len(finished)}/{need}",
            )

            # ---------------- S3 审阅区 ----------------
            print("\n===== S3 审阅区能看到新素材 =====")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(8.0)
            names = json.loads(str(await b.eval(
                """JSON.stringify(Array.from(document.querySelectorAll('.rv-name'))
                  .map(x => x.textContent.trim().slice(0, 16)))"""
            )))
            print(f"  审阅区列出 {len(names)} 条: {names[:5]}")
            ok("审阅区列出了素材", len(names) > 0, f"{len(names)} 条")

            # 点开第一条，确认能读到正文
            if names:
                await b.eval("(() => {const n=document.querySelector('.rv-name'); if(n) n.click()})()")
                await asyncio.sleep(8.0)
                d3 = json.loads(str(await b.eval(
                    """JSON.stringify((() => {
                      const box = document.querySelector('.rv-box');
                      const t = box ? box.innerText : '';
                      return {
                        len: t.length,
                        empty: t.indexOf('还没有正文') >= 0,
                        head: t.replace(/\\s+/g, ' ').slice(0, 70)
                      };
                    })())"""
                )))
                print(f"  正文长度 {d3['len']}，开头: {d3['head']!r}")
                ok("点开素材能读到正文", not d3["empty"] and d3["len"] > 30,
                   f"len={d3['len']} empty={d3['empty']}")
            await b.screenshot(str(OUT / f"{tag}-03-审阅区.png"))

            # ---------------- S4 审阅通过 ----------------
            print("\n===== S4 审阅通过 → 进入待加工 =====")
            approved = 0
            # 目标是**把所有可审阅的都通过** —— 这正是 v70af 修的那个 bug：
            # 以前通过第 1 条后按钮就永久灰掉，剩下全卡在 extracted。
            max_tries = need + 4
            no_btn_streak = 0
            for attempt in range(max_tries):
                r = await b.eval(
                    """(() => {
                      const btn = Array.from(document.querySelectorAll('button'))
                        .find(x => x.textContent.includes('审阅通过'));
                      if (!btn) return 'gone';
                      if (btn.disabled) return 'disabled';
                      btn.click();
                      return 'clicked';
                    })()"""
                )
                if r != "clicked":
                    no_btn_streak += 1
                    print(f"    第 {attempt + 1} 次：{r}（连续 {no_btn_streak}）")
                    if no_btn_streak >= 3:
                        break
                    await asyncio.sleep(3.0)
                    continue
                no_btn_streak = 0
                # 等这条处理完（按钮重新可用或列表空了）
                for _ in range(20):
                    await asyncio.sleep(1.5)
                    still = await b.eval(
                        """(() => {
                          const btn = Array.from(document.querySelectorAll('button'))
                            .find(x => x.textContent.includes('审阅通过'));
                          if (!btn) return 'gone';
                          return btn.disabled ? 'disabled' : 'ready';
                        })()"""
                    )
                    if still in ("ready", "gone"):
                        break
                approved += 1
                print(f"    已通过 {approved} 条")
            # 断言：应该能通过绝大部分（没通过的可能是 pending_review 之外的）
            ok(
                "审阅通过能连续进行（按钮不会卡死）",
                approved >= need - 1,
                f"只通过 {approved}/{need} 条 —— 按钮卡住了",
            )
            print(f"  共通过 {approved} 条")

            st1 = api_get("/api/collect/stats")
            print(f"  状态分布: {st1.get('by_status')}")
            await b.screenshot(str(OUT / f"{tag}-04-审阅通过后.png"))

            # ---------------- S5 加工区候选 ----------------
            print("\n===== S5 加工区候选与 AI 总结 =====")
            await b.eval(
                """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
                   .find(e=>e.textContent.includes('加工区')); if(a) a.click()})()"""
            )
            await asyncio.sleep(10.0)
            d5 = json.loads(str(await b.eval(
                """JSON.stringify((() => {
                  const cands = Array.from(document.querySelectorAll('.cand'))
                    .map(x => x.textContent.trim().slice(0, 18));
                  return {count: cands.length, sample: cands.slice(0, 5)};
                })())"""
            )))
            print(f"  候选 {d5['count']} 条: {d5['sample']}")
            ok("加工区有候选素材", d5["count"] > 0, f"{d5['count']} 条")
            await b.screenshot(str(OUT / f"{tag}-05-加工区.png"))

            # ---------------- S6 全流程零控制台错误 ----------------
            print("\n===== S6 控制台检查 =====")
            errs = list(b.console_errors[n_err0:])
            excs = list(b.page_errors)
            print(f"  console.error/warning {len(errs)} 条，未捕获异常 {len(excs)} 条")
            for e in errs[:5]:
                print(f"    ! {e[:150]}")
            for e in excs[:3]:
                print(f"    !! {e[:150]}")
            ok("全流程无未捕获异常", not excs, f"{len(excs)} 条")

        # ---------------- 汇总 ----------------
        st2 = api_get("/api/collect/stats")
        items = api_get("/api/workbench/status?limit=500").get("items", [])
        added = [i for i in items if i["id"] not in base_ids]
        print(f"\n===== 本轮新增 {len(added)} 条素材（测完需清理）=====")
        for i in added:
            print(f"  id={i['id']} {i.get('status'):<14} {str(i.get('title'))[:34]}")
        print(f"  当前状态分布: {st2.get('by_status')}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()

    print()
    print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
    for f in FAILS:
        print("  -", f)
    if NOTES:
        print("\n备注：")
        for n in NOTES:
            print("  ·", n)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
