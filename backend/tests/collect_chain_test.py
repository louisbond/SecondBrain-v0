"""采集链路回归：解析 / 提交 / 状态 / 入库 / 重试 / 配图。

规则（v0.13）：
- 采集只负责拿到原文，**不触发任何大模型**；
- 原文就绪（extracted）进度必须是 100%，不能停在 45%；
- raw_ready 不再允许从采集区「重试」触发 AI。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, "tests")
from harness import IsolatedServer  # noqa: E402

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append((name, detail))
        print(f"  XX  {name}  {detail}")


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data,
                                 headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:  # noqa: BLE001
            return e.code, ""
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"


def main(base: str) -> int:
    print(f"采集链路 @ {base}\n" + "-" * 56)

    # 1) 解析：链接边界、只有标题的行不生成条目
    text = (
        "这个视频讲得不错 https://www.bilibili.com/video/BV1xx411c7mD 复制此链接\n"
        "另一条https://example.com/post/1\n"
        "只有标题没有链接的一行\n"
    )
    st, r = call(base, "POST", "/api/collect/parse", {"text": text})
    items = (r or {}).get("items", [])
    check("解析返回 2 条（标题行被跳过）", st == 200 and len(items) == 2, f"{st} {items}")
    if items:
        check("链接后中文未被吞进 URL",
              all(not i["url"].endswith(("复制此链接", "另一条")) for i in items),
              str([i["url"] for i in items]))

    # 2) 提交：去重与返回
    entries = [{"url": i["url"], "title": i.get("title"), "platform": i.get("platform")}
               for i in items]
    st, r = call(base, "POST", "/api/collect/submit", {"entries": entries})
    accepted = (r or {}).get("accepted", [])
    check("提交入队 2 条", st == 200 and len(accepted) == 2, f"{st} {r}")

    st, r2 = call(base, "POST", "/api/collect/submit", {"entries": entries})
    check("重复提交被判重", st == 200 and len((r2 or {}).get("duplicates", [])) == 2,
          f"{st} {r2}")

    # 3) 速记：原文就绪 → 进度 100%，且不产生 ai 任务
    st, r = call(base, "POST", "/api/collect/quick-note",
                 {"text": "第一段。\n第二段。\n第三段。", "title": "回归速记"})
    qid = (r or {}).get("id")
    check("速记落盘", st == 200 and qid, f"{st} {r}")

    time.sleep(0.6)
    st, snap = call(base, "GET", "/api/workbench/status?limit=50")
    row = next((i for i in (snap or {}).get("items", []) if i["id"] == qid), None)
    check("原文就绪状态为 extracted", bool(row) and row["status"] == "extracted",
          str(row and row["status"]))
    check("原文就绪进度为 100%", bool(row) and abs(row["progress"] - 1.0) < 1e-6,
          str(row and row["progress"]))
    check("原文就绪显示为完成态", bool(row) and row["state"] == "done",
          str(row and row["state"]))

    st, s2 = call(base, "GET", "/api/workbench/status?limit=50")
    ai_jobs = [i for i in (s2 or {}).get("items", [])
               if i["id"] == qid and (i.get("job") or {}).get("kind") == "ai"]
    check("采集完成不自动排 ai 任务", not ai_jobs, str(ai_jobs))

    # 4) 入库 → raw_ready；采集区不允许再「重试」触发 AI
    st, r = call(base, "POST", f"/api/items/{qid}/confirm-collect")
    check("素材入库 → raw_ready", st == 200 and (r or {}).get("item", {}).get("status") == "raw_ready",
          f"{st} {r}")
    st, r = call(base, "POST", f"/api/items/{qid}/retry")
    check("raw_ready 重试被拒绝（不再触发 AI）", st == 400, f"{st} {r}")

    # 5) 配图
    st, r = call(base, "POST", f"/api/workbench/items/{qid}/screenshots",
                 {"position": 1, "image_ref": "assets/x.png", "caption": "图注"})
    check("插入配图", st == 200 and (r or {}).get("ok"), f"{st} {r}")
    st, r = call(base, "DELETE", f"/api/workbench/items/{qid}/screenshots/0")
    check("移除配图", st == 200, f"{st} {r}")

    # 6) 加工区接口仍在（不属于采集链路）
    st, r = call(base, "POST", "/api/workbench/parse", {"item_id": qid, "min_chars": 300})
    check("加工区解析接口保留（非 404）", st == 200, f"{st} {r}")

    print("-" * 56)
    print(f"通过 {len(PASSED)}，失败 {len(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    with IsolatedServer() as srv:
        raise SystemExit(main(srv.base))
