"""工作区服务（采集 + 队列合并后的实时状态）。

把「采集任务」和「解析队列」的状态统一成一份数据：
每条任务给出 **当前阶段 / 进度 / 成败**，前端据此画实时状态表。
"""

from __future__ import annotations

import copy
import time as _time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import get_config
from app.core.db import get_db

# v61 轮询优化：snapshot 短缓存。顶栏 5s 轮询 + 状态页可能同时请求，
# 1.2s 内复用结果，避免同一瞬间重复遍历 items 查库。命中返回副本。
_SNAP_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
#: 缓存键：只有一份全量（v70u）。以前按 limit 分键，导致同一数据算多遍。
_SNAP_ALL = "all"
#: 一次算多少条（覆盖前端最大的 limit=200，留足余量）
_SNAP_MAX = 500
_SNAP_TTL = 1.2

# status → (阶段标签, 进度, 状态色)
#
# v31：新增 raw_ready（原文就绪）。
# 采集区的定位是「经济工具拿原文」——抓完/转写完就停在这儿，
# **不再自动跑 AI**。所以"原文就绪"是采集链路的**终点**，
# 进度条到 100%（绿），而不是 45% 一路卡在"run"状态。
STAGE_MAP: dict[str, tuple[str, float, str]] = {
    "queued": ("排队中", 0.05, "wait"),
    "extracting": ("抓取原文", 0.25, "run"),
    # v70i（用户 2026-11-23 第三次强调，语义终于定死）：
    #
    #   「等待」  = 所有**正在排队**的任务
    #   「进行中」= 所有**正在进行中**的任务
    #   「已完成」= 所有进行中的任务**成功结束**后
    #   「失败」  = 以上任意过程中**中断**
    #
    # 所以 `extracted`（转写完成）必须归 `done` —— 它的任务确实成功结束了。
    # v70f 曾把它改成 `wait`（理由是"还要等用户点审阅"），结果它跑到
    # 「等待」筛选里，而它明明进度 100%、写着"转写完成·待审阅"，
    # 用户直接指出「转写完成的应该和 AI 总结完成的一样放在【已完成】」。
    #
    # 「待审阅」这个业务提醒不塞进 state 四分类里，由前端另算
    # （`status == 'extracted'`），否则两套语义必然再打架一次。
    "extracted": ("转写完成", 1.0, "done"),
    "raw_ready": ("原文就绪", 1.0, "done"),
    "ai_processing": ("AI 总结中", 0.75, "run"),
    "pending_review": ("待你核准", 1.0, "done"),
    "reviewed": ("已入库", 1.0, "done"),
    "extract_failed": ("抓取失败", 1.0, "fail"),
    "ai_failed": ("总结失败", 1.0, "fail"),
}

# 阶段序号（阶段尺专用，**不是前端 chip 集合**）。
# 前端 taskStages.js 的 STAGES 只有六组，不含 ai_processing；
# 这里保留它只为状态页在极短窗口抓到该状态时仍有标签/进度。
STAGE_ORDER = [
    "queued",
    "extracting",
    "extracted",
    "raw_ready",
    "ai_processing",
    "pending_review",
    "reviewed",
]


def _audio_exists(path: Any) -> bool:
    """`audio_path` 字段指向的文件是否真的存在（v70bd）。

    为什么不只看字段非空：`audio_path` 可能是悬空路径 ——
    用户手工删了文件、换机器拷了库、或者旧版本清理逻辑没跑到。
    这时界面会出现「听音频」按钮，点了 404，用户以为功能坏了。

    只读 `is_file()`，不抛错（路径畸形也当没有）。
    """
    p = str(path or "").strip()
    if not p:
        return False
    try:
        return Path(p).is_file()
    except OSError:
        return False


def _count_waiting_review(states: list[dict[str, Any]]) -> int:
    """「待审阅」该数多少条 —— **与审阅区队列同源**（v71ar，用户 2026-12-03）。

    ## 用户原话

    「待审阅只增不减，在审阅通过后要减去」

    ## 为什么之前不减

    这里原来用 `_count_reviewable()`，它按 `_REVIEW_QUEUE_STATUSES`
    **白名单**算，而那白名单含 `pending_review`。于是：

      · 审阅通过 → 条目从 `extracted` 变成 `pending_review`
      · 白名单仍然包含 `pending_review` → `stats.review` **不减**
      · 而「待手核」分组也数 `pending_review` → **同一条被数两次**

    用户看到的就是「待审阅 7 一直不减，待手核同时还 +1」。

    ## v71ar 修正

    v71u 之后白名单已去掉 `pending_review` / `ai_failed`，只剩
    `extracted` + `extract_failed`。于是「只数 extracted」会漏掉
    抓取失败的条目 —— 任务栏 3、审阅区徽标 5，用户再一次看到"数目对不上"。
    审阅区本来就把两者都列出来（失败项带处置提示），所以这里直接复用
    同一张白名单；审阅通过后转 `pending_review`，两边同时 -1。
    """
    return _count_reviewable(states)


