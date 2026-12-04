"""v70be 第二批：素材闸门瘫痪、md 空正文、空标题、心跳。

ISOLATION: 不读真实库 / 真实 vault —— 每个用例用 tempfile.mkdtemp() 造独立 home，
           fixture 里设 SECOND_BRAIN_HOME 指向它，结束即丢弃。
           （grep 本文件不会出现 D:/ 开头的真实路径字面量。）

## 三条线索（交付总监实测，2026-11-27）

**证据 D — md 正文永远为空。**
`data/cache/review/2026-11-27-原来世间只有一门学科.md` 全文 358 字节，
`## 字幕/正文全文` 下面是空的，但 `items.raw_text` 有 63 字简介。
采集走 `need_transcript` 分支时正文故意留空（v64，防"正文变两次"），
配套的兜底没做到位 —— asr job 一旦不结束，md 永久空着。

**证据 E — 空标题本身也不该渲染。**
`inbox_doc.render()` 无条件输出 `## 字幕/正文全文`，空正文时留一个孤零零的
标题。同文件 OCR 段早就做到"空段落不渲染"，主正文段漏了。

**证据 F — 素材闸门被永久占用，整个采集功能瘫痪。**
`_claim_next()` 只要看到任何一条 `state='running'` 且带 item_id 的 job，
就只允许领取同一条素材的任务。item 7 卡 3.5 小时 → 这 3.5 小时里
**用户新贴的链接一个都不会被处理**。用户的感受是"采集功能坏了"。

每条用例都做过破坏性验证（撤掉修复 → 确认变红 → 恢复）。
"""

from __future__ import annotations

import os
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core import config as config_mod
from app.core.db import get_db, reset_db

_ENV_KEYS = (
    "SECOND_BRAIN_HOME",
    "SECOND_BRAIN_CONFIG",
    "SECOND_BRAIN_VAULT",
    "SECOND_BRAIN_DB",
)

_SINGLETONS = (
    ("app.services.ingest_service", "_ingest"),
    ("app.services.workbench_service", "_service"),
    ("app.services.media_service", "_media"),
    ("app.workers.queue", "_queue"),
)


def _reset() -> None:
    import importlib

    reset_db()
    for module_name, attr in _SINGLETONS:
        module = importlib.import_module(module_name)
        setattr(module, attr, None)
    config_mod.store.reload()


@pytest.fixture()
def fresh_db():
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    home = tempfile.mkdtemp(prefix="sb-v70be2-")
    (Path(home) / "vault").mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = home
    for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
        os.environ.pop(key, None)
    _reset()
    from app.core.db import get_db as _get
    from app.workers.queue import JobQueue

    q = JobQueue()
    try:
        yield q, _get()
    finally:
        q.stop()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _reset()


