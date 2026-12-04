"""批次 2 界面实测：普通搜索的语义召回在真实页面上真的看得见（v70av）。

## 这个脚本验的三件事

1. 后端确实走了融合（`diag.vector_used = true`，不是静默降级）；
2. 语义召回的条目在列表里带「语义」标记 —— 用户才不会疑惑
   "我搜的词它正文里根本没有，为什么排第一"；
3. 页面无报错 toast（改过 `.vue` 就必须查，别让白屏混过去）。

自包含：自己起隔离服务 → CDP → 收尾。后台进程在会话结束会被清理，
所以不能指望"先起服务再连端口"。

用法：
    ../.venv/Scripts/python.exe tests/_check_v70av_search_ui.py
    SB_USE_EXE=1 ... # 验打包产物
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

import _check_v67_ui as U  # noqa: E402
from _check_v67_ui import start_server  # noqa: E402
from _check_v70_flow_ui import free_port, link_models  # noqa: E402
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402

#: 字面与目标笔记无重叠的语义查询（§9.1 实测关键词找错的那条）
QUERY = "餐厅生意不好怎么办"


def seed(home: Path) -> dict:
    """往隔离库里造一批笔记，其中一条讲"翻台"。

    为什么要自己在库里造：隔离库是空的，空库上向量召回**永远不会触发**
    （`_allowed_paths` 为空 → 直接返回），测出来会是"通过"的假绿。
    """
    import os

    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    for mod in [m for m in sys.modules if m.startswith("app.")]:
        del sys.modules[mod]

    from app.core.config import get_config

    get_config()  # 触发 store 按新的 env 重新加载

    from app.services.embedding_service import get_embedding_service
    from app.services.notes_service import get_notes_service

    notes = get_notes_service()
    samples = [
        (
            # **标题与正文都不能含查询词**（餐厅/生意/不好/怎么…）：
            # 含了就会被 BM25 命中，验到的就不是语义召回而是关键词命中。
            # 第一版标题写「餐厅翻台检查记录」，「餐厅」直接被 FTS 匹配上，
            # 用例看着"通过"实则什么都没验。
            "后厨巡店问题记录",
            "老板巡店做翻台检查，发现油炸类菜品油温偏低、炸制时间不够，"
            "辣皮子没出香味；摆盘方向整体反了；上菜动线交叉，服务员来回折返。"
            "这三类系统性问题导致客单价上不去、翻台率偏低。",
        ),
        (
            "团队管理的工资档位",
            "三位内向员工，按市场行情拆工资档位，用明确考核换心服口服。",
        ),
        (
            "恋爱关系里的独立性",
            "伟大爱情是独立平等、并肩分担，不是攀附依附。",
        ),
    ]
    for title, body in samples:
        notes.create_note(title=title, body=body, tags=[])

    # 建向量（真实 ONNX 模型；软链接已把模型目录指到真实模型）
    svc = get_embedding_service()
    backend = svc.backend
    built = 0
    for row in notes.db.query("SELECT note_path FROM notes"):
        if svc.embed_note(str(row["note_path"])):
            built += 1
    return {"backend": backend, "notes": len(samples), "vectors": built}


async def probe(base: str) -> int:
    fails: list[str] = []

    def ok(name: str, cond: bool, detail: str = "") -> None:
        print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
        if not cond:
            fails.append(name)

    async with Browser() as b:
        # **/ 会被重定向到 /workbench**（采集区是默认落点），
        # 直接访问 `/` 拿到的是采集区，搜索框根本不在那儿 ——
        # 先到 home 路由再操作，否则选择器必然 no-input（实测踩过）。
        await b.goto(f"{base}/#/", settle=3.0)
        await b.goto(f"{base}/", settle=5.0)
        await b.eval(
            """(() => {
              history.replaceState(null, '', '/');
              window.dispatchEvent(new PopStateEvent('popstate'));
              return 1;
            })()"""
        )
        await asyncio.sleep(2.5)
        await b.wait_for("!!document.querySelector('.home-search')", 40)

        # 走真实交互：填搜索框 → 点执行
        done = await b.eval(
            f"""(() => {{
              const inp = document.querySelector('.home-search input[type="text"]');
              if (!inp) return 'no-input';
              inp.focus();
              inp.value = {json.dumps(QUERY)};
              inp.dispatchEvent(new Event('input', {{bubbles: true}}));
              const btns = Array.from(document.querySelectorAll('.home-search button'));
              const run = btns.find(x => x.textContent.trim() === '执行');
              if (!run) return 'no-button';
              run.click();
              return 'ok';
            }})()"""
        )
        ok("搜索框与执行按钮可用", done == "ok", str(done))

        # 等结果渲染
        await b.wait_for("document.querySelectorAll('.sr-row').length > 0", 40)

        raw = await b.eval(
            """JSON.stringify({
              rows: Array.from(document.querySelectorAll('.sr-row')).map(r => ({
                text: r.innerText.replace(/\\n/g, ' | '),
                sem: !!r.querySelector('.sr-sem')
              })),
              toast: Array.from(document.querySelectorAll('.toast')).map(t => t.textContent.trim()),
              meta: (document.querySelector('.mono') || {}).innerText || ''
            })"""
        )
        d = json.loads(str(raw))
        rows = d["rows"]
        ok("结果列表非空", len(rows) > 0, f"{len(rows)} 条")
        ok(
            "有一条标了「语义」（关键词零重叠、靠向量召回）",
            any(r["sem"] for r in rows),
            str([r["text"][:60] for r in rows if r["sem"]]),
        )
        ok(
            "翻台那条排在最前（纯 BM25 会选错）",
            rows and "翻台" in rows[0]["text"],
            rows[0]["text"][:70] if rows else "",
        )
        bad = [t for t in d["toast"] if "出错" in t or "失败" in t or "Error" in t]
        ok("页面无报错 toast", not bad, str(bad))
        print(f"  首行：{rows[0]['text'][:100] if rows else '—'}")

        # 截图留证（docs/shots-v70av/）
        shot_dir = BACKEND.parent / "docs" / "shots-v70av"
        shot_dir.mkdir(parents=True, exist_ok=True)
        shot = shot_dir / "search-semantic.png"
        await b.screenshot(str(shot))
        print(f"  截图：{shot}")

    return 1 if fails else 0


def main() -> int:
    home = make_isolated_home("sb_v70av_ui_")
    print(f"隔离目录：{home}")
    linked = link_models(home)
    print(f"模型软链接：{'OK' if linked else '未建立（会用 hash 向量，语义召回不可用）'}")

    info = seed(home)
    print(f"造数据：{info['notes']} 篇 / 向量 {info['vectors']} 条 / backend={info['backend']}")
    if info["backend"] not in ("onnx", "sentence-transformers", "transformers"):
        print("!! embedding 走了 hash 降级 → 语义召回不会生效，本脚本结论无效")
        return 2
    if info["vectors"] < info["notes"]:
        print(f"!! 向量只建成 {info['vectors']}/{info['notes']} 条")

    port = free_port()
    # `start_server` 把 home 写死在模块常量里（它最早是给"验真实库"用的），
    # 要用隔离目录就必须改模块常量 —— 直接传参不影响它。
    U.REAL_HOME = home
    proc = start_server(port)
    base = f"http://127.0.0.1:{port}"
    try:
        print("\n【界面验证】")
        rc = asyncio.run(probe(base))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()

    print("\n" + ("✓ 全部通过" if rc == 0 else "✗ 有失败项"))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