def _count_reviewable(states: list[dict[str, Any]]) -> int:
    """「待审阅」该数多少条 —— **必须与审阅区队列同源**（v70ba）。

    ## 为什么不能再自己写一遍

    用户 2026-11-27 第二次报「上下对不上」：任务栏「8 待审阅」、
    审阅区徽标「3 篇」。两边算法不同：

    | 位置 | 算法 |
    |---|---|
    | 任务栏（这里） | 只数 `status == 'extracted'` |
    | 审阅区队列 | 白名单（含 extracting / queued / *_failed） |

    转写进行中时必然对不上：已经转完的算进"待审阅"，
    而审阅区把**正在转的**也列出来了。

    现在直接复用 `_REVIEW_QUEUE_STATUSES` —— 单一事实来源。
    以后谁改白名单，两处自动一致；不可能再出现"两套数字"。
    """
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    allowed = set(_REVIEW_QUEUE_STATUSES)
    return sum(1 for s in states if s.get("status") in allowed)


def _slice_snapshot(full: dict[str, Any], limit: int) -> dict[str, Any]:
    """把全量快照裁到 limit 条（v70u）。

    stats 是基于**全量**算的（总数/待审阅等），切片只影响 items 列表长度 ——
    这正是我们想要的：任务栏看统计用全量，列表页最多显示 N 条。
    """
    items = full.get("items") or []
    if len(items) <= limit:
        return full
    out = dict(full)
    out["items"] = items[:limit]
    return out