def _mk_item(db, title: str, status: str = "queued", raw_text: str = "") -> int:
    def _run(conn):
        cur = conn.execute(
            "INSERT INTO items (source_url, title, status, raw_text) VALUES (?, ?, ?, ?)",
            (f"file:{title}", title, status, raw_text),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _mk_job(
    db,
    item_id: int | None,
    kind: str = "asr",
    state: str = "pending",
    age_seconds: int = 0,
) -> int:
    ts = (datetime.now() - timedelta(seconds=age_seconds)).replace(
        microsecond=0
    ).isoformat()

    def _run(conn):
        cur = conn.execute(
            "INSERT INTO jobs(item_id, kind, state, priority, attempts, "
            "created_at, updated_at) VALUES (?,?,?,5,0,?,?)",
            (item_id, kind, state, ts, ts),
        )
        return int(cur.lastrowid)

    return int(db.write(_run))


def _job(db, job_id: int) -> dict:
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    assert row is not None
    return dict(row)


def _item(db, item_id: int) -> dict:
    row = db.query_one("SELECT * FROM items WHERE id = ?", (item_id,))
    assert row is not None
    return dict(row)


# ===========================================================================
# 证据 F：素材闸门不许被僵尸任务永久占用
# ===========================================================================


def test_stale_running_does_not_block_new_items(fresh_db) -> None:
    """一条超时无心跳的 running 不许挡住用户新提交的素材。

    这是"采集功能坏了、贴链接没反应"的最小复现：
    item A 的 job 卡了 3.5 小时，用户又交了 item B —— 旧实现永远领不到 B。

    破坏性验证：把 `_claim_next` 里闸门的 `AND COALESCE(updated_at,'') >= ?`
    去掉（只看 state='running'）→ 本用例红（返回 None）。
    """
    from app.workers.queue import STALE_RUNNING_SECONDS

    q, db = fresh_db
    stuck_item = _mk_item(db, "卡住的素材", status="extracting")
    new_item = _mk_item(db, "用户新贴的")
    stuck = _mk_job(
        db,
        stuck_item,
        state="running",
        age_seconds=STALE_RUNNING_SECONDS + 3600,  # 3.5 小时那种
    )
    # 现场就是 attempts=11：早就被回收过多次还不肯死（这才是真根因）
    db.write(lambda conn: conn.execute("UPDATE jobs SET attempts=11 WHERE id=?", (stuck,)))
    new_job = _mk_job(db, new_item, kind="extract", state="pending")

    claimed = q._claim_next()  # noqa: SLF001

    assert claimed is not None, "僵尸占着闸门 → 用户新贴的素材领不到，采集整个停摆"
    assert int(claimed["id"]) == new_job


def test_fresh_running_still_holds_the_gate(fresh_db) -> None:
    """有心跳的 running 照旧占闸门（别把串行语义改没了）。

    同一条素材内 extract→asr 必须串行；跨素材也串行（本机 CPU 推理）。
    这条防止上面那条修复走过头。
    """
    q, db = fresh_db
    a = _mk_item(db, "正在跑的", status="extracting")
    b = _mk_item(db, "排队的")
    _mk_job(db, a, state="running", age_seconds=0)  # 刚更新过 → 有心跳
    _mk_job(db, a, kind="extract", state="pending")
    _mk_job(db, b, kind="extract", state="pending")

    claimed = q._claim_next()  # noqa: SLF001
    assert claimed is not None
    assert int(claimed["item_id"]) == a, "正在跑的素材还有任务时不许换素材"


def test_claim_evicts_stale_gate_holder_immediately(fresh_db) -> None:
    """僵尸占闸时，同一轮 `_claim_next` 就地把它让开（不等下一分钟）。

    `reclaim_stale_running` 只在空闲 tick 跑（约 1 分钟一次），而闸门是
    每次领取都读的 —— 那一分钟里用户贴的链接全都进不来。

    破坏性验证：把 `_claim_next` 里的 `self._evict_stale_gate_holders(conn)`
    删掉 → 本用例红（僵尸仍是 running）。
    """
    from app.workers.queue import STALE_RUNNING_SECONDS

    q, db = fresh_db
    item = _mk_item(db, "占闸的僵尸", status="extracting")
    zombie = _mk_job(
        db, item, state="running", age_seconds=STALE_RUNNING_SECONDS + 600
    )
    # 已经被回收过一次（attempts=1）→ 再卡住就该判死，不能靠"放回 pending"
    # 敷衍：它 id 更小，下一轮又会先被领到，用户新贴的素材照样排在后面。
    db.write(lambda conn: conn.execute("UPDATE jobs SET attempts=1 WHERE id=?", (zombie,)))

    q._claim_next()  # noqa: SLF001

    row = _job(db, zombie)
    assert row["state"] == "failed", (
        f"反复卡住的僵尸必须判死让出闸门，实际仍是 {row['state']}"
    )
    assert _item(db, item)["status"] == "extract_failed"


def test_health_check_reports_zombie_gate_holder(fresh_db, caplog) -> None:
    """**僵尸占闸**必须告警（原来完全没有，只能翻库才发现）。

    ## v71l（2026-11-30）把这条测试的前提改对了

    旧版造的是 `age_seconds=0`（占闸的 job **有心跳**），然后断言"必须报
    ERROR"。但那正是**正常串行**场景 —— 前一条素材还在跑，后面的排队等它，
    这是设计语义，不是故障。按旧断言，用户一天会看到 85 条 ERROR
    （实测日志就是如此），真问题反而被淹没。

    现在只有「占闸的 job 已经没心跳」才算异常。本用例造一条**超时无心跳**
    的 running job 来验告警仍然有效。

    破坏性验证：把 health_check 里 `not live` 那个条件去掉 → 本用例红。
    """
    q, db = fresh_db
    a = _mk_item(db, "僵尸占闸的", status="extracting")
    b = _mk_item(db, "在等的")
    # 远超心跳阈值 → 判定为僵尸
    _mk_job(db, a, state="running", age_seconds=7200)
    _mk_job(db, b, kind="extract", state="pending")

    with caplog.at_level("ERROR", logger="app.workers.queue"):
        report = q.health_check()

    assert report["running"] == 1
    assert report["problems"], "僵尸占着闸门、后面的在等，必须报出来"
    assert any("在等" in p or "闸门" in p for p in report["problems"])
    assert any("[队列告警]" in r.message for r in caplog.records), "必须落 ERROR 日志"


def test_health_check_quiet_when_serial_queueing(fresh_db, caplog) -> None:
    """**正常串行排队不许报 ERROR**（v71l）。

    前一条素材正在跑（有心跳），后面几条排队 —— 这就是闸门的正常语义。
    旧实现把它打成 ERROR，全日志 85 条，属于把正常工作态伪装成故障。
    """
    q, db = fresh_db
    a = _mk_item(db, "正在跑", status="extracting")
    b = _mk_item(db, "排队的")
    _mk_job(db, a, state="running", age_seconds=0)  # 有心跳
    _mk_job(db, b, kind="extract", state="pending")

    with caplog.at_level("ERROR", logger="app.workers.queue"):
        report = q.health_check()

    assert report["problems"] == [], f"正常串行被误报成故障：{report['problems']}"
    assert not [r for r in caplog.records if r.levelname == "ERROR"], (
        "正常排队不该产生 ERROR 日志"
    )


def test_health_check_quiet_when_healthy(fresh_db) -> None:
    """正常状态（1 条在跑、等的都是同一条素材）不许误报。"""
    q, db = fresh_db
    a = _mk_item(db, "正在跑", status="extracting")
    _mk_job(db, a, state="running", age_seconds=0)
    _mk_job(db, a, kind="extract", state="pending")

    report = q.health_check()
    assert report["problems"] == [], f"健康状态误报：{report['problems']}"


def test_health_check_flags_concurrent_running(fresh_db) -> None:
    """running 数 > 1 就是异常（闸门保证同一时刻最多一条）。"""
    q, db = fresh_db
    a = _mk_item(db, "甲")
    b = _mk_item(db, "乙")
    _mk_job(db, a, state="running", age_seconds=0)
    _mk_job(db, b, state="running", age_seconds=0)

    report = q.health_check()
    assert any("同时在跑" in p for p in report["problems"])


# ===========================================================================
# 心跳：长阻塞阶段不许被判僵尸
# ===========================================================================


def test_keepalive_refreshes_updated_at(fresh_db) -> None:
    """`keepalive()` 期间定时刷 updated_at（yt-dlp 下载没有进度回调）。

    为什么（30 分钟阈值会误杀的真实原因）：yt-dlp `timeout=900`，走代理
    回退跑两次 ≈ 30 分钟，期间一次都不写库 → 判据看到的就是"它死了"。

    破坏性验证：把 `_loop` 里的 `touch_item` 调用删掉 → 本用例红。
    """
    from app.workers.queue import STALE_RUNNING_SECONDS

    q, db = fresh_db
    item = _mk_item(db, "下载中的", status="extracting")
    job = _mk_job(db, item, state="running", age_seconds=STALE_RUNNING_SECONDS - 5)
    before = _job(db, job)["updated_at"]

    with q.keepalive(item, "下载中", interval=5):
        # 心跳间隔下限 5 秒，等一轮多一点。用轮询代替死等。
        for _ in range(80):
            if _job(db, job)["updated_at"] > before:
                break
            time.sleep(0.1)

    assert _job(db, job)["updated_at"] > before, (
        "长阻塞阶段必须有心跳，否则慢网大文件会被当成僵尸"
    )


def test_keepalive_does_not_touch_progress(fresh_db) -> None:
    """心跳只续命，**不改进度** —— 条子凭空前进会让用户以为在正常推进。"""
    q, db = fresh_db
    item = _mk_item(db, "下载中的", status="extracting")
    job = _mk_job(db, item, state="running", age_seconds=0)
    db.write(
        lambda conn: conn.execute("UPDATE jobs SET progress=0.43 WHERE id=?", (job,))
    )

    q.touch_item(item, "下载中")

    row = _job(db, job)
    assert float(row["progress"]) == pytest.approx(0.43), "心跳不许动进度"


def test_keepalive_stops_thread_on_exit(fresh_db) -> None:
    """退出后线程必须真的停（`dispose` 要到达静止，别留野线程刷库）。"""
    q, db = fresh_db
    item = _mk_item(db, "下载中的", status="extracting")
    _mk_job(db, item, state="running", age_seconds=0)

    import threading

    with q.keepalive(item, "下载中", interval=5) as ka:  # noqa: SLF001
        assert ka._thread is not None and ka._thread.is_alive()  # noqa: SLF001

    time.sleep(0.1)
    assert ka._thread is None, "退出后必须摘掉线程引用"
    alive = [t for t in threading.enumerate() if t.name == "sb-keepalive"]
    assert not alive, "keepalive 线程泄漏"


def test_keepalive_noop_without_item(fresh_db) -> None:
    """没有 item_id（后台任务）时心跳直接跳过，不起线程。"""
    q, db = fresh_db
    with q.keepalive(None, "后台") as ka:  # noqa: SLF001
        assert ka._thread is None  # noqa: SLF001


def test_keepalive_stale_thread_cannot_refresh(fresh_db) -> None:
    """被回收过的旧线程心跳也要失效（token 校验同样管这一条）。"""
    q, db = fresh_db
    item = _mk_item(db, "被重跑过", status="extracting")
    job = _mk_job(db, item, state="running", age_seconds=1000)
    db.write(lambda conn: conn.execute("UPDATE jobs SET worker_token='tok-new' WHERE id=?", (job,)))
    before = _job(db, job)["updated_at"]

    q._local.token = "tok-old"  # noqa: SLF001
    q.touch_item(item, "下载中")
    q._local.token = None  # noqa: SLF001

    assert _job(db, job)["updated_at"] == before, "旧线程不许续命"


# ===========================================================================
# 证据 E：md 空正文不许留空标题
# ===========================================================================


def test_empty_transcript_renders_placeholder_not_empty_heading() -> None:
    """主正文为空 → 写占位说明，而不是一个孤零零的 `## 字幕/正文全文`。

    破坏性验证：把 `render()` 改回 `f"## {HEADING_MAIN}\\n{transcript}"`
    → 本用例红（占位不在输出里）。
    """
    from app.services.ingest import inbox_doc as D

    out = D.AInboxDoc(title="空正文", transcript="", source="https://x").render()

    assert D.PLACEHOLDER_PENDING in out, "空正文必须有占位说明，不能只留空标题"
    assert "## 字幕/正文全文\n\n" not in out, "不许出现标题紧跟空行的形状"
    # 说明要能指导下一步
    assert "重试" in out or "手动" in out


def test_placeholder_parses_back_to_empty() -> None:
    """占位读回成空正文 —— 否则它会被当成真实内容污染字数/摘要/向量。

    破坏性验证：把 `parse()` 里 `if doc.transcript.strip() == PLACEHOLDER...`
    那段删掉 → 本用例红。
    """
    from app.services.ingest import inbox_doc as D

    doc = D.AInboxDoc(title="t", transcript="", source="https://x")
    out = doc.render()
    back = D.AInboxDoc.parse(out)

    assert back.transcript == "", f"占位必须还原成空串，实际 {back.transcript!r}"
    assert back.render() == out, "parse→render 必须幂等"


def test_placeholder_not_duplicated_when_transcript_arrives() -> None:
    """真转写到了就整体替换，占位不许残留。"""
    from app.services.ingest import inbox_doc as D

    doc = D.AInboxDoc(title="t", transcript="", source="https://x")
    first = doc.render()
    doc2 = D.AInboxDoc.parse(first)
    doc2.with_transcript("- [00:00] 真正文")
    second = doc2.render()

    assert "真正文" in second
    assert D.PLACEHOLDER_PENDING not in second, "占位必须被替换掉"


def test_existing_transcript_untouched_by_placeholder_logic() -> None:
    """有真正文时渲染完全不变（不能因为加了占位把老文档改写）。"""
    from app.services.ingest import inbox_doc as D

    src = "# 原始内容：t\n\n## 字幕/正文全文\n真正文\n\n## 来源\nhttps://x\n"
    assert D.AInboxDoc.parse(src).render() == src


# ===========================================================================
# 证据 D：失败/待采集路径要把 raw_text 已有内容写进 md
# ===========================================================================


def test_pending_intro_includes_brief_and_disclaimer() -> None:
    """采集阶段写进 md 的临时正文 = 简介 + 明确的"未取到字幕"说明。

    为什么不能写空串：asr 一旦不结束，md 就永久空着（证据 D 的真实产物
    全文 358 字节、正文空）。
    为什么不能只写简介：用户会以为那是完整正文。
    """
    from app.workers.pipeline import _pending_intro

    out = _pending_intro("UP主：某某某\n一句简介")
    assert "UP主：某某某" in out
    assert "未取到字幕" in out, "必须说清这不是完整正文"
    assert "重新采集" in out or "手动补" in out, "要给出下一步"


def test_pending_intro_empty_text_returns_empty() -> None:
    """没有简介 → 交空串，让 `inbox_doc` 的占位说明接管（不留空标题）。"""
    from app.workers.pipeline import _pending_intro

    assert _pending_intro("") == ""
    assert _pending_intro("   \n ") == ""


def test_back_to_pending_writes_raw_text_into_md(fresh_db) -> None:
    """转写失败退回待采集时，把 raw_text 里的简介写进 md 正文。

    真实现场：md 正文空着，而 raw_text 有 63 字（UP主+简介）。
    用户宁可看到"63 字 + 一句说明"，也不想看到空标题。

    破坏性验证：把 `_back_to_pending` 里的 `_flush_raw_text_to_inbox(item_id)`
    删掉 → 本用例红（md 正文仍是空的）。
    """
    from app.core import vault
    from app.services.ingest_service import get_ingest_service
    from app.workers.pipeline import _back_to_pending

    q, db = fresh_db
    item = _mk_item(db, "原来世间只有一门学科", status="extracting")
    brief = "UP主：某某某\n这是视频简介的 63 个字。"
    db.write(lambda conn: conn.execute("UPDATE items SET raw_text=? WHERE id=?", (brief, item)))

    # 造一份"正文为空"的 md（复现证据 D 的形状）
    home = Path(os.environ["SECOND_BRAIN_HOME"])
    md = home / "cache" / "review" / "2026-11-27-原来世间只有一门学科.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    from app.services.ingest import inbox_doc as D

    body = D.AInboxDoc(
        title="原来世间只有一门学科", transcript="", source="https://www.bilibili.com/video/BV1"
    ).render()
    vault.write_note_atomic(
        md,
        D.default_frontmatter(
            url="https://www.bilibili.com/video/BV1",
            platform="bilibili",
            extractor="bilibili",
            asr=False,
            screenshots=None,
            staged=True,
            captured_at="2026-11-27T16:34:00",
        ),
        body,
    )
    get_ingest_service().update_item(item, inbox_path=md.as_posix())

    _back_to_pending(item, "转写结果为空")

    note = vault.read_note(md)
    assert note is not None
    doc = D.AInboxDoc.parse(note.body)
    assert "UP主：某某某" in doc.transcript, (
        "退回待采集时没把 raw_text 写进 md —— 用户看到的还是空正文（证据 D）"
    )
    assert "未取到字幕" in doc.transcript, "要标注这不是完整正文"
    assert note.frontmatter.get("transcript_partial") is True
    assert _item(db, item)["status"] == "extract_failed"


def test_back_to_pending_does_not_overwrite_real_transcript(fresh_db) -> None:
    """md 里已有真正文时，一个字都不许动（只增不减）。"""
    from app.core import vault
    from app.services.ingest import inbox_doc as D
    from app.services.ingest_service import get_ingest_service
    from app.workers.pipeline import _back_to_pending

    q, db = fresh_db
    item = _mk_item(db, "有真正文的", status="extracting")
    db.write(lambda conn: conn.execute("UPDATE items SET raw_text='一句无关简介' WHERE id=?", (item,)))

    home = Path(os.environ["SECOND_BRAIN_HOME"])
    md = home / "cache" / "review" / "有正文.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    body = D.AInboxDoc(
        title="有真正文的", transcript="- [00:00] 这是上一次转写留下的真正文", source="https://x"
    ).render()
    vault.write_note_atomic(md, {"type": "inbox", "status": "extracting"}, body)
    get_ingest_service().update_item(item, inbox_path=md.as_posix())

    _back_to_pending(item, "某个收尾错误")

    note = vault.read_note(md)
    assert note is not None
    doc = D.AInboxDoc.parse(note.body)
    assert "上一次转写留下的真正文" in doc.transcript
    assert "一句无关简介" not in doc.transcript, "已有真正文时不许拿简介覆盖"


