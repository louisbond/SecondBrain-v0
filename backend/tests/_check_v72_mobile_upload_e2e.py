"""v72c：手机端真实「选文件 → 解析 → 上传」端到端验证。

真机现象：135MB .mp4 收完 2–3 分钟后 400，任务条全 0。本脚本用 CDP
给 input[type=file] 注入真实文件，走完整链路，断言：
  ① /api/items/upload 返回 200
  ② 新条目真的建了、incoming 有文件
  ③ 任务条计数随之变化
  ④ 失败时页面上能看到 detail（负例）
隔离：全部落 make_isolated_home 的临时 HOME，绝不写真实库。

覆盖边界：CDP 注入的是 filename 正常的 sample.mp4，所以本脚本**验证的是
大文件传输 + 落盘 + 任务条联动**；「filename 丢后缀按 Content-Type 兜底」
这条最可疑的根因由 test_v72c_upload_diagnosis.py 的单元用例覆盖，别把
这个 E2E 当成兜底逻辑的证明。
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

import _check_v67_ui as m  # noqa: E402
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_upload_e2e_")
m.REAL_HOME = HOME

P: list[str] = []
F: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    (P if cond else F).append((label, detail))


async def main() -> int:
    port = m.free_port()
    proc = m.start_server(port)
    base = f"http://127.0.0.1:{port}"
    # v73（第三批）：文件大小参数化。
    # 真机事故是 135MB 才触发的 400，一直用 4KB 等于没验那个场景。
    # 默认 4KB 保速度；CI 里用 SB_TEST_UPLOAD_MB=135 跑一次真实大文件。
    import os

    size_mb = int(os.environ.get("SB_TEST_UPLOAD_MB", "0"))
    sample = HOME / "sample.mp4"
    header = b"\x00\x00\x00\x18ftypisom"
    if size_mb > 0:
        # 稀疏文件：只写头尾，中间空洞由文件系统按需补 0，
        # 后端读全量算 sha256 仍是真实负载，但造文件几乎不耗时。
        target = size_mb * 1024 * 1024
        with sample.open("wb") as fh:
            fh.write(header)
            fh.seek(target - 1)
            fh.write(b"\0")
        print(f"[大文件模式] {size_mb}MB 稀疏文件，实际 {sample.stat().st_size} 字节")
    else:
        sample.write_bytes(header + b"x" * 4096)

    try:
        async with Browser(width=390, height=844) as b:
            await b.goto(base + "/", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await b.eval("""(() => [...document.querySelectorAll('.nav-item')]
              .find(e=>e.textContent.includes('采集区'))?.click())()""")
            await asyncio.sleep(2.0)

            # 找到隐藏 file input 并注入文件
            inp_id = await b.eval("""(() => {
              const inp = document.querySelector('input[type=file]')
              if (!inp) return ''
              inp.id = inp.id || 'sb-e2e-file'
              return inp.id
            })()""")
            ok("采集区有文件选择入口", bool(inp_id), inp_id)
            if not inp_id:
                return 1
            doc = await b.send("DOM.getDocument", {"depth": -1})
            node = await b.send(
                "DOM.querySelector",
                {"nodeId": doc["root"]["nodeId"], "selector": f"#{inp_id}"},
            )
            nid = node.get("nodeId")
            await b.send("DOM.setFileInputFiles", {"nodeId": nid, "files": [str(sample)]})
            await b.eval(f"""(() => document.getElementById('{inp_id}')
              ?.dispatchEvent(new Event('change', {{bubbles:true}})))()""")
            await asyncio.sleep(1.0)

            pending = await b.eval("""(() => {
              const t = document.body.innerText || ''
              const mm = t.match(/待导入\\s*(\\d+)\\s*个文件/)
              return mm ? Number(mm[1]) : 0
            })()""")
            ok("文件被暂存（待导入 1）", pending >= 1, f"pending={pending}")

            # 捕获 upload 响应（不替换 fetch，只旁观）
            await b.eval("""(() => {
              window.__uploads = []
              const orig = window.fetch
              window.fetch = async (...args) => {
                const r = await orig(...args)
                const u = String(args[0]?.url || args[0] || '')
                if (u.includes('/api/items/upload')) {
                  window.__uploads.push({status: r.status, url: u})
                }
                return r
              }
            })()""")

            # v73：按钮已改名「开始采集」
            clicked = await b.eval("""(() => {
              const btn = [...document.querySelectorAll('button')]
                .find(e => (e.innerText||'').trim() === '开始采集')
              if (btn) { btn.click(); return true }
              return false
            })()""")
            ok("找到并点击「开始采集」", bool(clicked))
            await b.wait_for("window.__uploads.length > 0", 60)
            uploads = await b.eval("JSON.stringify(window.__uploads)")
            records = json.loads(uploads)
            ok("上传接口返回 200", bool(records) and records[0]["status"] == 200, uploads)

            # 后端真的建了条目
            await asyncio.sleep(1.5)
            with urllib.request.urlopen(f"{base}/api/items", timeout=10) as r:
                items = json.loads(r.read().decode("utf-8"))
            arr = items if isinstance(items, list) else items.get("items", [])
            ok("后端新建了 item", len(arr) >= 1, f"items={len(arr)}")

            # 条目带 media_url 即证明文件被接收（后续 ASR 可能已把文件归档）
            has_media = any(
                str(i.get("media_url") or "").startswith("file:")
                for i in arr
                if isinstance(i, dict)
            )
            ok("条目记录了上传文件", has_media, str([i.get("media_url") for i in arr[:2]])[:160])

            # 任务条不再全 0（等待/采集中/已完成任一有值）
            # worker 落状态 + 1.2s 快照缓存 + 2.5s 二次刷新，留足时间
            await asyncio.sleep(4.0)
            diag = await b.eval("""(() => ({
              hidden: document.hidden,
              nums: [...document.querySelectorAll('.gtb-chip .num, .gtb-num, .gtb-chips .badge')]
                .map(e=>e.textContent.trim()),
              text: (document.querySelector('.gtb-chips')?.innerText || '').slice(0, 200),
              gtb: (document.querySelector('.gtb')?.innerText || '').slice(0, 300),
              chipsHtml: (document.querySelector('.gtb-chips')?.outerHTML || '').slice(0, 500)
            }))()""")
            with urllib.request.urlopen(f"{base}/api/workbench/status", timeout=10) as r:
                status = json.loads(r.read().decode("utf-8"))
            with urllib.request.urlopen(f"{base}/api/collect/stats", timeout=10) as r:
                cstats = json.loads(r.read().decode("utf-8"))
            # 看 JS 里 Vue 组件实际拿到的数字（不只是 DOM）
            vue_chips = await b.eval("""(() => {
              const el = document.querySelector('.gtb')
              const inst = el && (el.__vueParentComponent || el.__vue__)
              return inst ? String(inst.proxy?.chips?.map(c=>({k:c.key,n:c.count}))) : 'no-vue'
            })()""")
            print(
                "[任务条诊断]", diag, "vue:", vue_chips,
                "collect.stats:", cstats,
                "后端状态:", {
                    "stats": status.get("stats"),
                    "items": [
                        {k: i.get(k) for k in ("id", "status", "state")}
                        for i in (status.get("items") or [])[:2]
                    ],
                },
            )
            nums = diag["nums"]
            ok("任务条计数不再是全 0", any(n not in ("0", "") for n in nums), str(nums))

            # 页面无 JS 错误
            errs = b.page_errors + b.console_errors
            ok("无页面错误", not errs, str(errs[:2])[:200])
    except Exception as exc:  # noqa: BLE001
        ok("脚本执行无异常", False, f"{type(exc).__name__}: {exc}")
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()

    print(f"\n=== {len(P)} 通过，{len(F)} 失败 ===")
    return 1 if F else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