class WorkbenchService:
    """工作区实时状态。"""

    def __init__(self) -> None:
        self.db = get_db()

    # -- 单条状态 ---------------------------------------------------------
    def item_state(
        self,
        item: dict[str, Any],
        queue_ctx: dict[str, Any] | None = None,
        job: dict[str, Any] | None = None,
        jobs_by_item: dict[int, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """单条素材的界面状态。

        `queue_ctx` 由 `snapshot()` 算一次传进来（批次 4）—— 排队位置是
        **全局**信息，逐条去查会变成 N 次全表扫描，而任务栏每 2 秒就打一次。

        `jobs_by_item` 由 snapshot 批量预取（v58 / T2.6）—— 原来每条素材
        都单独查一次最新 job（500 条 = 500 次查询），现在一次 GROUP BY 搞定。
        `job` 参数是老调用方显式传单条的用法，优先级更高。
        """
        status = str(item.get("status") or "queued")
        label, progress, color = STAGE_MAP.get(status, (status, 0.1, "wait"))

        # 已转写（asr=1）说明机器侧真的跑完了。
        #
        # v70i：文案写成「转写完成 · 待审阅」—— 前半句是对**任务状态**的
        # 诚实描述（确实成功了，所以在「已完成」筛选里），后半句是给用户的
        # 提醒（还要去审阅区点通过）。颜色用 done，因为任务本身没有中断。
        if status == "extracted" and int(item.get("asr") or 0) == 1:
            label = "转写完成 · 待审阅"
            progress = 1.0

        # v70m（用户 2026-11-24）：「原文件被删了，这里没更新，【审阅】和
        # 【核准】都该对文件的存在状态进行同步，至少通过【刷新】按钮能起作用」。
        #
        # 实测他的库：id=1/2/3 的 A 层 md 已经被删，但 status 还是
        # raw_ready / reviewed，界面照旧显示「已入 A 层」正面状态，
        # 只有在读正文时才报「条目不存在」—— 两个地方自相矛盾。
        #
        # 这里统一标出来：md 路径有值但文件不存在 → 额外带 `md_missing`
        # 标记，前端据此显示「文件已被删除」并允许一键清理。
        # **不改状态机**：状态仍是原值（用户可能只是临时移走文件，
        # 擅自改成失败反而更糟），只把事实告诉界面。
        md_path = str(item.get("inbox_path") or "").strip()
        from app.core.md_check import md_exists

        md_missing = bool(md_path) and not md_exists(md_path)

        if job is None and jobs_by_item is not None:
            job = jobs_by_item.get(int(item["id"]))
        if job is None and jobs_by_item is None:
            job = self._latest_job(int(item["id"]))  # 兼容老调用方
        stage_text = ""
        elapsed_s: float | None = None
        if job is not None:
            state = str(job.get("state") or "")
            if state == "running":
                # 只在跑的时候显示过程文字。任务一结束就清空 ——
                # 否则「已完成」的行旁边还挂着「写入笔记…」，看着像卡住了。
                stage_text = str(job.get("message") or "")
                kind = str(job.get("kind") or "")
                label = {
                    "extract": "抓取原文",
                    "asr": "语音转写",
                    "ocr": "识别画面文字",
                    "ai": "AI 总结",
                    "embed": "生成向量",
                }.get(kind, "处理中")
                color = "run"
                progress = self._job_progress(kind, job, progress)
                elapsed_s = self._elapsed_of(job)
            elif state == "pending":
                # v70（用户 2026-11-23）：「不是说多任务不是并行的吗，至少不是
                # 5 个并行的吧，怎么没有任务在【空闲】排队」。
                #
                # 根因：`extracting` 在 STAGE_MAP 里恒为 `run`，而 item_state
                # 只认 `running` 才算在跑 —— 于是**排队等 ASR 的条目也显示成
                # 「进行中」**。ASR 池只有 1 个 worker，5 个视频导入时只有 1 个
                # 真的在转，另外 4 个 job 是 `pending`（排队），但界面把它们
                # 全画成进行中，看起来像 5 个并行。
                #
                # 现在明确区分：job.state == 'pending' → 队列里等 → `wait`。
                # 状态页的「等待」筛选（filter=wait）就是按这个颜色分的。
                #
                # v70h：**但已完成的条目不能被残留 job 改文案**。
                # 用户截图里出现过「待审阅 4」+ 列表写「（转写中 aeca）/等待转写」
                # 的自相矛盾 —— 那是 `extracted` 的条目还挂着一个 pending 的
                # embed/layout job（采集收尾排的），于是 label 被覆盖成"等待转写"，
                # 而它其实早就转写完、正等用户审阅。
                if status in ("extracted", "raw_ready", "pending_review", "reviewed"):
                    # 采集早完成了，job 队列里排的是后处理，不影响"等用户动手"
                    color = "wait"
                    kind = str(job.get("kind") or "")
                    stage_text = {
                        "embed": "排队生成向量",
                        "layout": "排队排版",
                    }.get(kind, "")
                    elapsed_s = None
                else:
                    color = "wait"
                    kind = str(job.get("kind") or "")
                    label = {
                        "asr": "等待转写",
                        "extract": "等待抓取",
                        "ocr": "等待识别",
                        "ai": "等待 AI",
                        "embed": "等待向量",
                    }.get(kind, "排队等待")
                    # 排队中不显示跑动时长（那是「已经在跑多久」，排队时显示会误导）
                    elapsed_s = None
                    # 排队进度回到阶段默认值，别继承上一次尝试的进度
                    progress = STAGE_MAP.get(status, (label, 0.05, "wait"))[1]
            elif state == "failed":
                color = "fail"
                label = "任务失败"

        raw_len = len(str(item.get("raw_text") or ""))
        summary_len = len(str(item.get("ai_summary") or ""))

        # v70c（用户 2026-11-23）：「文件采集完了，审阅中根本显示不出任务
        # 标题和内容」。
        #
        # 查库发现 title 存的是 `3de65a1abd...`（32 位哈希）—— 不是程序忘了
        # 取标题，而是**源文件名本身就是哈希**（平台保存的视频常以内容哈希
        # 命名）。界面上审阅区一排哈希胶囊，等于没有标题。
        #
        # 所以这里给 `title_hint`（展示用可读标题），**不动数据库里的 title**
        # —— 那是溯源信息，改了查不到原始文件名。逻辑见 core/title_hint.py。
        from app.core.title_hint import title_hint as _hint

        if md_missing:
            # 文案让位给"文件没了"，否则界面会一边说"已入 A 层"一边报错
            label = "文件已被删除"
            color = "fail"
            stage_text = ""

        display_title = _hint(
            str(item.get("title") or ""),
            str(item.get("raw_text") or ""),
            str(item.get("source_name") or ""),
            # v70g：把状态带进去 —— 否则失败的条目也显示「（转写中 xxxx）」，
            # 用户以为还在跑，其实早就失败了。
            status,
            # v70ax：转写中还没正文时，时长是唯一有意义的区分依据
            # （用户报「只有第一个转写的有文件名」，实际是三条都只显示
            #  4 位哈希，分不清谁是谁）。
            #
            # 这里 `item` 是**原始 DB 行**，列名是 `audio_ms`；
            # 输出给前端的 `duration_ms` 是下面组装时才算的（见 status()）。
            duration_ms=item.get("audio_ms"),
        )

        # 批次 4：排队位置与预计等待。只有"还没跑完"的素材才有值 ——
        # 已完成的条目不显示「排第 3」，那是过期信息。
        qpos: int | None = None
        qeta: int | None = None
        if queue_ctx:
            iid = int(item.get("id") or 0)
            qpos = queue_ctx.get("positions", {}).get(iid)
            qeta = queue_ctx.get("etas", {}).get(iid)

        # 批次 8.2：失败原因翻成人话，**直接挂在条目上**。
        #
        # 以前只有 `error_reason`（机器码）和 `error_detail`（Python 异常原文），
        # 前端要么不显示、要么把 `PermissionError: [WinError 5] 拒绝访问` 原样
        # 贴给用户。现在给 title / detail / advice / actions 四段，
        # 卡片上就能直接显示「文件写入被拒绝 · 检查磁盘空间 · [重试]」。
        #
        # 不是失败态时是 None —— 前端据此不渲染整块，不用自己判状态。
        from app.core.failure_reason import explain

        failure = explain(
            str(item.get("error_reason") or ""),
            str(item.get("error_detail") or ""),
            status=status,
            extractor=str(item.get("extractor") or ""),
            has_audio=bool(str(item.get("audio_path") or "")),
        )

        return {
            "id": item.get("id"),
            "title": display_title,
            # 原始标题照旧带出去：前端要跳转/查库时用得上，也方便排查
            "raw_title": item.get("title") or "",
            "platform": item.get("platform") or "web",
            "source_url": item.get("source_url") or "",
            "status": status,
            #: 排队位置（1 = 下一个跑 / 正在跑）。None = 不在队列里。
            "queue_position": qpos,
            #: 前面素材跑完大概要多少秒（已经开始的素材按整段时长估，
            #: 宁可高估 —— 说「约 2 分钟」结果等 10 分钟比反过来更伤人）。
            "queue_eta_s": qeta,
            "stage": label,
            # v70m：md 是否已被删除（审阅区/核准区据此同步显示，见上文说明）
            "md_missing": md_missing,
            "stage_text": stage_text,
            "progress": round(min(max(progress, 0.0), 1.0), 3),
            # v68：任务计时（用户要求「任务状态栏要有除进度条外还要有任务计时」）。
            # elapsed_s = 当前任务已跑秒数；null 表示没有在跑的任务。
            "elapsed_s": elapsed_s,
            "state": color,
            "ok": color != "fail",
            "extractor": item.get("extractor") or "",
            "asr": bool(int(item.get("asr") or 0)),
            # v70bd：**判文件是否真的存在**，不是只看字段有值。
            #
            # 用户反馈「链接和本地文件的各功能要差不多」时顺带查到的隐患：
            # `audio_path` 可能指向已被删掉的文件（`_drop_audio_if_not_requested`
            # 会清字段，但历史数据/手工删文件/换机器拷库都会留下悬空路径）。
            # 只看字段有值 → 界面出现「听音频」按钮，点了 404。
            "has_audio": _audio_exists(item.get("audio_path")),
            "audio_hash": item.get("audio_hash") or "",
            "duration_ms": int(item.get("audio_ms") or 0),
            "source_kind": item.get("source_kind") or ("url" if item.get("source_url") else ""),
            "error_reason": item.get("error_reason") or "",
            "error_detail": (item.get("error_detail") or "")[:300],
            #: 人话版的失败说明（批次 8.2）。非失败态为 None。
            "failure": failure,
            "raw_len": raw_len,
        # 别名：加工区的 review 接口返回的是 raw_length，
        # StatusStrip 组件在两个页面复用，统一成 raw_length 免得两套叫法。
        "raw_length": raw_len,
            "summary_len": summary_len,
            "inbox_path": item.get("inbox_path") or "",
            # v70：原文还在缓存区（未审阅通过、未入 A 层）。
            # 采集区的徽标据此显示「待审阅 · 未入 A 层」。
            "staged": bool(item.get("staged")),
            "processed_path": item.get("processed_path") or "",
            "created_at": item.get("created_at") or "",
            "processed_at": item.get("processed_at") or "",
            "job": job,
        }

    # -- 进度与计时（v68）--------------------------------------------------
    #
    # 用户反馈：「进度条不太准」。原来的算法是
    #     progress = max(阶段默认值, job.progress)
    # 三个问题：
    #   ① `job.progress` 的语义**各类型不同** —— asr 是"已转写段数/总段数"，
    #      extract 是写死的 0.2/0.5，ai 干脆不报（一直 0）。把它们塞进同一个
    #      0–1 刻度，进度条会在阶段切换时**倒退或跳变**。
    #   ② 没有时间维度，一个跑了 5 分钟的 AI 总结和一个刚启动的都显示同一个数。
    #   ③ 上限被 clamp 到 1.0，界面在还没完成时就显示 100%。
    #
    # 现在：按**任务类型的权重区间**映射，并叠加**时间参考**（已知 ETA 时
    # 用时间推进，避免"卡在 75% 不动"的观感）。

    # 各类型任务在自己阶段内的"可信区间"。真实百分比只在区间内插值，
    # 跨阶段时不会倒退（前一个阶段的上界 = 后一个阶段的下界）。
    _STAGE_RANGE = {
        "extract": (0.05, 0.35),
        "asr": (0.15, 0.85),
        "ocr": (0.15, 0.85),
        "ai": (0.10, 0.90),
        "embed": (0.85, 0.98),
        "layout": (0.35, 0.55),
    }

    def _job_progress(self, kind: str, job: dict[str, Any], base: float) -> float:
        """把某类型任务的原始进度映射到 0–1，并保证不低于阶段下界。"""
        lo, hi = self._STAGE_RANGE.get(kind, (0.1, 0.9))
        try:
            raw = float(job.get("progress") or 0)
        except (TypeError, ValueError):
            raw = 0.0
        raw = min(max(raw, 0.0), 1.0)

        if raw > 0:
            mapped = lo + (hi - lo) * raw
        else:
            # 任务没报进度（ai 常见）：用**已用时长**给一个保守估计，
            # 按 45 秒预期线性推进，最多推到区间上界的 80%。
            # 这样界面"在动"，但不会假装快完成了。
            elapsed = self._elapsed_of(job) or 0.0
            ratio = min(0.8, elapsed / 45.0)
            mapped = lo + (hi - lo) * ratio

        # 不倒退：阶段默认值（STAGE_MAP 里的）是下界
        return max(base, mapped)

    # -- 排队位置（批次 4）-------------------------------------------------
    def _queue_context(self) -> dict[str, Any]:
        """算每个排队素材的位置与预计等待。

        ## 位置

        排序**复用** `JobQueue.pending_items()` —— 与调度器同一套口径。
        另写一套排序就会自相矛盾：界面说「你排第 2」，实际先跑第 3 个。

        ## ETA

        用「音频时长 × 转写速度」累计，不用历史平均：
          · 等待时间几乎完全由前面素材的**总时长**决定，与历史均值无关；
          · 实测 60 秒音频转 21 秒（0.35×，见 `[queue] asr_realtime_factor`）；
          · 还没抽音频的素材（`audio_ms = 0`）按 `default_media_seconds` 估。

        正在跑的那条素材按**整段**计入（不是剩余）—— 高估比低估好：
        说「约 2 分钟」结果等 10 分钟，比反过来更伤人。
        """
        cfg = get_config().queue
        factor = max(0.05, float(cfg.asr_realtime_factor or 0.35))
        default_s = max(10, int(cfg.default_media_seconds or 120))
        try:
            from app.workers.queue import get_queue

            rows = get_queue().pending_items()
            asr_workers = max(1, int(getattr(get_queue(), "asr_workers", 1)))
        except Exception:  # noqa: BLE001 - 队列没起来时界面照常显示
            rows = []
            asr_workers = 1

        positions: dict[int, int] = {}
        etas: dict[int, int] = {}
        wait = 0.0
        for index, row in enumerate(rows, start=1):
            iid = int(row.get("item_id") or 0)
            if iid <= 0:
                continue
            positions[iid] = index
            etas[iid] = int(round(wait))
            audio_s = float(row.get("audio_ms") or 0) / 1000.0
            if audio_s <= 0:
                audio_s = float(default_s)
            wait += audio_s * factor

        return {
            "positions": positions,
            "etas": etas,
            "pending_items": len(rows),
            "asr_workers": asr_workers,
            "limit": int(cfg.max_pending_items or 0),
        }

    def _elapsed_of(self, job: dict[str, Any]) -> float | None:
        """**本次尝试**已跑秒数。解析失败返回 None。

        ## 为什么不能再用 created_at（用户实测 + 前端反馈）

        `created_at` 是"这个 job 生下来多久"，reclaim 重试**不归零**。
        job 33 被重试 11 次，于是任务栏显示 `⏱ 3:29:07` —— 用户的理解
        必然是"跑一个转写跑了 3.5 小时"，以为程序烂了；真相是"重试了 11 次"。

        更糟的是 `_stage_progress` 拿它估进度：
            `ratio = min(0.8, elapsed / 45.0)`
        卡住的 job 算出来恒等 0.8 —— **进度条假装快完成了**。
        这比显示 0% 更害人：用户会一直等下去，而不是去点重试。

        ## 取值顺序

        1. `attempt_started_at`（每次 `_claim_next` 刷新，是真值）；
        2. 退回 `created_at`（老数据 / 未领过的 job，总存在时长仍有意义）。
        """
        stamp = str(job.get("attempt_started_at") or "") or str(
            job.get("created_at") or ""
        )
        if not stamp:
            return None
        try:
            # SQLite 常见两种格式：'2026-11-21 13:00:00' 与 ISO
            t = datetime.fromisoformat(stamp.replace(" ", "T"))
        except ValueError:
            return None
        delta = (datetime.now() - t).total_seconds()
        return round(max(0.0, delta), 1)

    def _latest_job(self, item_id: int) -> dict[str, Any] | None:
        # message 必须在这里查出来：上面 item_state 靠它渲染「识别语音 3/13 段」。
        # 漏掉这一列的表现是进度文字永远是空 —— 而且不报错，很难发现。
        row = self.db.query_one(
            # attempt_started_at 必须在这里查出来 —— 漏了它 `_elapsed_of`
            # 永远退回到 created_at，上面那段修复等于没做（而且不报错）。
            "SELECT id, kind, state, progress, attempts, last_error, message, "
            "       updated_at, created_at, attempt_started_at "
            "FROM jobs WHERE item_id = ? ORDER BY id DESC LIMIT 1",
            (item_id,),
        )
        return dict(row) if row else None

    # -- 全量状态 ---------------------------------------------------------
    def snapshot(self, limit: int = 50) -> dict[str, Any]:
        # v70u：缓存**只存一份全量**，再按 limit 切片（原来按 limit 分键）。
        #
        # 前端有 7 处独立调 status，limit 分别是 50/100/200
        # （StatusStrip / useParsePanel / useWorkbenchReview / useGlobalTasks /
        #  useStatusTasks / useWorkbench / QueueView）。按 limit 分键的结果是
        # 同一份数据被算 3 遍 —— 而这个接口要遍历所有条目、每条再查一次
        # 最新 job（N+1）。条目一多就是纯浪费，还可能因为各自 1.2 秒的
        # 缓存窗口不同步，出现"任务栏和列表对不上"的错觉。
        #
        # 现在只算一次全量，各 limit 从这里切片，数字必然一致。
        hit = _SNAP_CACHE.get(_SNAP_ALL)
        if hit and (_time.monotonic() - hit[0]) < _SNAP_TTL:
            return _slice_snapshot(copy.deepcopy(hit[1]), limit)
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        # 固定按上限取全量，再切片 —— 否则第一份进缓存的 limit 会决定
        # 后续所有请求能看到的条数（limit=50 先进来，后面要 200 条也只能拿到 50）。
        items = ingest.list_items(limit=_SNAP_MAX)
        # 批次 4：排队位置/ETA 算一次，传给每条 item_state（不是逐条查）。
        queue_ctx = self._queue_context()
        # v58 / T2.6：一次查出所有 item 的最新 job，替代原来的 500 次逐条查。
        # 用 MAX(id) 而不是窗口函数 —— 兼容老版本 SQLite，且 id 单调递增
        # 与「最新」语义一致。
        jobs_by_item: dict[int, dict[str, Any]] = {}
        try:
            rows = self.db.query(
                "SELECT id, item_id, kind, state, progress, attempts, last_error, "
                "       message, updated_at, created_at, attempt_started_at "
                "FROM jobs WHERE id IN (SELECT MAX(id) FROM jobs GROUP BY item_id) "
                "AND item_id IS NOT NULL"
            )
            for r in rows:
                jobs_by_item[int(r["item_id"])] = dict(r)
        except Exception:  # noqa: BLE001 - 查询失败退回逐条查（老行为）
            jobs_by_item = {}
        use_batch = bool(jobs_by_item)
        states = [
            self.item_state(it, queue_ctx, jobs_by_item=jobs_by_item if use_batch else None)
            for it in items
        ]

        counts = {"running": 0, "done": 0, "fail": 0, "wait": 0}
        for st in states:
            counts[st["state"]] = counts.get(st["state"], 0) + 1

        # 平均进度**只算未完成的条目**（v31）。
        #
        # 坑：早先对**所有**条目求平均 —— 已完成(1.0)和失败(1.0)都算进去。
        # 于是 5 条里 4 条完成 + 1 条失败时，「平均进度 100%」而「进行中 0」，
        # 界面自相矛盾（用户反馈"任务进度条太不准"）。
        # 现在：没有未完成条目时显示 100%（全部搞定），否则只对未完成的求平均。
        pending = [s for s in states if s["state"] in ("run", "wait")]
        # 进度只对**真正在跑**的求平均。
        # 已完成/失败的 progress 恒为 1.0，算进平均会让"进行中进度"虚高。
        running_states = [s for s in states if s["state"] == "run"]
        if running_states:
            avg_progress = sum(s["progress"] for s in running_states) / len(running_states)
        elif pending:
            # 没有在跑的但有排队的：按排队条目的阶段默认进度给个保守值
            avg_progress = sum(s["progress"] for s in pending) / len(pending)
        else:
            avg_progress = 1.0 if states else 0.0

        result = {
            "items": states,
            "stats": {
                "total": len(states),
                "running": counts.get("run", 0),
                "done": counts.get("done", 0),
                "fail": counts.get("fail", 0),
                # v70i：`wait` 就是**排队中**的条数，不再扣任何东西。
                # 之前扣掉 `extracted`（那时它归 wait），现在它归 done，
                # 扣减逻辑自然失效 —— 留着会把数字算错。
                "wait": counts.get("wait", 0),
                "avg_progress": round(avg_progress, 3),
                # 还有"活要干"的条目数（前端用来判断要不要显示进度百分比）。
                # 只看 run/wait 两类 —— 它们才是"机器正在处理或排着队"的。
                "pending": counts.get("run", 0) + counts.get("wait", 0),
                # 「待审阅」是**业务提醒**，不是任务状态。
                #
                # v70i：用户把 state 四分类的语义定死了（等待/进行中/已完成/失败
                # 只描述**任务执行**），而"等你审阅"是执行完之后的待办。
                # 所以它不再混进 state，单独给一个字段：
                #   · 任务栏用它显示「待审阅 N」
                #   · 状态页的「已完成」用 state=done，里面就包含这些条目
                # 两处都能解释得通，且不会再互相打架。
                #
                # **v70ba 修：口径必须与审阅区队列一致**。
                #
                # 用户 2026-11-27 再次报「上下对不上」：任务栏写「8 待审阅」、
                # 审阅区徽标写「3 篇」。查下来两边算法不同：
                #   · 这里只数 `status == 'extracted'`
                #   · 审阅区 `review-queue` 用白名单（含 extracting / queued）
                # 于是**同一批数据在转写过程中必然对不上**：转写完的算 8，
                # 而审阅区把转写中的也列出来，数字就差了。
                #
                # v71u（用户 2026-11-30）：「你全放审阅区，那核准区是干什么用」。
                #
                # 白名单去掉 `pending_review` / `ai_failed` 后，`review` 与
                # `waiting_review` 在数值上已经**相等**（都只数 extracted 与
                # extract_failed）。两个字段保留是为了不破坏既有调用方：
                #   · review         = 审阅区里能看到多少条（白名单口径）
                #   · waiting_review = 采完了但还没审的（审阅通过即 -1）
                # 现在它们同源，所以「任务栏 vs 审阅区」不可能再出现两个数。
                "review": _count_reviewable(states),
                "waiting_review": _count_waiting_review(states),
                "idle": sum(1 for s in states if s["status"] == "queued"),
                "by_status": {
                    k: sum(1 for s in states if s["status"] == k)
                    for k in {s["status"] for s in states}
                },
            },
            # 批次 4：队列概览。前端据此显示「排队 3/10 · 转写串行（1 个并发）」，
            # 不用自己从 items 里数（items 被 limit 切片后数字会偏小）。
            "queue": {
                "pending_items": queue_ctx["pending_items"],
                "asr_workers": queue_ctx["asr_workers"],
                "limit": queue_ctx["limit"],
            },
        }
        _SNAP_CACHE[_SNAP_ALL] = (_time.monotonic(), copy.deepcopy(result))
        return result

    def progress(self) -> dict[str, Any]:
        """给顶栏用的轻量汇总 —— 不用把全部 items 捞出来。

        用户不想为了看一眼「识别语音 31 段」而跳到状态页，所以顶栏每 2 秒
        打一次这个接口。只查 jobs 表和当前在跑的那条 item 标题。
        """
        from app.core.db import get_db

        db = get_db()
        counts = db.query_one(
            "SELECT "
            "COALESCE(SUM(CASE WHEN state='running' THEN 1 ELSE 0 END), 0) AS running,"
            "COALESCE(SUM(CASE WHEN state='pending' THEN 1 ELSE 0 END), 0) AS waiting,"
            "COALESCE(AVG(CASE WHEN state='running' THEN progress END), 0) AS avg_progress "
            "FROM jobs"
        )
        active = db.query_one(
            # attempt_started_at 一并取：任务栏的秒表要用它算"本次尝试"。
            # 用 created_at 的话，重试过的 job 会显示成"跑了 3 个半小时"。
            "SELECT j.item_id, j.kind, j.progress, j.message, j.created_at, "
            "       j.attempt_started_at, i.title "
            "FROM jobs j JOIN items i ON i.id = j.item_id "
            "WHERE j.state = 'running' ORDER BY j.updated_at DESC LIMIT 1"
        )
        result: dict[str, Any] = {
            "running": int(counts["running"]) if counts else 0,
            "waiting": int(counts["waiting"]) if counts else 0,
            "avg_progress": round(float(counts["avg_progress"] or 0), 3)
            if counts
            else 0.0,
            "active": None,
        }
        if active:
            # v69d 修：以前**没有 elapsed_s**，于是任务栏的计时对普通 job
            # 恒为 undefined —— 用户要的「除进度条外还要有任务计时」
            # 只在 AI 长任务上生效，采集/转写/embed 全都不显示秒表。
            # 前端 elapsedText 取的就是这个字段，缺它整块不渲染。
            _elapsed = self._elapsed_of(dict(active))
            result["active"] = {
                "item_id": active["item_id"],
                "title": active["title"] or "",
                "kind": active["kind"] or "",
                "message": active["message"] or "",
                "progress": round(float(active["progress"] or 0), 3),
                # _elapsed_of 解析失败会返回 None，这里统一成 0.0：
                # 前端只需要"有数字 → 显示秒表"，null 会让整块不渲染。
                "elapsed_s": round(_elapsed, 1) if _elapsed is not None else 0.0,
            }
        # v70（用户 2026-11-22）：「导入视频进行多任务转写时竟然没有空闲状态，
        # 难道真的是并行的吗？」
        #
        # 事实：ASR **不是并行**的 —— `JobQueue._asr_pool` 只有 1 个 worker
        # （见 app/workers/queue.py），一次只转一个；其它类型（extract/embed/
        # layout）走 2 worker 的池。但界面上"排队中"和"正在转"都显示成
        # 「采集中」，于是 5 个视频一起导入时看起来像 5 个在并行。
        #
        # 这里把**真实并发度**带出去，前端据此区分"正在跑"与"在排队"，
        # 不再让人以为开了并发。数值从队列实例上取，避免两处写死不一致。
        try:
            from app.workers.queue import get_queue

            q = get_queue()
            result["capacity"] = {
                "asr": max(1, int(getattr(q, "asr_workers", 1))),
                "other": max(1, int(getattr(q, "pool_workers", 2))),
            }
        except Exception:  # noqa: BLE001 - 队列没起来时不影响进度接口
            result["capacity"] = {"asr": 1, "other": 2}

        # AI 生成不走 jobs 队列，单独登记在 ai_activity 里；
        # 顶栏据此显示「AI 生成中 42s」，否则用户看不到任何进展。
        from app.core import ai_activity

        result["ai"] = ai_activity.snapshot()
        return result


_service: WorkbenchService | None = None


def get_workbench_service() -> WorkbenchService:
    global _service
    if _service is None:
        _service = WorkbenchService()
    return _service