def test_back_to_pending_survives_missing_md(fresh_db) -> None:
    """md 不存在 / 路径为空 → 不许抛，"退回待采集"本身必须成功。"""
    from app.workers.pipeline import _back_to_pending

    q, db = fresh_db
    item = _mk_item(db, "没有 md 的", status="extracting")
    db.write(lambda conn: conn.execute("UPDATE items SET raw_text='简介' WHERE id=?", (item,)))

    _back_to_pending(item, "失败原因")

    assert _item(db, item)["status"] == "extract_failed"


def test_back_to_pending_keeps_ocr_and_user_sections(fresh_db) -> None:
    """写简介进主正文时，OCR 段和用户自己加的段必须保留。

    走 `AInboxDoc` 而不是拼字符串的原因就在这里 —— 拼字符串会像批次 3
    那样把别的段吃掉。
    """
    from app.core import vault
    from app.services.ingest import inbox_doc as D
    from app.services.ingest_service import get_ingest_service
    from app.workers.pipeline import _back_to_pending

    q, db = fresh_db
    item = _mk_item(db, "多段的", status="extracting")
    db.write(lambda conn: conn.execute("UPDATE items SET raw_text='简介内容' WHERE id=?", (item,)))

    home = Path(os.environ["SECOND_BRAIN_HOME"])
    md = home / "cache" / "review" / "多段.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    doc = D.AInboxDoc(title="多段的", transcript="", source="https://x")
    doc.with_ocr("第一帧\n第二帧")
    doc.extra = [("我的笔记", "这是我自己写的")]
    vault.write_note_atomic(md, {"type": "inbox"}, doc.render())
    get_ingest_service().update_item(item, inbox_path=md.as_posix())

    _back_to_pending(item, "失败")

    note = vault.read_note(md)
    assert note is not None
    back = D.AInboxDoc.parse(note.body)
    assert back.ocr == "第一帧\n第二帧", "OCR 段被吃掉了"
    assert back.extra == [("我的笔记", "这是我自己写的")], "用户段落被吃掉了"


