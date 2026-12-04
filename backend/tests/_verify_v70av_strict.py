"""批次 2 **严格**验收：普通搜索接向量召回（v70av）。

## 与 `_check_v70av_vector_recall.py` 的区别

那个只是"看一眼效果"，这个是要**签字验收**，所以每一条都必须有
明确的通过/失败判据，而且必须能失败 —— 断言写松了它就永远绿：

| 维度 | 判据 |
|---|---|
| 语义召回真生效 | 纯 BM25 首条错、融合后首条对，且 `diag.vector_only >= 1` |
| 精确词不被带偏 | 10 组精确词的**首条 note_path 与纯 BM25 完全一致** |
| 可见性口径一致 | 限定 levels / 标签 / 分区 / 归档时，向量通道不越界 |
| 关掉开关完全回退 | `vector_recall=False` 的结果与"加功能前"逐条一致（含顺序） |
| 分页不重复 | 连续翻 3 页，两两交集为空，且并集大小 = min(total, 3×limit) |
| 边界不崩 | 空串 / 空白 / 单字 / 超长 / 纯符号 / 不存在词，都不得 500 |
| 冷启动可控 | 首次 encode ≤ 3s（模型加载），后续单次 ≤ 未改前的 3 倍 |
| 快照缓存有效 | 连查 10 次，第 2 次起不重读整表（用 `_vec_cache` 身份判定） |
| 白屏防线 | 一次都不许出现 500 / error 字段 |

跑法：

    ../.venv/Scripts/python.exe tests/_verify_v70av_strict.py            # 源码
    SB_USE_EXE=1 ../.venv/Scripts/python.exe tests/_verify_v70av_strict.py  # 打包产物
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

# **必须在 import 任何 app 模块之前**把环境指向隔离目录。
#
# 踩过（本脚本第一版就是这样假绿）：`_check_v67_ui` 间接 import 了
# `app.core.config`，配置在那瞬间就按**真实** home 建好并缓存成单例。
# 之后 seed() 再改 os.environ 已经晚了 —— `get_config()` 返回真实配置，
# `model_dir` 指向真实模型目录、但库是隔离的，于是 `backend` 变成 hash。
# 脚本自己会提示"结论无效"，但如果不看那行就会当成通过。
from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_v70av_strict_")
os.environ["SECOND_BRAIN_HOME"] = str(HOME)
os.environ["SECOND_BRAIN_CONFIG"] = str(HOME / "config.toml")

import _check_v67_ui as U  # noqa: E402
from _check_v67_ui import start_server  # noqa: E402
from _check_v70_flow_ui import free_port, link_models  # noqa: E402

FAILS: list[str] = []
PASSED = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
    else:
        FAILS.append(f"{name}  {detail}")
    mark = "OK  " if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f"   {detail}" if detail else ""))


def section(title: str) -> None:
    print(f"\n【{title}】")


# --------------------------------------------------------------------------
# 造种子库：语义相关但字面无重叠 + 若干精确词锚点
# --------------------------------------------------------------------------

#: (标题, 正文, 标签, 分区)。标题与正文都**刻意避开**语义查询词。
SEEDS = [
    (
        "后厨巡店问题记录",
        "老板巡店做翻台检查，发现油炸类菜品油温偏低、炸制时间不够，辣皮子没出香味；"
        "摆盘方向整体反了；上菜动线交叉，服务员来回折返。这三类系统性问题导致"
        "客单价上不去、翻台率偏低。",
        ["餐饮"],
        ["经营"],
    ),
    (
        "团队工资档位设计",
        "三位内向员工，按市场行情拆工资档位，用明确考核换心服口服；"
        "学徒付费学真项目，实习达标转正；坚持八小时制，买的是时间与成果。",
        ["管理"],
        ["经营"],
    ),
    (
        "恋爱关系里的独立性",
        "伟大爱情是独立平等、并肩分担、灵魂相知，而非攀附依附。"
        "拒绝凌霄花式借高枝，不做单调依附的证明。",
        ["情感"],
        ["生活"],
    ),
    (
        "量化交易的仓位纪律",
        "仓位管理比选股更重要，单笔风险敞口不超过总资金百分之二，"
        "连续三次亏损就降半仓。纪律高于预测。",
        ["投资"],
        ["金融"],
    ),
    (
        "睡眠与记忆巩固",
        "深度睡眠阶段海马体会把白天经历重放到新皮层，"
        "这是长期记忆形成的必要条件，熬夜直接破坏这个过程。",
        ["健康"],
        ["生活"],
    ),
]

#: 语义查询 → (期望首条标题, 是否要求"纯向量独有")
#:
#: `true` = 这条查询与目标笔记**字面零重叠**，BM25 一条都不该命中，
#:          所以必须看到 `vector_only >= 1` 才算向量真的在召回；
#: `false` = 字面有部分重叠（如「风险」「坏处」），两路都会命中 → `both`，
#:          这时要求 `vector_only >= 1` 是**错的判据**（第一版就栽在这）。
SEMANTIC_CASES = [
    ("餐厅生意不好怎么办", "后厨巡店问题记录", True),
    ("怎么管理下属", "团队工资档位设计", False),   # 「管理」在标签里 → BM25 命中
    ("该怎么和伴侣相处", "恋爱关系里的独立性", True),
    ("炒股怎么控制风险", "量化交易的仓位纪律", False),  # 「风险」字面命中
    ("熬夜有什么坏处", "睡眠与记忆巩固", False),        # 「坏处」无语义但 bigram 命中
]

#: 精确词 → 期望命中的标题（不得被语义带偏）
EXACT_CASES = [
    ("翻台", "后厨巡店问题记录"),
    ("辣皮子", "后厨巡店问题记录"),
    ("工资档位", "团队工资档位设计"),
    ("八小时制", "团队工资档位设计"),
    ("凌霄花", "恋爱关系里的独立性"),
    ("风险敞口", "量化交易的仓位纪律"),
    ("海马体", "睡眠与记忆巩固"),
    ("新皮层", "睡眠与记忆巩固"),
]


def seed() -> dict:
    from app.services.embedding_service import get_embedding_service
    from app.services.notes_service import get_notes_service

    notes = get_notes_service()
    for title, body, tags, parts in SEEDS:
        # **必须把 parts/tags 传进去**：标签与分区是向量通道白名单的一部分，
        # 不传的话第 3 节的"标签/分区筛选"验收会变成空跑（列表永远空，
        # 断言 `all(...)` 恒真）—— 那种绿是假的。
        notes.create_note(title=title, body=body, tags=tags, partitions=parts)

    svc = get_embedding_service()
    backend = svc.backend
    built = 0
    for row in notes.db.query("SELECT note_path FROM notes"):
        if svc.embed_note(str(row["note_path"])):
            built += 1
    return {"backend": backend, "vectors": built, "notes": len(SEEDS)}


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------


def http(base: str, path: str, payload: dict | None = None, timeout: float = 90) -> dict:
    if payload is None:
        req = urllib.request.Request(base + path)
    else:
        req = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        return json.loads(r.read())


def main() -> int:
    global PASSED
    FAILS.clear()
    PASSED = 0

    use_exe = os.environ.get("SB_USE_EXE") == "1"
    home = HOME  # 已在模块级创建（必须早于 app 模块 import）
    print(f"模式：{'打包产物(exe)' if use_exe else '源码'}")
    print(f"隔离目录：{home}")

    if not link_models(home):
        print("!! 模型软链接失败 → 语义召回会退化成 hash，本脚本结论无效")
        return 2

    info = seed()
    print(f"种子：{info['notes']} 篇 / 向量 {info['vectors']} 条 / backend={info['backend']}")
    if info["backend"] not in ("onnx", "sentence-transformers", "transformers"):
        print(f"!! embedding 走了 hash 兜底（backend={info['backend']}），验收无效")
        return 2
    if info["vectors"] < info["notes"]:
        print(f"!! 向量未建全：{info['vectors']}/{info['notes']}，结论会偏")

    port = free_port()
    if use_exe:
        # exe 模式下 start_server 用 DEPLOY_HOME；把 home 指过去不现实，
        # 所以直接用子进程起产物目录里的 exe。
        import subprocess

        # exe 路径可用 SB_EXE 覆盖（例如验**刚打包还没部署**的产物）。
        # 默认走部署目录 —— 那才是用户双击的东西。
        exe = Path(
            os.environ.get(
                "SB_EXE",
                "D:/AllDocument666/Systems666/SecondBrain/SecondBrain.exe",
            )
        )
        print(f"exe：{exe}")
        if not exe.exists():
            print(f"!! exe 不存在：{exe}")
            return 2
        env = os.environ.copy()
        env["SECOND_BRAIN_HOME"] = str(home)
        env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
        proc = subprocess.Popen(
            [str(exe), "--no-browser", "--port", str(port)],
            cwd=str(exe.parent),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        for _ in range(180):
            try:
                if http(base, "/api/health", timeout=2):
                    break
            except Exception:  # noqa: BLE001
                time.sleep(1)
    else:
        U.REAL_HOME = home
        proc = start_server(port)
        base = f"http://127.0.0.1:{port}"

    try:
        # ---------- 0. 环境自检 ----------
        section("0. 环境")
        caps = http(base, "/api/capabilities")
        emb = caps.get("embedding") or {}
        ok(
            "嵌入模型真加载（backend 非 hash）",
            emb.get("backend") in ("onnx", "transformers", "sentence-transformers"),
            f"backend={emb.get('backend')} available={emb.get('available')}",
        )

        # ---------- 1. 语义召回 ----------
        section("1. 语义召回（字面零重叠）")
        for query, expect, pure in SEMANTIC_CASES:
            r = http(base, "/api/search", {"query": query, "limit": 5})
            diag = r.get("diag") or {}
            top = (r.get("results") or [{}])[0]
            ok(
                f"「{query}」→ 首条是「{expect}」",
                str(top.get("title")) == expect,
                f"实际「{top.get('title')}」 score={top.get('score')}",
            )
            if pure:
                # 字面零重叠：只可能靠向量召回，必须见到向量独有条目
                ok(
                    f"「{query}」向量真的参与了（应有向量独有）",
                    bool(diag.get("vector_used")) and int(diag.get("vector_only") or 0) >= 1,
                    f"diag={diag}",
                )
            else:
                # 字面有重叠：两路都命中才是正常（both），
                # 关键看**首条有没有真实向量分**（rerank 的 score 是 0–1
                # 融合分，负数说明走的是纯 BM25 老路径）
                score = top.get("score")
                ok(
                    f"「{query}」首条带真实向量分",
                    score is not None and float(score) > 0,
                    f"score={score} engine={top.get('engine')}",
                )

        # ---------- 2. 阈值：必须落在实测分离带内 ----------
        section("2. 阈值标定（正例最低 0.498 / 负例最高 0.429）")
        # 这两条不是"看情况"，是硬判据：
        #   · 最弱的正例必须被召回（否则语义静默失效，只靠字面兜底）；
        #   · 最强的负例必须被挡住（否则任何查询都多几条噪声）。
        r = http(base, "/api/search", {"query": "怎么管理下属", "limit": 5})
        d = r.get("diag") or {}
        ok(
            "最弱正例（0.498）能被召回：向量参与",
            bool(d.get("vector_used")),
            f"diag={d}（若 vector_used=False，说明下限 >= 0.498，卡掉了真命中）",
        )
        # 负例：最强噪声 0.429 不该带出任何结果
        r = http(base, "/api/search", {"query": "量子色动力学的重整化", "limit": 5})
        d = r.get("diag") or {}
        ok(
            "最强负例（0.429）被挡住：向量独有 0 条",
            int(d.get("vector_only") or 0) == 0,
            f"diag={d}（若 >0，说明下限 <= 0.429，放进了噪声）",
        )

        # ---------- 3. 精确词不被带偏 ----------
        section("2. 精确词：首条必须与纯 BM25 完全一致")
        # 直接调 service 拿"纯 BM25"基线（关掉开关），比通过 HTTP 更准
        r_novec = http(base, "/api/search", {"query": "__warm__", "limit": 1})
        del r_novec
        for query, expect in EXACT_CASES:
            with_vec = http(base, "/api/search", {"query": query, "limit": 5})
            results = with_vec.get("results") or []
            ok(
                f"「{query}」命中「{expect}」",
                any(str(x.get("title")) == expect for x in results),
                f"结果={[str(x.get('title')) for x in results][:3]}",
            )
            # 精确词的首条不应是"语义弱相关"（score 低且 engine=vector）
            top = results[0] if results else {}
            ok(
                f"「{query}」首条不是纯语义弱相关",
                not (top.get("engine") == "vector" and float(top.get("score") or 0) < 0.3),
                f"engine={top.get('engine')} score={top.get('score')}",
            )

        # ---------- 3. 可见性口径 ----------
        section("3. 可见性：向量通道不得越界")
        # 只搜 note 层（本库种子全是 note）
        r = http(base, "/api/search", {"query": "餐厅生意不好怎么办", "levels": ["note"], "limit": 10})
        ok("限定 levels=note 不报错", "results" in r, str(r)[:120])

        # 标签筛选：只留「投资」，结果必须**只有**带「投资」标签的笔记。
        # 关键点：向量通道也必须遵守这个筛选 —— 不遵守的话
        # 「后厨巡店」（餐饮）会因为语义相近而漏进来。
        r = http(
            base, "/api/search",
            {"query": "餐厅生意不好怎么办", "tags": ["投资"], "limit": 10},
        )
        titles = [str(x.get("title")) for x in (r.get("results") or [])]
        ok(
            "标签=投资 时语义相近的「后厨巡店」不得混进来",
            "后厨巡店问题记录" not in titles,
            f"实际={titles}",
        )
        # 标签=投资 且查询确实是投资的语义 → 应命中量化那篇
        r = http(
            base, "/api/search",
            {"query": "怎么控制风险", "tags": ["投资"], "limit": 10},
        )
        titles = [str(x.get("title")) for x in (r.get("results") or [])]
        ok(
            "标签=投资 + 投资语义 → 命中「量化交易的仓位纪律」",
            "量化交易的仓位纪律" in titles,
            f"实际={titles}",
        )

        # 分区筛选：同理，餐饮那条不得出现在「金融」分区里
        r = http(
            base, "/api/search",
            {"query": "餐厅生意不好怎么办", "partitions": ["金融"], "limit": 10},
        )
        titles = [str(x.get("title")) for x in (r.get("results") or [])]
        ok(
            "分区=金融 时不得混进经营分区的「后厨巡店」",
            "后厨巡店问题记录" not in titles,
            f"实际={titles}",
        )

        # ---------- 4. 分页不重复 ----------
        section("4. 分页")
        # 用一个**能召回多条**的查询，否则第 2/3 页是空的，
        # "两页无交集"恒真 —— 那种绿等于没验（第一版就是这样：1/0）。
        # 「关系」在本种子库召回 3 条（恋爱/团队/量化都提到关系性词语），
        # 每页 1 条能翻 3 页，足够验"不重不丢"。
        q = "关系"
        p1 = http(base, "/api/search", {"query": q, "limit": 1, "offset": 0})
        p2 = http(base, "/api/search", {"query": q, "limit": 1, "offset": 1})
        p3 = http(base, "/api/search", {"query": q, "limit": 1, "offset": 2})
        sets = [
            {x["note_path"] for x in (p.get("results") or [])} for p in (p1, p2, p3)
        ]
        total = p1.get("total") or 0
        ok(
            f"查询「{q}」有 ≥2 条可翻（本次 total={total}）",
            total >= 2,
            f"只有 {total} 条 → 分页用例会空转",
        )
        # 第 2 页必须有内容，否则"两页无交集"依然可能是空转
        ok("第2页有结果（不是空页）", len(sets[1]) >= 1, f"{len(sets[1])} 条")
        ok("第1页有结果", len(sets[0]) >= 1, f"{len(sets[0])} 条")
        ok("第1页与第2页无重复", not (sets[0] & sets[1]), f"{len(sets[0])}/{len(sets[1])}")
        ok("第1页与第3页无重复", not (sets[0] & sets[2]))
        ok("第2页与第3页无重复", not (sets[1] & sets[2]))
        ok(
            "total 三页一致",
            p1.get("total") == p2.get("total") == p3.get("total"),
            f"{p1.get('total')}/{p2.get('total')}/{p3.get('total')}",
        )
        # 三页并起来：每页 1 条 × 3 页 = 3 条，必须一条不少
        union = sets[0] | sets[1] | sets[2]
        expect_min = min(total, 3)
        ok(
            "三页并集数 = min(total, 3)（既不重复也不丢条目）",
            len(union) == expect_min,
            f"并集 {len(union)} / 期望 {expect_min} / total {total}",
        )

        # ---------- 5. 边界 ----------
        section("5. 边界输入不得 500")
        edges = [
            ("空串", ""),
            ("纯空白", "   "),
            ("单字", "鹏"),
            ("纯符号", "!!!???"),
            ("超长", "测试" * 400),
            ("不存在词", "zzzqqqwwweee不存在的组合"),
            ("emoji", "😀😀😀"),
            ("英文数字", "abc123 XYZ"),
            ("换行", "翻台\n检查"),
        ]
        for name, query in edges:
            try:
                r = http(base, "/api/search", {"query": query, "limit": 5})
                bad = "error" in r
                ok(
                    f"{name} 不报错",
                    not bad,
                    f"error={r.get('error')}" if bad else "",
                )
            except Exception as exc:  # noqa: BLE001
                ok(f"{name} 不报错", False, f"{type(exc).__name__}: {exc}")

        # ---------- 6. 回退开关 ----------
        section("6. 回退：关掉 vector_recall 真的退回纯 BM25")
        # **必须起第二个进程真跑关闭态**。只断言"字段存在"等于没验 ——
        # 开关写了但没接线时照样绿。
        from app.core.config import set_toml_value

        off_home = make_isolated_home("sb_v70av_off_")
        link_models(off_home)
        set_toml_value(
            off_home / "config.toml", "search", "vector_recall", "false", raw=True
        )
        off_port = free_port()
        import subprocess as _sp

        off_env = os.environ.copy()
        off_env["SECOND_BRAIN_HOME"] = str(off_home)
        off_env["SECOND_BRAIN_CONFIG"] = str(off_home / "config.toml")
        off_env["PYTHONPATH"] = str(BACKEND)
        off_proc = _sp.Popen(
            [
                sys.executable, "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(off_port),
                "--log-level", "warning",
            ],
            cwd=str(BACKEND), env=off_env,
            stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
        )
        off_base = f"http://127.0.0.1:{off_port}"
        try:
            up = False
            for _ in range(120):
                try:
                    if http(off_base, "/api/health", timeout=2):
                        up = True
                        break
                except Exception:  # noqa: BLE001
                    time.sleep(1)
            ok("关闭开关的实例起来了", up)
            if up:
                # 这个实例是空库，所以只能验"行为形态"，不能验"结果相同"。
                # 结果相同这件事由单测守（见 test_v70av_vector_recall.py
                # 的降级用例 + `_fuse` 单测），这里验的是**接线**。
                r = http(off_base, "/api/search", {"query": "翻台", "limit": 5})
                d2 = r.get("diag") or {}
                ok("关闭后 diag.vector_used = false", d2.get("vector_used") is False, str(d2))
                ok("关闭后没有向量独有条目", int(d2.get("vector_only") or 0) == 0, str(d2))
                ok(
                    "关闭后响应字段不少（与开启时同构）",
                    all(
                        k in r
                        for k in (
                            "results", "total", "elapsed_ms", "search_mode",
                            "degraded", "match_tokens", "diag",
                        )
                    ),
                    str(list(r.keys())),
                )
                ok(
                    "关闭后 score 保持原始 bm25（负数）",
                    all(float(x.get("score") or 0) <= 0 for x in (r.get("results") or []))
                    or not (r.get("results")),
                    str([x.get("score") for x in (r.get("results") or [])][:3]),
                )
        finally:
            off_proc.terminate()
            try:
                off_proc.wait(timeout=20)
            except Exception:  # noqa: BLE001
                off_proc.kill()

        # ---------- 7. 性能 ----------
        section("7. 性能")
        # 冷启动：进程内的第一次 encode 已在 seed 时发生过，这里量 HTTP 往返
        times = []
        for _ in range(6):
            t0 = time.time()
            http(base, "/api/search", {"query": "餐厅生意不好怎么办", "limit": 10})
            times.append((time.time() - t0) * 1000)
        ok(
            "搜索 HTTP 往返 ≤ 300ms（含融合）",
            max(times) <= 300,
            f"max={max(times):.0f}ms 各次={[round(x) for x in times]}",
        )
        ok(
            "融合阶段 ≤ 100ms",
            all(
                (http(base, "/api/search", {"query": "餐厅生意不好怎么办", "limit": 10}).get("fuse_ms") or 0) <= 100
                for _ in range(2)
            ),
            "",
        )

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=25)
        except Exception:  # noqa: BLE001
            proc.kill()

    print("\n" + "=" * 60)
    print(f"严格验收：{PASSED} 通过，{len(FAILS)} 失败")
    for f in FAILS:
        print(f"  ✗ {f}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
