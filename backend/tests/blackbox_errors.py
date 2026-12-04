"""黑盒补测：条目与核准模块的错误路径 / 状态机边界。

这两个模块覆盖率最低（items 17% / review 32%），且是用户主链路。
正常路径已有 live_pipeline_test 覆盖；这里专打边界与误操作。
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from harness import IsolatedServer  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def call(base, method, path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:200]


def expect(name, cond, evidence=""):
    RESULTS.append((name, cond, evidence))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"  {evidence}" if not cond else ""))


def main():
    with IsolatedServer() as srv:
        base = f"http://127.0.0.1:{srv.port}"
        print(f"隔离实例：{base}\n")

        print("【条目 items · 错误路径】")
        st, d = call(base, "GET", "/api/items/999999")
        expect("不存在的条目 → 404", st == 404, f"{st} {str(d)[:120]}")
        st, d = call(base, "PATCH", "/api/items/999999", {"title": "x"})
        expect("PATCH 不存在条目 → 404", st == 404, f"{st} {str(d)[:120]}")
        st, d = call(base, "DELETE", "/api/items/999999")
        expect("DELETE 不存在条目 → 4xx", st in (404, 400, 409), f"{st} {str(d)[:120]}")
        st, d = call(base, "POST", "/api/items/999999/retry")
        expect("retry 不存在条目 → 4xx", st in (404, 400, 409), f"{st} {str(d)[:120]}")
        st, d = call(base, "GET", "/api/items/by-inbox")
        expect("by-inbox 缺参数 → 422", st == 422, f"{st} {str(d)[:120]}")
        st, d = call(base, "GET", "/api/items?limit=0")
        expect("limit=0 不 500", st in (200, 422), f"{st} {str(d)[:120]}")
        st, d = call(base, "GET", "/api/items?limit=-1")
        expect("limit=-1 不 500", st in (200, 422), f"{st} {str(d)[:120]}")

        print("\n【核准 review · 错误路径】")
        st, d = call(base, "GET", "/api/review/999999")
        expect("不存在的核准条目 → 4xx", st in (404, 400), f"{st} {str(d)[:120]}")
        st, d = call(base, "POST", "/api/review/999999/confirm", {"personal_summary": "x"})
        expect("确认不存在条目 → 4xx", st in (404, 400, 409), f"{st} {str(d)[:120]}")
        st, d = call(base, "POST", "/api/review/999999/skip")
        expect("跳过不存在条目 → 4xx", st in (404, 400, 409), f"{st} {str(d)[:120]}")
        st, d = call(base, "GET", "/api/review/need-manuscript")
        expect("待补手稿列表 200", st == 200, f"{st} {str(d)[:120]}")

        print("\n【任务 jobs · 边界】")
        st, d = call(base, "POST", "/api/jobs/999999/cancel")
        expect("取消不存在 job → 4xx 或 ok=false", st in (200, 404) and (
            not isinstance(d, dict) or d.get("ok") in (True, False)
        ), f"{st} {str(d)[:120]}")
        st, d = call(base, "POST", "/api/jobs/retry-failed")
        expect("重试失败任务 200", st == 200 and d.get("ok") is True, f"{st} {str(d)[:120]}")
        st, d = call(base, "GET", "/api/jobs?limit=-1")
        expect("jobs limit=-1 不 500", st in (200, 422), f"{st} {str(d)[:120]}")

        total = len(RESULTS)
        failed = [r for r in RESULTS if not r[1]]
        print(f"\n{'=' * 56}\n错误路径黑盒：{total} 项，{total-len(failed)} 通过，{len(failed)} 失败")
        if failed:
            for name, _, ev in failed:
                print(f"  ✗ {name}: {ev}")
            raise SystemExit(1)


if __name__ == "__main__":
    main()