# ===========================================================================
# md frontmatter 与 DB items.status 不许分叉
# ===========================================================================


def test_update_inbox_body_empty_text_does_not_stamp_extracted(fresh_db) -> None:
    """空正文时**不许**把 md 的 status 硬写成 `extracted`。

    ## 现象（运维在 item 7 上实测到的分叉）

    抢救脚本调 `_update_inbox_body(7, title, "")`（text 是空串），结果：
        md frontmatter status = 'extracted'   ← 被硬写的
        md 正文章节            = 0 字符
        DB items.status        = 'extract_failed'
    于是 **md 说"已采集"、库说"采集失败"**。`reindex` 以 md 为准，
    下一轮重建会把这条从失败组"复活"成已采集 —— 而正文是空的。

    破坏性验证：把 `fm["status"] = "extracted"` 的无条件赋值改回去
    → 本用例红（md status 变成 extracted）。
    """
    from app.core import vault
    from app.services.ingest import inbox_doc as D
    from app.services.ingest_service import get_ingest_service

    q, db = fresh_db
    item = _mk_item(db, "空正文的", status="extract_failed")

    home = Path(os.environ["SECOND_BRAIN_HOME"])
    md = home / "cache" / "review" / "t.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    body = D.AInboxDoc(title="空正文的", transcript="", source="https://x").render()
    vault.write_note_atomic(md, {"type": "inbox", "status": "extracting"}, body)
    get_ingest_service().update_item(item, inbox_path=md.as_posix())

    get_ingest_service()._update_inbox_body(item, "空正文的", "")  # noqa: SLF001

    note = vault.read_note(md)
    assert note is not None
    assert note.frontmatter.get("status") != "extracted", (
        "空正文被标成 extracted —— md 会和库里的 extract_failed 分叉，"
        "reindex 时这条会被从失败组复活"
    )
    assert D.AInboxDoc.parse(note.body).transcript == ""


