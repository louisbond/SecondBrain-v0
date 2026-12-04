"""黑盒矩阵：逐模块走真实 HTTP，覆盖正常路径 / 错误路径 / 边界输入。

原则（系统化定位）：
- 起隔离实例，绝不碰用户库
- 不 mock 业务层：走的是浏览器点按钮时一模一样的链路
- 每条用例记录「输入 → 期望 → 实测」，失败时输出可复现的证据
- 错误路径重点看：422（参数校验）、404（资源不存在）、409（状态冲突）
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

RESULTS: list[tuple[str, str, bool, str]] = []


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, raw[:200]
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:200]


def expect(module: str, name: str, cond: bool, evidence: str = "") -> None:
    RESULTS.append((module, name, cond, evidence))
    mark = "✓" if cond else "✗"
    print(f"  {mark} [{module}] {name}" + (f"  {evidence}" if not cond else ""))


def main() -> None:
    with IsolatedServer() as srv:
        base = f"http://127.0.0.1:{srv.port}"
        print(f"隔离实例：{base}\n")

        # ========== ① 分区模块 ==========
        print("【分区 partitions】")
        st, d = call(base, "GET", "/api/partitions")
        expect("partitions", "列表与树 200", st == 200 and "tree" in d, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/partitions", {"name": "黑盒测试分区"})
        expect("partitions", "新建 200", st == 200, f"{st} {str(d)[:150]}")
        pid = None
        if isinstance(d, dict):
            pid = d.get("id") or d.get("partition", {}).get("id")
        expect("partitions", "返回新分区 id", bool(pid), str(d)[:150])
        if pid:
            st, d = call(base, "PUT", f"/api/partitions/{pid}", {"name": "黑盒改名"})
            expect("partitions", "改名 200", st == 200, f"{st} {str(d)[:150]}")
            st, d = call(base, "GET", f"/api/partitions/{pid}/subtree")
            expect("partitions", "子树 200", st == 200, f"{st} {str(d)[:150]}")
            st, d = call(base, "DELETE", f"/api/partitions/{pid}")
            expect("partitions", "删除 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/partitions", {"name": ""})
        expect("partitions", "空名称被业务层拒绝", st == 400, f"{st} {str(d)[:150]}")
        st, d = call(base, "PUT", "/api/partitions/999999", {"name": "x"})
        expect("partitions", "不存在 id 返回 404", st == 404, f"{st} {str(d)[:150]}")

        # ========== ② 标签模块 ==========
        print("\n【标签 tags】")
        st, d = call(base, "GET", "/api/tags")
        expect("tags", "词表 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/tags", {"name": "黑盒标签"})
        expect("tags", "新建 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/tags/rename", {"old": "黑盒标签", "new": "黑盒标签2"})
        expect("tags", "改名端点可达", st in (200, 400, 404, 422), f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/tags/merge", {"src": "黑盒标签2", "dst": "黑盒标签2"})
        expect("tags", "自合并被拒或安全返回", st in (200, 400, 422), f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/tags/%E4%B8%8D%E5%AD%98%E5%9C%A8/notes")
        expect("tags", "不存在标签的笔记列表不 500", st in (200, 404), f"{st} {str(d)[:150]}")

        # ========== ③ 笔记模块 ==========
        print("\n【笔记 notes】")
        st, d = call(base, "POST", "/api/notes", {
            "title": "黑盒笔记", "body": "正文内容", "partitions": ["黑盒测试分区"],
            "tags": ["黑盒标签"]
        })
        expect("notes", "新建 200", st == 200, f"{st} {str(d)[:150]}")
        note_path = d.get("note_path") if isinstance(d, dict) else None
        if note_path:
            from urllib.parse import quote
            q = quote(note_path, safe="")
            st, d = call(base, "GET", f"/api/notes/{q}")
            expect("notes", "读取 200", st == 200, f"{st} {str(d)[:150]}")
            st, d = call(base, "PUT", f"/api/notes/{q}", {"title": "黑盒笔记改名"})
            expect("notes", "更新 200", st == 200, f"{st} {str(d)[:150]}")
            st, d = call(base, "POST", f"/api/notes/{q}/archive")
            expect("notes", "归档 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/notes", {"title": ""})
        expect("notes", "空标题回落到未命名", st == 200 and d.get("title") == "未命名", f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/notes/backlinks")
        expect("notes", "反链缺参数返回 422 而非 500", st == 422, f"{st} {str(d)[:150]}")

        # ========== ④ 统计模块 ==========
        print("\n【统计 stats】")
        st, d = call(base, "GET", "/api/stats/overview")
        expect("stats", "概览 200", st == 200 and "window" in d and "cards" in d, f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/stats/overview?days=0")
        expect("stats", "days=0 被夹住或 422", st in (200, 422), f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/stats/layers")
        expect("stats", "分层 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/stats/charts")
        expect("stats", "图表 200", st == 200, f"{st} {str(d)[:150]}")

        # ========== ⑤ 模板模块 ==========
        print("\n【笔记模板 note-templates】")
        st, d = call(base, "GET", "/api/note-templates")
        expect("note_templates", "列表 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/note-templates", {"name": "黑盒模板", "body": "模板正文"})
        expect("note_templates", "新建 200", st == 200, f"{st} {str(d)[:150]}")
        tid = d.get("id") if isinstance(d, dict) else None
        if tid:
            st, d = call(base, "PUT", f"/api/note-templates/{tid}", {"name": "黑盒模板改"})
            expect("note_templates", "更新 200", st == 200, f"{st} {str(d)[:150]}")
            st, d = call(base, "DELETE", f"/api/note-templates/{tid}")
            expect("note_templates", "删除 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/note-templates", {"name": ""})
        expect("note_templates", "空名称被业务层拒绝", st == 400, f"{st} {str(d)[:150]}")

        # ========== ⑥ 检索模块 ==========
        print("\n【检索 search】")
        st, d = call(base, "POST", "/api/search", {"query": "黑盒", "limit": 5})
        expect("search", "查询 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "POST", "/api/search", {"query": ""})
        expect("search", "空查询不 500", st in (200, 400, 422), f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/workbench/graph?limit=10")
        expect("search", "全库图谱 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/search/vocabulary")
        expect("search", "词表 200", st == 200, f"{st} {str(d)[:150]}")

        # ========== ⑦ 回顾模块 ==========
        print("\n【回顾 recap】")
        st, d = call(base, "GET", "/api/recap/card")
        expect("recap", "卡片 200", st == 200, f"{st} {str(d)[:150]}")
        st, d = call(base, "GET", "/api/recap/reports")
        expect("recap", "报告列表 200", st == 200, f"{st} {str(d)[:150]}")

        # ========== ⑧ 设置模块（只读）==========
        print("\n【设置 settings · 只读】")
        for path in ("/api/settings", "/api/settings/providers", "/api/settings/ai-profiles",
                     "/api/settings/asr-models", "/api/settings/components", "/api/settings/autostart"):
            st, d = call(base, "GET", path)
            expect("settings", f"GET {path}", st == 200, f"{st} {str(d)[:120]}")

        # ========== 汇总 ==========
        total = len(RESULTS)
        failed = [r for r in RESULTS if not r[2]]
        print(f"\n{'=' * 60}\n黑盒矩阵：{total} 项，{total - len(failed)} 通过，{len(failed)} 失败")
        if failed:
            for module, name, _, evidence in failed:
                print(f"  ✗ [{module}] {name}: {evidence}")
            raise SystemExit(1)


if __name__ == "__main__":
    main()
