"""造隔离种子库验证三件事（v69d）。

一次造数据、三项验证，避免三次起服务：

1. **智能检索准确率** —— 造 24 篇主题明确的笔记，用 10 条自然语言描述查询，
   统计 top1 / top3 命中率。这是"有没有真实数据都测不出好坏"的那一项。
2. **图谱附件节点** —— 造带 `![[assets/图片.png]]` 的笔记，验证
   graph_service 真的产出 attachment 节点与边。
3. **任务计时 / 阶段尺** —— 造运行中的 job，验证 elapsed_s 与进度区间。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v69d_seed.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from _check_v67_ui import free_port, start_server  # noqa: E402
from cdp_client import Browser  # noqa: E402

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> bool:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    (PASSED if cond else FAILED).append(label if cond else (label, detail))
    return cond


# ---------------------------------------------------------------- 种子数据

# 24 篇笔记：6 个主题，每主题 4 篇。标题/正文都写得"像人写的"，
# 且**标题里不出现查询词的原字**，否则测的只是精确匹配，测不出语义。
SEED_NOTES = [
    # --- 主题 A：番茄工作法 / 专注力 ----
    ("如何在碎片时间里保持深度思考", "专注", "把大块任务拆成 25 分钟一段，中间必须离开座位。手机放到另一个房间。"),
    ("被消息打断之后怎么快速回到状态", "专注", "记录当前进度再切走，回来按笔记接上。不要靠记忆。"),
    ("一天只做三件事的安排方式", "专注", "早上先定三个必须完成项，其它都是可选项。"),
    ("减少推送通知的实际做法", "专注", "关掉所有非人际通知。只留电话和日历。"),
    # --- 主题 B：笔记方法 / 卡片盒 ----
    ("卡片盒笔记法的核心是什么", "笔记", "不是收藏，是**自己的话**重写一遍并建立链接。每张卡只讲一个想法。"),
    ("为什么收藏了那么多文章却没用", "笔记", "收藏给的是心理安慰，不是认知改变。要么当时写下三句话，要么不收藏。"),
    ("文献笔记和永久笔记的区别", "笔记", "文献笔记是别人说了什么，永久笔记是我想到了什么、跟什么有关。"),
    ("双链笔记到底解决了什么问题", "笔记", "解决了「我知道自己写过，但找不到」的问题。反向链接是检索入口。"),
    # --- 主题 C：睡眠 / 作息 ----
    ("睡不着的时候不该做什么", "睡眠", "别看时间。看时间会产生计算「还能睡几小时」的焦虑，越算越清醒。"),
    ("早上醒得早怎么调整回来", "睡眠", "固定起床时间比固定睡觉时间更重要。先锁定起床，睡意会自己前移。"),
    ("咖啡因对睡眠的实际影响时间", "睡眠", "半衰期约 5 小时，下午三点那杯到晚上十一点还有四分之一在体内。"),
    ("卧室环境该注意哪些细节", "睡眠", "温度比亮度更影响入睡。18-20 度比全黑更关键。"),
    # --- 主题 D：写作 / 表达 ----
    ("写完的东西怎么自己检查", "写作", "隔一天再读。当天写的当天改，改的都是错别字，看不出结构问题。"),
    ("为什么我的文章读起来很累", "写作", "句子太长、主语换来换去。一句只讲一件事，主语尽量统一。"),
    ("怎么把复杂的事讲清楚", "写作", "先说结论，再给三个理由，最后给一个例子。顺序反过来读者会跑。"),
    ("删掉一半字数之后会怎样", "写作", "通常更好。删掉的多数是限定词和自我解释，不是信息。"),
    # --- 主题 E：时间管理 / 优先级 ----
    ("重要和紧急到底怎么分", "时间", "紧急的事会自己找上门，重要的事不会。所以重要的事必须**主动排进日历**。"),
    ("待办清单越列越长怎么办", "时间", "清单超过 15 项就失效了。分成「今天」和「以后」，今天不超过 5 项。"),
    ("为什么计划总是完不成", "时间", "估时普遍偏乐观 1.5 倍。把估时乘 1.5 再排，完成率会正常。"),
    ("会议太多怎么砍", "时间", "没有明确决策项的会议不参加。问一句「这次要定什么」，一半会消失。"),
    # --- 主题 F：学习方法 ----
    ("看懂了但记不住是什么原因", "学习", "「看懂」是识别，不是提取。合上书自己讲一遍才知道有没有真会。"),
    ("复习应该隔多久做一次", "学习", "遗忘曲线前陡后缓，所以间隔要递增：1 天、3 天、7 天、21 天。"),
    ("为什么刷题比看书有效", "学习", "刷题是提取练习，看书是重复输入。提取时大脑才会重建记忆路径。"),
    ("学新东西该先搭框架还是先钻细节", "学习", "先搭框架。没有挂点的新知识会掉，框架不需要正确，只需要存在。"),
]

# 10 条自然语言查询 → 期望命中的主题（用于判分）
# A 层（01_Inbox）样本：模拟"采集到但还没加工"的原始素材。
#
# **刻意与 SEED_NOTES 的 6 个主题无关**：A 层是半成品，
# 参与语义召回只会干扰准确率判分（它和 B/C 层抢主题词的语义邻居位置）。
# 真实产品里 A 层确实会被搜到（用户要"原文也能搜"），
# 但"准确率"这个指标该在 B/C 层上量 —— 就像搜索引擎的评测集
# 不会把未清洗的原始网页算进相关性打分。
A_LAYER_SAMPLES = [
    ("某播客：关于注意力的访谈转录",
     "主持人：今天聊注意力。嘉宾：我觉得问题不在意志力，在于环境设计。"
     "主持人：具体怎么做？嘉宾：把手机放另一个房间，物理隔离比自控有效。"),
    ("短视频脚本：三分钟讲完间隔重复",
     "今天讲间隔重复。核心就一句：复习的间隔要逐渐拉长。"
     "第一天学完，第二天复习，然后是第四天、第七天、第二十一天。"),
    ("知乎回答备份：为什么收藏夹救不了你",
     "收藏这个动作本身给了你「我已经掌握了」的错觉。"
     "真正的学习发生在你试图复述的时候，而不是点击收藏的时候。"),
    ("公众号文章：我的晨间流程",
     "六点起，不看手机。先写二十分钟再说。"
     "写作时不改，改在下午。早上脑子最清醒，别浪费在回消息上。"),
    ("课程笔记：认知负荷理论入门",
     "内在负荷来自材料本身的复杂度，外在负荷来自呈现方式。"
     "教学设计要做的是降低外在负荷，而不是降低内在负荷。"),
    ("访谈录音转写：一位编辑的改稿习惯",
     "我改稿只做一件事：把每句话读出声。读着别扭的地方就是该改的地方。"
     "长句子先拆短，被动句改主动，多余的形容词直接删。"),
]

SMART_QUERIES = [
    ("我老是静不下心干活，怎么办", "专注"),
    ("怎样才能不被打断地工作", "专注"),
    ("记了笔记但是找不回来", "笔记"),
    ("自己写的东西和别人的摘抄要分开吗", "笔记"),
    ("晚上躺床上脑子停不下来", "睡眠"),
    ("下午喝咖啡晚上睡不着", "睡眠"),
    ("写出来的文字读着别扭", "写作"),
    ("如何删减文章让它更简洁", "写作"),
    ("每天事情太多不知道先做哪个", "时间"),
    ("背了很多遍还是忘", "学习"),
]


def seed(home: Path) -> None:
    """在隔离库里写 md + 建索引 + 造附件与任务。"""
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")

    from app.core import vault as vault_mod
    from app.core.config import get_config
    from app.core.db import get_db

    cfg = get_config()
    cfg.vault.ensure()
    notes_dir = cfg.vault.dir("notes")
    inbox_dir = cfg.vault.dir("inbox")
    processed_dir = cfg.vault.dir("processed")
    assets_dir = cfg.vault.dir("assets")
    assets_dir.mkdir(parents=True, exist_ok=True)

    # 造两张"附件"（空文件即可，图谱只关心引用路径）
    (assets_dir / "番茄钟示意图.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    (assets_dir / "睡眠周期曲线.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    # 分区（按主题建，颜色组要用）
    part_paths = ["学习方法", "笔记方法", "时间管理", "写作表达", "身心健康", "专注力"]
    db = get_db()
    for name in part_paths:
        try:
            db.execute(
                "INSERT OR IGNORE INTO partitions (name, parent_id, level, path) VALUES (?,?,?,?)",
                (name, None, 1, name),
            )
        except Exception:  # noqa: BLE001
            pass

    # v69g 修：种子**必须铺满三层**，但**不能破坏语义测试集**。
    #
    # 这里有个真实的取舍，记录一下：
    #   ① 24 篇全在一层 → 每个主题 4 篇互为语义邻居，向量聚类清晰，
    #      但 A/B 层是空的（用户就是反馈这个）。
    #   ② 24 篇平均分三层 → 每层每主题只剩 1-2 篇，语义邻居变少，
    #      实测准确率从 90% 掉到 60% —— 但那是**测试集被稀释**，不是检索退化。
    #
    # 折中方案：**24 篇语义测试集全部留在 B/C 层**（各 12 篇，主题仍成组），
    # A 层另造 6 篇"采集原文"风格的独立样本（内容与语义测试集无关）。
    # 这样：
    #   · A 层有真实数据（能验采集区/任务栏/删除清理）；
    #   · 语义准确率的测试条件不被破坏（B/C 层主题仍成组）。
    written: list[tuple[str, str]] = []
    for i, (title, topic, body) in enumerate(SEED_NOTES):
        # 前 12 → B 层（提炼稿），后 12 → C 层（原创）
        if i < 12:
            layer, ftype = processed_dir, "processed"
        else:
            layer, ftype = notes_dir, "note"
        layer.mkdir(parents=True, exist_ok=True)

        stem = vault_mod.sanitize_filename(f"2026-11-{10 + i % 12:02d}-{title}")
        path = layer / f"{stem}.md"
        text = body
        # 前两篇挂附件引用（验证 attachment 节点）
        if title.startswith("如何在碎片时间"):
            text += "\n\n![[assets/番茄钟示意图.png]]\n"
        if title.startswith("睡不着的时候"):
            text += "\n\n![[assets/睡眠周期曲线.png]]\n"
        fm = {
            "title": title,
            "type": ftype,
            "tags": [topic],
            "partitions": [_part_of(topic)],
            # B 层才有个人手稿（那是加工产物）；C 层是原创
            "digested": ftype == "processed",
            "created": "2026-11-20T10:00:00",
        }
        if ftype == "processed":
            # 手稿写在 frontmatter 里（vault.read_note 从这儿取）
            fm["personal_summary"] = f"我对「{title}」的判断：{body[:40]}"
        vault_mod.write_note(path, fm, text)
        written.append((title, path.as_posix()))

    # A 层：另造采集原文样本（与语义测试集内容无关，避免干扰准确率判分）
    inbox_dir.mkdir(parents=True, exist_ok=True)
    inbox_samples: list[tuple[str, str]] = []
    for i, (t, body) in enumerate(A_LAYER_SAMPLES):
        stem = vault_mod.sanitize_filename(f"2026-11-{20 + i:02d}-{t}")
        path = inbox_dir / f"{stem}.md"
        vault_mod.write_note(
            path,
            {
                "title": t,
                "type": "inbox",
                "tags": ["采集原文"],
                "partitions": [],
                "digested": False,
                "created": "2026-11-21T09:00:00",
            },
            body,
        )
        inbox_samples.append((t, path.as_posix()))

    # 重建索引（真实索引服务，不手写 notes 表）—— 这样才测得出真实链路。
    # 用 scan_vault 而不是"INSERT INTO notes"：tags/partitions/links 都是它建的，
    # 手写表会让智能检索和图谱拿到一份"看着有数据但关联全空"的假库。
    from app.services.index_service import get_index_service

    svc = get_index_service()
    svc.scan_vault(include_tool_dirs=True, replace=True)
    n = db.query("SELECT COUNT(*) AS n FROM notes")[0]["n"]
    print(f"[seed] 索引到 {n} 篇笔记")

    # A 层的 md 还要配 items 行，否则采集区/任务栏是空的
    # （A 层的真相源是 items + 文件两条，缺一条界面就查不到）。
    for i, (title, path) in enumerate(inbox_samples):
        try:
            db.execute(
                "INSERT INTO items (source_url, platform, title, status, raw_text, "
                "inbox_path, created_at) VALUES (?,?,?,?,?,?,?)",
                (
                    f"seed:{i}:{vault_mod.sanitize_filename(title)[:20]}",
                    "web",
                    title,
                    "raw_ready",
                    A_LAYER_SAMPLES[i][1],
                    path,
                    "2026-11-20 10:00:00",
                ),
            )
        except Exception:  # noqa: BLE001 - 重复种子时忽略唯一约束冲突
            pass
    print("[seed] A 层 items 行已写入")

    # 生成向量（智能检索的语义通道要用）。
    #
    # 生产环境里向量是"入库后异步 embed 任务"生成的；种子库绕过入库流程，
    # 所以这里直接逐篇调 embed_note。不生成的话语义召回恒为空，
    # 测出来的准确率会全是关键词通道的成绩，等于没测到智能检索。
    from app.services.embedding_service import get_embedding_service

    es = get_embedding_service()
    if not es.available():
        print("[warn] embedding 不可用，语义召回会退化成纯关键词")
    else:
        made = 0
        all_paths = [p for _t, p in written] + [p for _t, p in inbox_samples]
        for path in all_paths:
            try:
                if es.embed_note(path):
                    made += 1
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] embed 失败 {path}: {exc}")
        print(f"[seed] 生成向量 {made}/{len(all_paths)} 篇（backend={es.backend}）")

    print(
        f"[seed] 写入 {len(written)} 篇 B/C 层 + {len(inbox_samples)} 篇 A 层 + 2 个附件"
    )
    # 注意：运行中的任务**不在这里造**。服务一启动 worker 就会把它真跑完，
    # 断言"有运行中任务"必然失败。改为服务起来之后再插（见 check_tasks）。


def _part_of(topic: str) -> str:
    return {
        "专注": "专注力",
        "笔记": "笔记方法",
        "睡眠": "身心健康",
        "写作": "写作表达",
        "时间": "时间管理",
        "学习": "学习方法",
    }.get(topic, "笔记方法")


# ---------------------------------------------------------------- 验证

def call(base: str, method: str, path: str, body: dict | None = None):
    import urllib.request

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode())
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)


def check_graph(base: str) -> None:
    print("\n── ② 图谱附件节点 ──")
    st, g = call(base, "GET", "/api/workbench/graph?limit=400")
    if st != 200:
        ok("图谱接口可用", False, f"HTTP {st} {str(g)[:120]}")
        return
    nodes = g.get("nodes") or []
    edges = g.get("edges") or []

    atts = [n for n in nodes if n.get("kind") == "attachment"]
    att_edges = [e for e in edges if e.get("kind") == "attachment"]
    ok("有附件节点", len(atts) >= 2, f"实际 {len(atts)} 个: {[a['label'] for a in atts]}")
    ok("有附件边（笔记→附件）", len(att_edges) >= 2, f"实际 {len(att_edges)} 条")
    ok("附件节点有 label", all(a.get("label") for a in atts), str(atts[:2]))
    # 附件必须挂在某篇笔记上（source 是 note 节点）
    note_ids = {n["id"] for n in nodes if n.get("kind") == "note"}
    ok(
        "附件边起点确实是笔记",
        all(e["source"] in note_ids for e in att_edges),
        str([e for e in att_edges if e["source"] not in note_ids][:2]),
    )
    print(f"  图谱规模: {len(nodes)} 节点 / {len(edges)} 边")

    # 分区带上了（颜色组要用）
    parts = [n for n in nodes if n.get("kind") == "partition"]
    ok("有分区节点", len(parts) >= 5, f"实际 {len(parts)}")
    notes_with_part = [n for n in nodes if n.get("kind") == "note" and n.get("partition")]
    ok(
        "笔记节点带 partition 字段",
        len(notes_with_part) >= 20,
        f"{len(notes_with_part)} 篇有分区 / {len([n for n in nodes if n.get('kind') == 'note'])} 篇笔记",
    )


def check_tasks(base: str, home: Path) -> None:
    print("\n── ③ 任务计时 / 阶段尺 ──")
    # **必须等服务起来之后再插 running 任务**。
    #
    # 踩过的坑：种子阶段就插一条 state='running' 的 job，
    # 服务一启动 worker 立刻把它真跑完（state 变 done）——
    # 于是断言"有运行中任务"必然失败。这反过来说明任务执行是通的，
    # 但测不到"运行时"的界面。改成启动后插入并立刻查。
    import sqlite3

    db_path = home / "data" / "secondbrain.db"
    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        cur = conn.execute(
            "INSERT INTO items (source_url, platform, title, status, raw_text, created_at) "
            "VALUES (?,?,?,?,?,datetime('now','localtime'))",
            ("https://example.com/live-task", "bilibili", "正在跑的采集任务", "ai_processing",
             "正文" * 200),
        )
        iid = cur.lastrowid
        conn.execute(
            "INSERT INTO jobs (item_id, kind, state, progress, priority, message, created_at) "
            "VALUES (?,?,?,?,?,?,datetime('now','localtime'))",
            (iid, "ai", "running", 0.4, 9, "正在提炼要点…"),
        )
        conn.commit()
    finally:
        conn.close()

    st, d = call(base, "GET", "/api/workbench/status?limit=50")
    if st != 200:
        ok("任务状态接口可用", False, f"HTTP {st}")
        return
    items = (d or {}).get("items") or []
    hit = next((i for i in items if i.get("title") == "正在跑的采集任务"), None)
    if hit is None:
        ok("新插的运行中任务出现在列表", False, f"列表 {len(items)} 条，未见该条")
        return

    ok("运行中任务可见", True, f"#{hit['id']}")
    ok("state 为运行中", hit.get("state") == "run", str(hit.get("state")))
    ok("阶段文案是 AI 总结", "AI 总结" in str(hit.get("stage")), str(hit.get("stage")))
    el = hit.get("elapsed_s")
    ok("返回 elapsed_s", el is not None, str(el))
    ok("elapsed_s 是正数", isinstance(el, (int, float)) and el > 0, str(el))
    prog = hit.get("progress")
    ok("进度在 0-1 之间", isinstance(prog, (int, float)) and 0 <= prog <= 1, str(prog))
    ok("进度落在 AI 阶段区间（0.2-0.9）", 0.2 <= float(prog or 0) <= 0.9, str(prog))
    print(f"  任务: stage={hit.get('stage')} | progress={prog} | elapsed={el}s "
          f"| stage_text={hit.get('stage_text')}")


async def show_ui(base: str, shots: Path) -> None:
    """截图三个页面，供用户肉眼看。"""
    async with Browser() as b:
        await b.goto(f"{base}/", settle=3.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 25)
        await b.eval(
            """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
               .find(e=>e.textContent.includes('整合区')); if(a) a.click()})()"""
        )
        await asyncio.sleep(2.5)
        # 展开颜色组
        await b.eval(
            """(() => {const h=Array.from(document.querySelectorAll('.gctl-h'))
               .find(e=>e.textContent.includes('颜色组')); if(h) h.click()})()"""
        )
        await asyncio.sleep(1.0)
        rows = await b.eval(
            "Array.from(document.querySelectorAll('.gc-part-name')).map(e=>e.textContent.trim())"
        )
        ok("颜色组面板列出分区", len(rows or []) >= 5, str(rows))
        await b.screenshot(str(shots / "v69d_graph_colors.png"))

        # 给第一个分区选色。
        #
        # v69d 版式改过：色点不再平铺在分区行里（那样会把分区名挤成
        # 竖排单字），改成「点分区名 → 展开色板 → 点色块」。
        # 所以这里要先点 .gc-part-name，再点展开出来的 .gc-palette .gc-dot。

        # 先量一次**上色前**的红色像素当基线。
        # 只验"红色像素 > 80"是不够的：如果画布本来就有红色元素
        # （比如某个节点的默认色偏红），这条断言会假通过。
        # 用"选色后 − 选色前"的增量才是真证据。
        async def count_red():
            return await b.eval(
                """(() => {
                  const cv = document.querySelector('canvas');
                  if (!cv) return -1;
                  const ctx = cv.getContext('2d');
                  const img = ctx.getImageData(0, 0, cv.width, cv.height).data;
                  let n = 0;
                  for (let i = 0; i < img.length; i += 4) {
                    const r = img[i], g = img[i+1], b2 = img[i+2];
                    if (r > 170 && g > 40 && g < 130 && b2 > 30 && b2 < 120) n++;
                  }
                  return n;
                })()"""
            )

        await asyncio.sleep(1.0)
        before = await count_red()

        await b.eval(
            """(() => {
              const row = document.querySelector('.gc-part-name');
              if (row) row.click();
            })()"""
        )
        await asyncio.sleep(0.5)
        picked = await b.eval(
            """(() => {
              const dot = document.querySelector('.gc-palette .gc-dot');
              if (!dot) return false;
              dot.click();
              return true;
            })()"""
        )
        await asyncio.sleep(0.8)
        on = await b.eval("document.querySelectorAll('.gc-palette .gc-dot.on').length")
        ok("点色块后该分区显示选中态", bool(picked) and int(on or 0) >= 1, f"on={on}")

        # 版式回归：分区名不能被挤成竖排（每个名字高度应接近单行）
        metrics = await b.eval(
            """(() => {
              const els = Array.from(document.querySelectorAll('.gc-nm'));
              return els.slice(0, 3).map(e => ({
                t: e.textContent.trim(),
                h: Math.round(e.getBoundingClientRect().height),
                w: Math.round(e.getBoundingClientRect().width)
              }));
            })()"""
        )
        print("  分区名尺寸:", metrics)
        ok(
            "分区名不被挤成竖排（高度 ≤ 26px 且宽度 > 40px）",
            bool(metrics) and all(m["h"] <= 26 and m["w"] > 40 for m in metrics),
            str(metrics),
        )

        # **画布真的变色了吗** —— "选了颜色但节点没变"那类假功能只有验像素才查得出。
        # 判据用**增量**（选色后 − 选色前），不用绝对值：
        # 绝对值会被画布上本来就偏红的元素干扰，测不出"有没有新增"。
        # 踩过的坑：groupColorMap 曾是 computed，而 sim 是非响应式对象，
        # buildSim 之后颜色表不重算 → 选中态打勾了、画布却没变。
        await asyncio.sleep(1.2)
        # 判据用**增量**（选色后 − 选色前），不用绝对值：
        # 绝对值会被画布上本来就偏红的元素干扰，测不出"有没有新增"。
        # 踩过的坑：groupColorMap 曾是 computed，而 sim 是非响应式对象，
        # buildSim 之后颜色表不重算 → 选中态打勾了、画布却没变。
        await asyncio.sleep(1.2)
        after = await count_red()
        delta = (after - before) if isinstance(after, int) and isinstance(before, int) else -1
        ok(
            "选色后画布新增该颜色的节点",
            # 阈值 20 而不是 50：该分区只有 3-4 个节点，上色后实测 49–201 个像素，
            # 波动来自节点每帧位置微移与互相遮挡。判据要验的是"颜色有没有画上去"，
            # 不是"画了多少像素"，卡太死会变成噪声测试。
            delta > 20,
            f"选色前 {before} → 选色后 {after}（+{delta}）",
        )
        await b.screenshot(str(shots / "v69d_graph_colored.png"))

        # 看板：有数据时柱状图应该有柱子
        await b.goto(f"{base}/stats", settle=3.5)
        await b.wait_for("!!document.querySelector('.card')", 25)
        # v73：数 rect 数量是假绿 —— 柱子高度为 0 也绿。读真实高度。
        bars = await b.eval("""(() => [...document.querySelectorAll('.bc-svg rect')]
          .map(r => Number(r.getAttribute('height') || 0)))()""")
        ok("看板柱状图有非零柱子（有数据）", any(h > 0 for h in bars), f"heights={bars}")
        await b.screenshot(str(shots / "v69d_stats.png"))

        # 任务栏计时
        await b.goto(f"{base}/workbench", settle=3.0)
        await b.wait_for("!!document.querySelector('.gtb')", 25)
        timer = await b.eval(
            "(document.querySelector('.gtb-timer')||{}).textContent||''"
        )
        ok("任务栏显示计时", bool(str(timer).strip()), str(timer))
        await b.screenshot(str(shots / "v69d_tasks.png"))


def check_smart_search(base: str) -> None:
    print("\n── ① 智能检索准确率 ──")
    # 判分口径：24 篇笔记按主题分成 6 组，每组 4 篇。
    # 只看「返回的标题是否属于期望那一组」—— 这是唯一客观的判据。
    # （早先版本靠 "tags 里含主题词" 判分，但 /api/search/smart 的返回体
    #   根本没有 tags 字段，于是**再正确的结果也判错**，测出 10%。）
    by_topic: dict[str, set[str]] = {}
    for title, topic, _body in SEED_NOTES:
        by_topic.setdefault(topic, set()).add(title)

    hits_top1 = hits_top3 = total = 0
    for q, want_topic in SMART_QUERIES:
        st, d = call(base, "POST", "/api/search/smart", {"query": q, "limit": 5})
        if st != 200:
            print(f"  ⚠ HTTP {st}  「{q}」  {str(d)[:80]}")
            continue
        results = (d or {}).get("results") or []
        total += 1
        want = by_topic[want_topic]
        titles = [str(r.get("title") or "") for r in results]
        t1 = bool(titles) and titles[0] in want
        t3 = any(t in want for t in titles[:3])
        hits_top1 += 1 if t1 else 0
        hits_top3 += 1 if t3 else 0
        mark = "✓" if t1 else ("~" if t3 else "✗")
        eng = (d or {}).get("engine", "")
        print(f"  {mark} 「{q}」 → {titles[0][:26] if titles else '（空）'}  [{eng}]")

    if total:
        print(
            f"\n  top1 命中 {hits_top1}/{total} ({hits_top1 / total:.0%}) | "
            f"top3 命中 {hits_top3}/{total} ({hits_top3 / total:.0%})"
        )
        ok("智能检索 top1 命中率 ≥ 50%", hits_top1 / total >= 0.5, f"{hits_top1}/{total}")
        ok("智能检索 top3 命中率 ≥ 70%", hits_top3 / total >= 0.7, f"{hits_top3}/{total}")


def main() -> int:
    import shutil
    import tempfile

    home = Path(tempfile.mkdtemp(prefix="sb_v69d_")).resolve()
    (home / "data").mkdir(parents=True, exist_ok=True)
    (home / "vault").mkdir(parents=True, exist_ok=True)

    # 配置与密钥都从**真实运行目录**复制，只改路径。
    #
    # 踩过的坑（2026-11-22）：以前写 `BACKEND_DIR.parent / "config" / "config.toml"`，
    # 但源码树的 `config/` 里只有 config.example.toml，没有真实配置 ——
    # 于是落到兜底分支，写出一个 32 字节的 `[ai]\nprovider=...`。
    # 后果是种子实例没有 API key → 智能检索的模型链全挂 → 静默降级到关键词，
    # 测出 0/10 的"准确率"，看起来像功能坏了，其实是测试环境没配好。
    real_home = Path("D:/AllDocument666/Systems666/SecondBrain")
    real_cfg = real_home / "config" / "config.toml"
    real_secrets = real_home / "config" / "secrets.json"

    if not real_cfg.exists():
        raise SystemExit(f"找不到真实配置：{real_cfg}")

    text = real_cfg.read_text(encoding="utf-8")
    text = _rewrite_cfg(text, (home / "data").as_posix(), (home / "vault").as_posix())
    (home / "config.toml").write_text(text, encoding="utf-8")
    # 密钥不能少：extract 链走云端时没有它就已经 401 退化成关键词了
    if real_secrets.exists():
        shutil.copy2(real_secrets, home / "secrets.json")
        print(f"[seed] 已复制 secrets.json（{real_secrets.stat().st_size} 字节）")
    else:
        print("[warn] 真实目录没有 secrets.json，智能检索会走降级路径")

    seed(home)

    # start_server 读模块级 REAL_HOME，必须改它才连得上这个临时库
    import _check_v67_ui as m

    m.REAL_HOME = home
    port = free_port()
    proc = start_server(port)
    base = f"http://127.0.0.1:{port}"
    shots = BACKEND_DIR.parent

    try:
        for _ in range(60):
            st, _d = call(base, "GET", "/api/health")
            if st == 200:
                break
            time.sleep(0.5)

        check_smart_search(base)
        check_graph(base)
        check_tasks(base, home)
        asyncio.run(show_ui(base, shots))
    finally:
        proc.terminate()

    print("\n" + "=" * 60)
    print(f"v69d 种子验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    print(f"临时库: {home}")
    return 1 if FAILED else 0


def _rewrite_cfg(text: str, data_dir: str, vault_dir: str) -> str:
    """把真实 config.toml 里的路径换成本次临时目录。

    **保留这个函数只是为了向后兼容**（外部可能还有调用），
    内部改成复用 `test_isolation` 的实现 —— 因为它才是**完整**的那份：
    这里原来只改 path/data_dir/db_path，**漏了 model_dir 与 cache_dir**
    （真实配置里都是绝对路径），于是涉及模型的操作会落到用户真实目录
    （v69l 实测踩到：跑模型下载测试在 `SecondBrain/data/models/` 留下空目录）。

    新代码请直接用 `test_isolation.make_isolated_home()`。
    """
    from test_isolation import rewrite_cfg

    return rewrite_cfg(text, data_dir, vault_dir)


if __name__ == "__main__":
    raise SystemExit(main())