def test_update_inbox_body_with_text_still_stamps_extracted(fresh_db) -> None:
    """有正文时照旧标 extracted（修的是空正文那一支，别改坏正常路径）。"""
    from app.core import vault
    from app.services.ingest import inbox_doc as D
    from app.services.ingest_service import get_ingest_service

    q, db = fresh_db
    item = _mk_item(db, "有正文的", status="extracting")

    home = Path(os.environ["SECOND_BRAIN_HOME"])
    md = home / "cache" / "review" / "t2.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    vault.write_note_atomic(
        md, {"type": "inbox", "status": "extracting"}, D.AInboxDoc(title="t").render()
    )
    get_ingest_service().update_item(item, inbox_path=md.as_posix())

    get_ingest_service()._update_inbox_body(item, "有正文的", "真正的正文")  # noqa: SLF001

    note = vault.read_note(md)
    assert note is not None
    assert note.frontmatter.get("status") == "extracted"
    assert D.AInboxDoc.parse(note.body).transcript == "真正的正文"


# ===========================================================================
# "有正文"不等于 strip() 非空 —— 占位符不许被标成已采集
# ===========================================================================


@pytest.mark.parametrize(
    "placeholder",
    [
        "（等待本地视频转写）",          # items.py 上传后先写的
        "（本视频确实没有字幕，正文仅为简介）",  # bilibili.py 拿不到字幕时写的
        "（尚未取到字幕/正文）",          # inbox_doc.PLACEHOLDER_PENDING 首句
        "",
        "   \n\t  ",
    ],
)
def test_placeholder_body_does_not_stamp_extracted(fresh_db, placeholder) -> None:
    """占位正文**不许**把 md 标成 extracted。

    ## 为什么只判 `strip()` 不够（运维提醒的边界）

    「有正文」不等于「`strip()` 非空」。采集链路上有三处会写占位：
      · `items.py` 上传后先写「（等待本地视频转写）」，等 ASR 覆盖；
      · `bilibili.py` 拿不到字幕时写「（本视频确实没有字幕，正文仅为简介）」；
      · `inbox_doc.PLACEHOLDER_PENDING`（转写未完成的说明）。

    这些 `strip()` 都非空，但一个字的用户内容都没有。只判 `strip()` 的话
    它们会被标成 `extracted` —— 与"什么都没采到"的事实相反，reindex 时
    这条会被当成功案例。

    破坏性验证：把判据改回 `if (text or "").strip():` → 前三条红
    （空串/空白两条会通过，因为它们 strip 后确实为空）。
    """
    from app.core import vault
    from app.services.ingest import inbox_doc as D
    from app.services.ingest_service import get_ingest_service

    q, db = fresh_db
    item = _mk_item(db, "占位的", status="extracting")

    home = Path(os.environ["SECOND_BRAIN_HOME"])
    md = home / "cache" / "review" / f"ph{abs(hash(placeholder))}.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    vault.write_note_atomic(
        md, {"type": "inbox", "status": "extracting"}, D.AInboxDoc(title="t").render()
    )
    get_ingest_service().update_item(item, inbox_path=md.as_posix())

    get_ingest_service()._update_inbox_body(item, "占位的", placeholder)  # noqa: SLF001

    note = vault.read_note(md)
    assert note is not None
    assert note.frontmatter.get("status") != "extracted", (
        f"占位正文 {placeholder!r} 被标成 extracted —— 与'什么都没采到'的事实相反"
    )
    assert note.frontmatter.get("placeholder_body") is True, (
        "要标记出来，让 reindex/界面对账能区分'真内容'和'还没到'"
    )


def test_is_placeholder_text_keeps_real_content() -> None:
    """真正文与时间轴正文**不许**被误判成占位（两道判据都不能过激）。"""
    from app.services.ingest.inbox_doc import is_placeholder_text

    real = [
        "原来世间只有一门学科，原来语文和数学有着相同的逻辑内核，文科和理科也有着一致的学习方法。",
        "- [00:00] 一句\n- [00:05] 两句",
        "UP主：某某某\n这是视频简介的六十三字，内容足够识别出这条素材是什么。",
    ]
    for text in real:
        assert not is_placeholder_text(text), f"真正文被误判成占位：{text[:30]!r}"


def test_is_placeholder_text_catches_known_and_short() -> None:
    """占位与纯标点要判出来（两道判据：已知清单 + 长度兜底）。"""
    from app.services.ingest.inbox_doc import is_placeholder_text

    for text in (
        "（等待本地视频转写）",
        "(等待本地视频转写）",
        "（本视频确实没有字幕，正文仅为简介）",
        "（尚未取到字幕/正文）",
        "",
        "   ",
        "（ ）。",  # 纯标点，没有实质字符
    ):
        assert is_placeholder_text(text), f"没判出占位：{text!r}"


def test_flush_raw_text_overrides_upload_placeholder(fresh_db) -> None:
    """md 里是「（等待本地视频转写）」占位时，失败退回仍要补进简介。

    只判 `strip()` 的话那个占位会被当成"已有真正文"，简介永远补不进去 ——
    用户看到的是一个"等待转写"的占位，而不是已经抓到的简介。

    破坏性验证：把 `_flush_raw_text_to_inbox` 的判据改回 `doc.transcript.strip()`
    → 本用例红（简介没写进去）。
    """
    from app.core import vault
    from app.services.ingest import inbox_doc as D
    from app.services.ingest_service import get_ingest_service
    from app.workers.pipeline import _back_to_pending

    q, db = fresh_db
    item = _mk_item(db, "占位待补的", status="extracting")
    db.write(
        lambda conn: conn.execute(
            "UPDATE items SET raw_text='UP主：某某某\n一句简介' WHERE id=?", (item,)
        )
    )

    home = Path(os.environ["SECOND_BRAIN_HOME"])
    md = home / "cache" / "review" / "phflush.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    # 上传后立即写入的占位（真实形状）
    body = D.AInboxDoc(
        title="占位待补的", transcript="（等待本地视频转写）", source="https://x"
    ).render()
    vault.write_note_atomic(md, {"type": "inbox", "status": "extracting"}, body)
    get_ingest_service().update_item(item, inbox_path=md.as_posix())

    _back_to_pending(item, "转写失败")

    note = vault.read_note(md)
    assert note is not None
    transcript = D.AInboxDoc.parse(note.body).transcript
    assert "UP主：某某某" in transcript, "占位挡住了简介回填 —— 用户看到的还是'等待转写'"
    assert "未取到字幕" in transcript


# ===========================================================================
# 文件级隔离护栏：本文件必须不碰真实库/真实 vault
# ===========================================================================


def test_file_does_not_reference_real_paths() -> None:
    """本文件里**不许**出现真实数据目录的字面量。

    为什么要有这条：我在 docstring 里声明了 `ISOLATION: 不读真实库`，
    而声明是会过期的 —— 以后谁往这里加一个"用真实库跑一遍更可靠"的用例，
    声明就变成假话，而且没人会发现（md5 变了也说不清是谁动的）。

    所以把声明变成可执行断言：扫本文件源码，出现真实路径就红。

    这不是形式主义：team-lead 明确说过他要靠 grep 区分
    「读了真实库」和「改了真实库」，机器能查的事不该靠人记。
    """
    import re
    from pathlib import Path

    src = Path(__file__).read_text(encoding="utf-8")
    # 只扫代码，跳过 docstring/注释里的举例（那是在讲历史，不是真的访问）
    code_lines = []
    in_doc = False
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.count('"""') == 1:
            in_doc = not in_doc
            continue
        if in_doc or stripped.startswith("#"):
            continue
        code_lines.append(line)
    code = "\n".join(code_lines)

    forbidden = [
        r"D:[\\/]",                 # 盘符绝对路径
        r"SecondBrain[\\/]data",     # 真实数据目录
        r"secondbrain\.db",           # 真实库文件名
    ]
    for pattern in forbidden:
        hit = re.search(pattern, code)
        assert hit is None, (
            f"本文件声明了 ISOLATION（不读真实库），但代码里出现真实路径模式 "
            f"{pattern!r}：{hit.group(0) if hit else ''!r}。"
            f"如果确实要读真实数据，请改掉 docstring 的声明并在报告里说明。"
        )


def test_placeholder_semantics_not_merged_with_rescue_script() -> None:
    """`inbox_doc.is_placeholder_text` 与救援脚本的判据**语义不同，不许合并**。

    ## 为什么要有这条（运维提出"收口成一处"时我核出来的）

    两个实现的差异是**必须保留**的：

    | 输入 | inbox_doc.is_placeholder_text | rescue 脚本 is_placeholder |
    |---|---|---|
    | `""`（空正文） | True | **False** |
    | 占位文案 | True | True |

    救援脚本要区分：占位符 → 跳过不插（从没转写成功）；空正文 → 保留记录
    但 status 压回 queued（采集真跑过，只是没拿到内容）。合并的话后者
    会被当占位符跳过 —— 用户本来能"重新采集"的条目凭空消失。

    另外那脚本刻意零 app 依赖（它就是要在 app 起不来时用）。

    本用例直接跑脚本里的函数验证差异真的存在。脚本没导入也能过（skip）。
    """
    import importlib.util
    from pathlib import Path

    from app.services.ingest.inbox_doc import is_placeholder_text

    script = (
        Path(__file__).resolve().parent.parent.parent
        / "scripts"
        / "rescue_items_from_md.py"
    )
    if not script.is_file():
        pytest.skip("救援脚本不在预期位置")

    spec = importlib.util.spec_from_file_location("_rescue_probe", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 空正文：本函数 True（"没有实质内容"），脚本 False（"空 ≠ 占位符"）
    assert is_placeholder_text("") is True
    assert mod.is_placeholder("") is False, (
        "救援脚本把空正文判成了占位符 —— 那些条目会被跳过而不是压回 queued"
    )

    # 占位文案：本函数必须全部判出（含全半角混用）
    for ph in ("（等待本地视频转写）", "(等待本地视频转写)", "(等待本地视频转写）"):
        assert is_placeholder_text(ph) is True, f"本函数漏判：{ph}"

    # 救援脚本的覆盖度**单独记录，不作为本函数的断言**：
    # 实测它有 4 个漏判（全半角混用两种 + 两类新占位文案）。
    # 那是他的文件、他维护，我通过消息报告，不在别人的用例里钉别人的 bug
    # —— 否则会挡他的提交，而修法该由他决定。

    # 救援脚本必须保持零 app 依赖（它就是要在 app 起不来时跑）
    src = script.read_text(encoding="utf-8")
    assert "from app" not in src and "import app" not in src, (
        "救援脚本引入了 app 依赖 —— 它会在最需要用的时候导入失败"
    )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
