"""后台任务队列（jobs）。

对齐 v0.5.0 §4.5 / §5.3：
- jobs 表持久化 → 笔记本休眠重启后队列自动续跑（§3.1 可用性边界）；
- kind: extract / asr / ai / embed / reindex；
- ASR worker 单独一条队列，CPU 并发=1，节流（§5.3）。

调度策略（v66 改）：
- **按素材提交顺序排队**：同一素材的 extract→asr 连在一起跑，
  素材之间按 items.id 先后 —— 先提交的先转写完，后提交的不许插队；
- 以前是 `CASE kind WHEN 'asr' THEN 0 ELSE 1 END, priority ASC`，
  asr 被无条件提到最前，加上上传入口的 asr 用 priority=4（比 extract 的 5 更小），
  于是「刚上传的第二、三条」会抢在「第一条还在抓取」前面转写 ——
  用户看到的就是「后面的任务先转写完了」；
- extract / ai / embed 走通用 worker 池、asr 走独立 worker（并发 1）；
- **但同一时刻只有一条素材在跑**（见 `_claim_next` 的两道闸）：
  本机是 CPU 推理，一条素材的 asr 与另一条素材的抓取同时跑只会互相拖慢，
  而且完成后顺序会和提交顺序错开 —— 那正是用户抱怨的现象。

`jobs.priority` 列保留（历史数据与统计仍在用），但**不再参与排序**。
要调整先后，靠的是提交顺序，不是优先级数字 —— 让两套口径同时生效只会打架。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.core.config import get_config
from app.core.db import get_db
from app.core.vault import now_iso

logger = logging.getLogger(__name__)

# `JOB_KINDS` / `QUOTA_KINDS` 现在定义在 `services/ingest/dispatch.py`
# —— 那里是"该排什么任务"的语义层，queue.py 只管机制。
#
# 这里保留同名导出是为了不破坏老导入路径（`from app.workers.queue import
# JOB_KINDS`）。**别在这里重新定义一份**：原来那份只有 5 个值，
# 而实际注册的有 8 种（缺 ocr / layout / suggest），而且从来没人读过。
from app.services.ingest.dispatch import (  # noqa: E402
    JOB_KINDS,
    QUOTA_KINDS,
)

__all__ = ["JOB_KINDS", "QUOTA_KINDS", "JobQueue", "QueueFull", "get_queue"]


class QueueFull(RuntimeError):
    """队列已满：待处理素材数达到 `[queue] max_pending_items` 上限。

    用异常而不是返回 None：调用方（上传/提交接口）必须明确告诉用户
    「这次没进去」，静默丢弃或静默入队都会让人以为成功了。
    """

    def __init__(self, depth: int, limit: int) -> None:
        self.depth = depth
        self.limit = limit
        super().__init__(
            f"队列已满：还有 {depth} 个素材在排队（上限 {limit} 个），"
            f"等前面的处理完再导入"
        )


def _pending_depth(conn: sqlite3.Connection, item_id: int | None) -> int:
    """当前排队素材数（**排除 item_id 自己**）。

    排除自身是为了让同一条素材的 extract→asr 不被自己挤掉 ——
    否则导入 50 条时第 50 条的 asr 会因为"队列里已有 50 条"被拒。
    """
    return int(
        conn.execute(
            "SELECT COUNT(DISTINCT item_id) FROM jobs "
            "WHERE state IN ('pending','running') "
            "AND item_id IS NOT NULL AND item_id != ?",
            (item_id or 0,),
        ).fetchone()[0]
    )


#: 一个 running 任务超过这么久没有任何进度更新，就判定为僵尸。
#:
#: ## 为什么必须有这个
#:
#: `_claim_next` 有一道"素材闸门"：只要有一条 job 是 running，就**只给同一
#: 素材派活**。这个设计本身是对的（避免几条素材的 CPU 推理互相拖慢），
#: 但它有一个致命前提：**running 的 job 最终会结束**。
#:
#: 前提不成立时（handler 永远不返回：ASR 模型下载卡在网络上、OCR 引擎
#: 初始化死锁、ffmpeg 被外部程序锁住），那条 job 会永远 running，
#: 于是**其它所有素材都排不上**。用户看到的现象是「第一条转写中」
#: 卡几个小时，后面全部不动，而且没有任何报错 —— 看起来像程序挂死。
#:
#: 判"僵尸"的阈值：这么久没更新 `updated_at` 就认为它不在干了。
#:
#: ## 它和单步阻塞上限的关系（这一步曾经算错过）
#:
#: 判据必须**大于**任何"正常执行可能耗时却报不出进度"的步骤，否则会把
#: 还在正常干活的任务当僵尸。当前的单步上限：
#:
#: | 步骤 | 可能耗时 | 期间有心跳吗 |
#: |---|---|---|
#: | yt-dlp 下载（`download_audio`，`timeout=900`） | 最长 15 分钟，走代理回退跑两次 ≈ 30 分钟 | **现在有**（`keepalive` 每 30 秒写一次） |
#: | 原视频直链下载（`resolve_local`） | 受 `read=180s` 单块限制，靠 5MB 心跳续命 | 有 |
#: | PyAV 整段抽音频 | 与视频时长同阶（10 分钟视频约 10~30 秒） | 现在有 |
#: | faster-whisper **模型首次加载** | 本地目录秒级；Hub 下载可能数分钟 | **靠 `keepalive`**（见下） |
#: | faster-whisper 转写 | 817 秒音频实测 **191 秒**，回调 281 次 | 有，且很密 |
#:
#: **转写阶段的实测心跳间隔（item 7 那 12.47MB / 13 分 37 秒音频）**：
#: 共 281 次回调，**最大间隔只有 8.3 秒**。所以转写本身绝不会被 30 分钟
#: 判据误杀 —— 真正会静默的是"第一次回调之前"那一段（实测 11.8 秒，
#: 且 Hub 下载模型时可能是几分钟）。
#:
#: **关键结论：30 分钟这个数字本身不够用** —— 它刚好等于"下载最坏的
#: 情况"。原来没有下载心跳时，慢网大文件必然被误杀（这就是原始故障里
#: 一条 9.9MB 音频下载完成后仍被判卡死的成因之一）。
#:
#: ## 选了什么、放弃了什么
#:
#: **选心跳，不选"把阈值调到 timeout × 2"。** 理由：
#:   · 调阈值是拿一个魔法数字追另一个魔法数字 —— 任何新增的慢步骤
#:     （换更大模型、支持 4K 视频、加一个新平台适配器）都会把平衡打破，
#:     而且打破之后**没有任何征兆**，只会在用户机器上偶发误杀；
#:   · 心跳把判据从"单步可能多慢"变成"进程还活着吗"，与具体步骤解耦。
#:
#: 阈值本身保留 30 分钟作为**兜底**（心跳线程也死掉的情况）：真卡住的
#: 任务最迟 30 分钟让出闸门，用户不用无限等。
STALE_RUNNING_SECONDS = 30 * 60

#: 同一个 job 最多被领取几次。超过就判死，转 failed 并把条目退回可重试态。
#:
#: ## 为什么必须封顶（真实现场）
#:
#: job 33（item 7, asr）`attempts` 涨到 **11**，`progress` 恒 0.43，
#: 从 16:34 卡到 20:06。链路是：reclaim 改库 → 重新领取 → attempts+1 →
#: 原线程还在跑并刷 updated_at → 30 分钟后再回收……**没有上限就一直转**。
#:
#: 取 3 的依据：卡死基本都是「环境级」问题（模型下载不到、ffmpeg 被锁、
#: 磁盘满），重试 3 次仍失败说明不是抖动；再多只会把队列堵得更久。
MAX_JOB_ATTEMPTS = 3

#: 同时能跑的非 ASR 任务数上下限。
#:
#: 下限 1，防配置写 0 把池子弄成"永不执行"（ThreadPoolExecutor 会直接抛）。
#: 上限 4：本机是 CPU 推理，再多只是把内存和 IO 抢烂，不会更快。
POOL_WORKERS_MIN, POOL_WORKERS_MAX = 1, 4

#: ASR 并发上下限（CPU-only 时的上限是 **1**，不是 2）。
#:
#: ## 为什么 CPU-only 必须夹到 1（本机实测，不是推断）
#:
#: 用户真实配置 `config/config.toml` 写的是 `concurrency = 2`。代码开始读它
#: 之后，这台机器会真的跑两条并行转写 —— 所以必须实测一次。
#:
#: **实测（16 核 CPU / CPU-only / small int8 / 同一台机器）**：
#:
#: | 场景 | 转完 2 段音频（13.6 分 + 12 分） | 相对 |
#: |---|---|---|
#: | 串行（1 个模型实例） | 222.7s | 1.00x |
#: | 并行（2 个模型实例） | 205.5s | **1.08x** |
#:
#: 内存：单实例加载后 RSS 318MB、转写峰值 **1104MB**；两个实例 ≈ 2.2GB。
#:
#: 结论：CPU-only 上并行 2 条 = **多花约 1.1GB 内存换 8% 速度**
#: （4 分半的转写省 17 秒）。而 faster-whisper 的 C++ 后端本身就吃满多核，
#: 两条并行只能互相抢线程，加速比接近 1 是必然的。
#: 对于一台 16GB、同时还要跑 OCR/PyAV 抽音频/embedding 的机器，
#: 这是**净亏损**，不是"能用就行"。所以 CPU-only 时硬夹到 1。
#:
#: GPU 模式下允许 2：单条转写能快到秒级，并行才有意义。但仍不许超过 2 ——
#: 两份模型副本同时占显存很容易 OOM（`asr_service` 里也因此做了
#: "cuda 失败自动降级 CPU" 的两级兜底）。
ASR_WORKERS_MIN, ASR_WORKERS_MAX = 1, 2

#: 「你配的并发被本机能力夹小了」这条 WARNING 是否已经打过（v71o）。
#:
#: 夹值行为本身是正确的（CPU-only 上并行只会更慢更吃内存），
#: 但它不是**错误**，不该每次启动都刷一条 —— 实测一天 102 条，
#: 把真问题全盖住了。进程内只提示一次，其余靠设置页展示实际生效值。
_CONCURRENCY_WARNED = False


def _clamp(value: Any, low: int, high: int, fallback: int) -> int:
    """配置值 → 合法并发数。写错（0 / 负数 / 乱码 / 缺字段）一律回落到 fallback。

    为什么不让它抛：配置是用户手改的 toml，一个笔误不该让整个队列起不来 ——
    但也不能静默接受 0（池子会永远不执行任务，比崩更糟：界面显示"排队中"）。
    """
    try:
        n = int(value)
    except (TypeError, ValueError):
        return fallback
    if n < low:
        return low
    return min(n, high)


class JobQueue:
    """持久化任务队列 + 后台调度。"""

    def __init__(self) -> None:
        self.db = get_db()
        self._stop = threading.Event()
        self._dispatcher: threading.Thread | None = None
        # 并发度**从配置读**（`[asr] concurrency`）。
        #
        # 为什么（用户 2026-11-27 实测）：这里原来是硬编码 `pool_workers=2`
        # / `asr_workers=1`，而 `config.py` 里解析了 `asr.concurrency`
        # （真实 config.toml 写的是 2），`asr_service` 也会把它上报到能力面板
        # —— **队列从来没读过它**。用户把 concurrency 改成 2 之后界面显示
        # "2 个转写 worker"，实际只有 1 个在跑，属于"只写不读的假开关"。
        #
        # 上下限见 `_clamp`：配 0 会让池子永不执行（比崩更糟，界面一直
        # "排队中"），配 8 只会把 CPU 抢烂，所以两头都夹住。
        cfg_asr = getattr(get_config(), "asr", None)
        wanted = getattr(cfg_asr, "concurrency", 1)
        gpu_enabled = bool(getattr(cfg_asr, "gpu", False))
        # CPU-only 时上限就是 1（见 `ASR_WORKERS_MAX` 上面那段实测表）。
        #
        # 这里不看 `asr_service` 运行时的真实设备（它还可能在启动时才降级），
        # 只看配置：`gpu=True` 才放开到 2。宁可"配了 GPU 但实际降级到 CPU、
        # 于是多跑了一条并行"这种少见情况，也不要"CPU 机器上默认吃 2.2GB"。
        cap = ASR_WORKERS_MAX if gpu_enabled else ASR_WORKERS_MIN
        self.asr_workers = _clamp(wanted, ASR_WORKERS_MIN, cap, 1)
        try:
            requested = int(wanted)
        except (TypeError, ValueError):
            requested = -1
        if requested > self.asr_workers:
            # **必须让用户看见为什么"我配的 2 没生效"**，否则又是一个
            # 让人以为是假的开关。实测数字写进日志，用户能自己判断。
            #
            # ## v71o（2026-11-30）：只打一次，别每次启动都刷
            #
            # 原来每次启动都 WARNING。实测一天刷了 102 条 ——
            # 用户翻日志时这条把真问题全盖住了，而且它**不是错误**：
            # 程序行为是对的（CPU-only 上并行只会更慢更吃内存），
            # 只是"用户配的值没被采纳"这一个事实需要告知一次。
            #
            # 现在用模块级哨兵只打一次。真正的状态通过
            # `self.asr_concurrency_effective` / `asr_concurrency_requested`
            # 暴露给界面（设置页显示"本机固定为 1"），
            # 用户想确认随时能看，不必依赖日志。
            global _CONCURRENCY_WARNED
            if not _CONCURRENCY_WARNED:
                _CONCURRENCY_WARNED = True
                logger.warning(
                    "asr.concurrency=%s 被夹到 %s（%s）。"
                    "实测：CPU-only 上并行 2 条转写只有 1.08x 加速，"
                    "却让内存从峰值 1.1GB 涨到约 2.2GB —— 净亏损。"
                    "要真正并行请在设置里启用 GPU 加速。",
                    wanted,
                    self.asr_workers,
                    "已启用 GPU" if gpu_enabled else "当前是 CPU-only",
                )
        #: 用户配置的原始值（界面上要显示"你填了 N，实际 1"）
        self.asr_concurrency_requested = requested
        #: 本机实际生效的并发（= self.asr_workers，单独给个语义清楚的名字）
        self.asr_concurrency_effective = self.asr_workers
        #: 是否因为本机能力被夹过（界面据此把输入框置灰并说明原因）
        self.asr_concurrency_clamped = requested > self.asr_workers
        # 通用池（extract / ocr / ai / embed / layout / suggest）跟着 ASR 走：
        # 它们和转写共用同一台 CPU，转写开几个，其余同样开几个才有意义。
        self.pool_workers = _clamp(self.asr_workers, POOL_WORKERS_MIN, POOL_WORKERS_MAX, 2)
        self._pool = ThreadPoolExecutor(max_workers=self.pool_workers, thread_name_prefix="sb-job")
        self._asr_pool = ThreadPoolExecutor(
            max_workers=self.asr_workers, thread_name_prefix="sb-asr"
        )
        # 正在跑的 job_id → 领取凭据（worker_token）。
        #
        # 这个表**不是**"哪些 job 在跑"的真相源（那是 jobs 表），它只解决
        # 一件 DB 解决不了的事：Python 线程杀不掉，`reclaim` 把库里状态改回
        # pending 之后，原来那个线程还在跑。有这张表就能回答
        # 「这个 job 是本进程正在跑的吗」，回收时据此避免立刻重入。
        self._inflight: dict[int, str] = {}
        self._lock = threading.RLock()
        self._handlers: dict[str, Callable[[int], Any]] = {}
        self._progress: dict[int, float] = {}
        # 当前线程正在跑的 job 的领取凭据。
        #
        # pipeline 上报进度只拿得到 item_id（它不知道 job_id），所以凭据必须
        # 放在线程上下文里 —— `_execute` 开跑时设置、结束时清掉。
        # 回收后残留的旧线程带着旧 token，它的 `set_item_stage` 会被
        # `AND worker_token=?` 挡掉，updated_at 不再被刷活。
        self._local = threading.local()

    # -- 注册处理器 -------------------------------------------------------
    def register(self, kind: str, handler: Callable[[int], Any]) -> None:
        self._handlers[kind] = handler

    # -- 入队 -------------------------------------------------------------
    def enqueue(
        self,
        item_id: int | None,
        kind: str,
        priority: int = 5,
        dedupe: bool = True,
    ) -> int:
        """入队。dedupe=True 时若同 item 同 kind 已有未完成任务则复用。

        ## 配额（批次 4）

        待处理**素材数**达到 `[queue] max_pending_items` 时抛 `QueueFull`。
        三个细节都是为了不误伤：

        1. **排除自身**：`item_id != ?`。否则一条素材的 asr 入队时会被
           自己（刚做完的 extract 已不在队列，但同一批素材的其它 job 在）
           计算两次，导入 50 个时第 50 个就会被拒。
        2. **按素材去重计数**（`COUNT(DISTINCT item_id)`）：一个素材会产生
           多个 job，按 job 数算等于把配额缩小到 1/3。
        3. **只查 QUOTA_KINDS**：pipeline 自动补排的 embed/ocr/layout
           不受限（见常量注释）。
        """

        def _run(conn: sqlite3.Connection) -> int:
            if dedupe and item_id is not None:
                row = conn.execute(
                    "SELECT id FROM jobs WHERE item_id = ? AND kind = ? "
                    "AND state IN ('pending','running') LIMIT 1",
                    (item_id, kind),
                ).fetchone()
                if row is not None:
                    return int(row["id"])

            if item_id is not None and kind in QUOTA_KINDS:
                limit = int(get_config().queue.max_pending_items or 0)
                if limit > 0:
                    depth = _pending_depth(conn, item_id)
                    if depth >= limit:
                        raise QueueFull(depth, limit)

            cur = conn.execute(
                "INSERT INTO jobs(item_id, kind, state, priority, created_at, updated_at) "
                "VALUES(?,?,'pending',?,?,?)",
                (item_id, kind, priority, now_iso(), now_iso()),
            )
            # sqlite3.Cursor.lastrowid 类型是 int | None；INSERT 后必有值
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

        return self.db.write(_run)

    # -- 生命周期 ---------------------------------------------------------
    def ensure_capacity(self, item_id: int | None = None) -> None:
        """配额**预检**：满了抛 `QueueFull`，否则什么都不做。

        为什么需要单独一个预检：上传/提交接口在拿到 `QueueFull` 之前已经
        建好了条目、写了缓存 md、落了音频。此时再抛 429，用户看到「队列已满」
        以为没导入，库里却留一条永远不动的「排队中」—— 实测踩到过：
        第 4 个文件被拒后 items 表多了一行，状态卡在 extracting。

        所以在**创建任何东西之前**先问一句。`enqueue` 内部还有第二道检查，
        用来兜住并发竞态（批量上传时几个请求同时通过预检）。
        """
        limit = int(get_config().queue.max_pending_items or 0)
        if limit <= 0:
            return
        depth = _pending_depth(self.db.conn, item_id)
        if depth >= limit:
            raise QueueFull(depth, limit)

    def start(self) -> None:
        if self._dispatcher and self._dispatcher.is_alive():
            return
        self._stop.clear()
        self._dispatcher = threading.Thread(
            target=self._dispatch_loop, name="sb-job-dispatcher", daemon=True
        )
        self._dispatcher.start()
        self._recover_stale()

    def stop(self) -> None:
        """停止调度与线程池，并把**正在跑的任务退回 pending**（v71h）。

        ## 为什么要退回（用户 2026-11-29 实测）

        01:08:36 关窗口时 `job=26` 正在「写入笔记」：
          · md 正文已写成功（3154 字）
          · 但 `items.status` 停在 `extracting`
          · `jobs.state` 停在 `running`、`updated_at` 不再更新

        重启后这条既不在「待审阅」也不在「失败」—— 界面「语音转写 99%」
        永远不动，要等 30 分钟回收阈值才自愈。

        `shutdown(wait=False, cancel_futures=True)` 是**直接放弃**在跑的
        线程，不写任何收尾。所以这里主动把残留 `running` 退回 `pending`
        （`attempts` 减一：这是进程的错，不是任务的错）。

        失败不抛：关程序时任何异常都不该阻止退出。
        """
        self._stop.set()
        if self._dispatcher:
            self._dispatcher.join(timeout=3)
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._asr_pool.shutdown(wait=False, cancel_futures=True)
        self._requeue_running_on_exit()

    def _requeue_running_on_exit(self) -> None:
        """把残留 running 退回 pending（v71h）。失败只记日志。"""
        try:

            def _run(conn: sqlite3.Connection) -> int:
                cur = conn.execute(
                    "UPDATE jobs SET state='pending', worker_token=NULL, "
                    "attempt_started_at=NULL, "
                    "attempts=MAX(COALESCE(attempts, 0) - 1, 0), "
                    "message=?, updated_at=? "
                    "WHERE state='running'",
                    ("程序退出时中断，已退回队列", now_iso()),
                )
                return cur.rowcount

            n = self.db.write(_run)
            if n:
                logger.warning("退出时把 %s 个运行中任务退回队列（重启后会接着跑）", n)
        except Exception:  # noqa: BLE001 - 关程序时不能因它失败
            logger.warning("退出时退回运行中任务失败", exc_info=True)

    def _recover_stale(self) -> None:
        """休眠唤醒后把残留 running 任务重置为 pending（断点续跑）。

        ## 为什么要把 attempts 减回去

        `_claim_next` 在领取时就 `attempts+1`。进程被关掉/电脑休眠时，
        那条任务根本没跑出结果就丢了 —— 这是**进程的错，不是任务的错**。
        不减的话，用户正常开合三次软件就会把一条队列任务判死（上限 3），
        而他什么错都没犯。
        """

        def _run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                # worker_token 一并清掉：上一轮的 token 已经无效，
                # 保留只会让"到底谁在跑"更难判断。
                "UPDATE jobs SET state='pending', worker_token=NULL, attempt_started_at=NULL, "
                "attempts=MAX(COALESCE(attempts, 0) - 1, 0), updated_at=? "
                "WHERE state='running'",
                (now_iso(),),
            )
            return cur.rowcount

        count = self.db.write(_run)
        if count:
            logger.warning("恢复 %s 个中断任务为 pending", count)

        self._recover_stuck_items()

    def _recover_stuck_items(self) -> None:
        """自愈：把「处理中」但对应任务已失败的条目拉回失败态。

        异常退出（例如 handler 抛异常）时，条目会永远停在 ai_processing /
        extracting —— 界面一直转圈，重试接口也因为状态不允许而直接拒绝。
        这里在启动时把这类残留条目落回可重试的失败态。

        ## 修过两个真 bug

        **一、这段代码从上线起一次都没成功过。**
        上一版的 SELECT 只取了 `i.id, j.last_error`，下面却读
        `row["status"]` —— `sqlite3.Row` 取不到这个列会抛 IndexError，
        被外层 `except Exception` 吞成一行 `[jobs] 自愈失败` 的 print。
        条目照样停在 extracting，用户照样看不到失败原因。

        **二、按 status 硬映射 kind，漏掉了最要命的那条路径。**
        上一版是「status=extracting 就去找 kind='extract' 的最新 job」。
        但转写失败时条目**仍然是 extracting**（pipeline 全程保持这个状态，
        直到最后才落 extracted），失败的 job 却是 asr —— 于是查不到，
        自愈不生效。job 33 / item 7 正好落在这个洞里：卡 3.5 小时、
        没有任何 error_reason。
        现在改成「取该条目最新的一条 failed job，按**它的 kind** 决定落哪个
        失败态」，不再依赖 status↔kind 的对应关系。
        """
        try:
            db = get_db()

            def _run(conn: sqlite3.Connection) -> int:
                # -- 第一步：先把"重试已用尽但还没被判死"的 pending 判死 --
                #
                # ## 为什么必须在这里补（这是回收与判死之间的接缝）
                #
                # 判死原本只写在 `_claim_next` 里。而启动时的顺序是：
                #   1. `_recover_stale()` → `reclaim_stale_running()` 把残留
                #      running 放回 **pending**（attempts 原样保留）；
                #   2. 本方法只查 `state='failed'` —— 看不到刚变 pending 的它；
                #   3. 于是条目继续停在 extracting，要等调度循环轮询到那一条
                #      才会判死。
                #
                # 实测后果（team-lead 在用户真实库副本上验的）：只跑
                # reclaim + 本方法，item 7 仍然是 `extracting` 且
                # `error_reason=None`。开机那几秒界面上它还是"转写中"，
                # 用户在这段时间点重试会被状态机拒绝（extracting 不允许 retry）。
                #
                # 所以启动自愈必须**自己**把这条接缝补上：一次跑完就收敛，
                # 不依赖调度循环的时序。
                exhausted = conn.execute(
                    "SELECT id, item_id, kind, attempts, last_error FROM jobs "
                    "WHERE state='pending' AND COALESCE(attempts, 0) >= ?",
                    (MAX_JOB_ATTEMPTS,),
                ).fetchall()
                for row in exhausted:
                    conn.execute(
                        "UPDATE jobs SET state='failed', worker_token=NULL, attempt_started_at=NULL, "
                        "last_error=?, updated_at=? WHERE id=? AND state='pending'",
                        (
                            f"已自动重试 {MAX_JOB_ATTEMPTS} 次仍未成功，已停止重试。"
                            f"历史错误：{str(row['last_error'] or '无')[:400]}",
                            now_iso(),
                            row["id"],
                        ),
                    )
                    logger.warning(
                        "启动自愈：job %s（item=%s kind=%s）attempts=%s 已达上限，判死",
                        row["id"],
                        row["item_id"],
                        row["kind"],
                        row["attempts"],
                    )
                if exhausted:
                    logger.warning(
                        "启动自愈：判死 %s 个重试已用尽但仍排队的历史任务",
                        len(exhausted),
                    )

                # -- 第二步：按"最新一条 failed job"回写条目状态 --
                rows = conn.execute(
                    "SELECT i.id AS item_id, i.status AS status, "
                    "       j.kind AS kind, j.last_error AS last_error "
                    "FROM items i "
                    "JOIN jobs j ON j.id = ("
                    "    SELECT MAX(j2.id) FROM jobs j2 "
                    "    WHERE j2.item_id = i.id AND j2.state = 'failed') "
                    "WHERE i.status IN ('ai_processing','extracting','asr_processing')"
                ).fetchall()
                fixed = 0
                for row in rows:
                    cur_status = str(row["status"] or "")
                    kind = str(row["kind"] or "")
                    # 只处理"确实会把条目卡在这个状态"的 job kind。
                    # ai_processing 的条目上若有一条 embed 失败，不该被写成
                    # ai_failed —— 那会把一条 AI 正在跑的任务判死。
                    if cur_status == "ai_processing":
                        if kind != "ai":
                            continue
                        fail_status, fail_reason = "ai_failed", "ai_internal_error"
                    else:
                        if kind not in ("extract", "asr", "ocr"):
                            continue
                        fail_status, fail_reason = "extract_failed", "extract_failed"

                    detail = str(row["last_error"] or "")[:500] or (
                        f"任务失败，未回写条目状态（{kind}）"
                    )
                    conn.execute(
                        "UPDATE items SET status=?, error_reason=?, "
                        "error_detail=? WHERE id=?",
                        (fail_status, fail_reason, detail, row["item_id"]),
                    )
                    fixed += 1
                return fixed

            count = db.write_tx(_run)
            if count:
                logger.warning("自愈 %s 个卡在处理中的条目（任务已失败）", count)
        except Exception as exc:  # noqa: BLE001
            logger.error("自愈失败（不影响启动）：%s", exc, exc_info=True)

    # -- 调度循环 ---------------------------------------------------------
    #: 健康检查：running 数超过它就告警。
    #:
    #: 正常情况**最多 1 条**（素材闸门保证同一时刻只有一条素材在跑）。
    #: 超过说明闸门失效或同素材内串了多条 —— 都是必须马上看见的异常。
    HEALTH_MAX_RUNNING = 1

    def health_check(self) -> dict[str, Any]:
        """队列健康快照 + 异常告警（证据 F 第 3 点）。

        ## 为什么必须有一条

        原始故障里"job 33 卡 3.5 小时、后面全部不动"这件事，
        **用户和我们都是靠手动翻数据库才发现的**。日志里一片安静：
        没有错误、没有告警、界面还显示"采集中"。
        一条队列卡住不报警，等于没有可观测性。

        判据选的是**当前能直接看出问题的形状**，不做趋势分析：
          · running 数 > `HEALTH_MAX_RUNNING`：闸门失效/并发串了；
          · 有 running 但另有 pending 在等：闸门被占（正常时同素材内
            也会短暂出现，所以只有"等的人不是同一条素材"才算异常）；
          · pending 里有已经超过阈值没被领走的（说明调度线程死了）。
        """
        running = self.db.query(
            "SELECT id, item_id, kind, attempts, updated_at FROM jobs WHERE state='running'"
        )
        pending = self.db.query(
            "SELECT item_id, MIN(id) AS first_id FROM jobs WHERE state='pending' "
            "GROUP BY item_id"
        )
        problems: list[str] = []

        if len(running) > self.HEALTH_MAX_RUNNING:
            problems.append(
                f"{len(running)} 个任务同时在跑（正常最多 {self.HEALTH_MAX_RUNNING} 个），"
                f"素材闸门可能失效，同一条素材上可能有并行执行体"
            )

        running_items = {int(r["item_id"]) for r in running if r["item_id"] is not None}
        blocked_items: list[int] = []
        if running_items:
            # 闸门只允许领同一条素材的任务。于是"别的素材在等"有两种含义，
            # **必须分开对待**（v71l，2026-11-30）：
            #
            #   ① 正常串行：前一条素材还在跑，后面的排队等它 —— 设计如此。
            #      实测一天刷 85 条 ERROR，全是这种："3 条素材在等，但闸门被
            #      item [7] 占着"。用户翻日志会以为程序坏了，真问题反而被淹。
            #   ② 真异常：闸门被**僵尸**占住（running 但没有心跳），或者
            #      等待时间远超单步上限 —— 那才是"贴链接真没反应"。
            #
            # 判据用「占闸那条有没有心跳」：有心跳 = ①，没心跳 = ②。
            gate_cutoff = self._gate_cutoff()
            live = {
                int(r["item_id"])
                for r in running
                if r["item_id"] is not None
                and str(r["updated_at"] or "") >= gate_cutoff
            }
            blocked_items = sorted(
                int(p["item_id"])
                for p in pending
                if p["item_id"] is not None and int(p["item_id"]) not in running_items
            )
            if blocked_items and not live:
                # 占闸的全都没心跳 → 真堵住了，必须报出来
                problems.append(
                    f"{len(blocked_items)} 条素材在等，但闸门被 "
                    f"{sorted(running_items)} 占着且**已无心跳** —— "
                    f"新提交的素材处理不了"
                )

        if problems:
            for msg in problems:
                logger.error("[队列告警] %s", msg)
        elif blocked_items:
            # 正常排队：只记 debug。不报 ERROR 不等于不管 —— 闸门是否真卡死
            # 由 `_evict_stale_gate_holders` / `reclaim_stale_running` 负责，
            # 它们动手时会有 warning。
            logger.debug(
                "闸门正常占用：item %s 在跑，%s 条素材排队中",
                sorted(running_items),
                len(blocked_items),
            )
        return {
            "running": len(running),
            "pending_items": len(pending),
            "problems": problems,
            "asr_workers": self.asr_workers,
            "inflight": len(self._inflight),
        }

    def _dispatch_loop(self) -> None:
        tick = 0
        while not self._stop.is_set():
            try:
                job = self._claim_next()
            except Exception as exc:  # noqa: BLE001
                # 以前这里是 `job = None`，**一行日志都没有**。
                # 后果：`_claim_next` 一旦反复抛（老库缺 worker_token 列、
                # 磁盘满、库被锁），整个队列就静默停摆 —— 界面全都显示
                # "排队中"，日志里一个字都没有，属于最难查的那类故障。
                logger.error("领取任务失败（调度继续）：%s", exc, exc_info=True)
                job = None
            if job is None:
                # 空闲时每 ~1 分钟检查一次僵尸（不必每 0.5 秒查一次库）
                tick += 1
                if tick % 120 == 1:
                    self.reclaim_stale_running()
                    # 与回收同一节奏跑一次健康检查：闸门被占这类问题
                    # 不会抛异常，只能靠主动看。
                    try:
                        self.health_check()
                    except Exception as exc:  # noqa: BLE001
                        logger.error("队列健康检查失败：%s", exc)
                time.sleep(0.5)
                continue
            self._run_job(job)

    def requeue_stalled(self, threshold_s: int = 600) -> int:
        """用户点「刷新」时把停滞任务退回队列（v71h）。

        ## 用户的问题（一针见血）

        「为什么需要有重启才能解决的问题，那刷新岂不是很鸡肋」

        **他说得对。** 实情是：`reclaim_stale_running()` 阈值 30 分钟，
        且只在空闲 tick 每 ~60 秒跑一次；而界面「刷新」只是 `pollAll()`
        ——重新拉一次接口数据。任务卡在 `running` 时，刷新一百次都还是
        那个数，因为**数据库里没变**。

        ## 这个方法

        用更短阈值（默认 600 秒 = 10 分钟，与前端 `taskStall.js` 的
        `STALL_MINUTES` 对齐）把停滞任务退回 pending。

        与 `reclaim_stale_running()` 的分工：
          · 那个 = 后台自愈（30 分钟，防真卡死无人管）
          · 这个 = 用户主动（10 分钟，看到卡住就能救）

        线程还在跑的那种不重入（会判失败）—— 与主回收同一取舍：
        Python 杀不掉线程，放回队列等于同一素材两个执行体并行跑。
        """
        from datetime import datetime, timedelta

        cutoff = (datetime.now() - timedelta(seconds=int(threshold_s))).replace(
            microsecond=0
        ).isoformat()

        with self._lock:
            alive = set(self._inflight)

        def _run(conn: sqlite3.Connection) -> int:
            rows = conn.execute(
                "SELECT id FROM jobs WHERE state='running' "
                "AND COALESCE(updated_at, '') < ?",
                (cutoff,),
            ).fetchall()
            n = 0
            for row in rows:
                jid = int(row["id"])
                if jid in alive:
                    # 线程还活着 → 只能判失败（不能重入），交给用户重采
                    conn.execute(
                        "UPDATE jobs SET state='failed', worker_token=NULL, "
                        "attempt_started_at=NULL, last_error=?, updated_at=? "
                        "WHERE id=? AND state='running'",
                        (
                            f"任务超过 {int(threshold_s) // 60} 分钟没有任何进展"
                            f"（执行线程未能退出）。可以点「重新采集」再试一次。",
                            now_iso(),
                            jid,
                        ),
                    )
                else:
                    conn.execute(
                        "UPDATE jobs SET state='pending', worker_token=NULL, "
                        "attempt_started_at=NULL, "
                        "attempts=MAX(COALESCE(attempts, 0) - 1, 0), "
                        "message=?, updated_at=? WHERE id=? AND state='running'",
                        ("刚才卡住了，已重新排队", now_iso(), jid),
                    )
                n += 1
            return n

        n = int(self.db.write(_run) or 0)
        if n:
            logger.warning("用户刷新：把 %s 个停滞任务退回队列（阈值 %s 秒）", n, threshold_s)

        # v71j：jobs 表之外还有一类卡死，上面那段永远管不到。
        stuck = self.repair_orphan_items(threshold_s=threshold_s)
        return int(n) + int(stuck)

    def repair_orphan_items(self, threshold_s: int = 600) -> int:
        """把「处理中但没有活任务」的条目落回失败态（v71j）。

        ## 用户的反馈

        「老问题，但点击刷新没用，重启有用」—— 而 v71h 已经让刷新真的
        调用 `requeue_stalled()` 了，为什么还是救不回来？

        ## 上面 `requeue_stalled` 的盲区

        它只扫 `jobs` 表：把 `jobs.state='running'` 且 `updated_at` 太旧的
        退回 pending。但**没有 job 可退的时候它什么都不做**。

        有三种情况会让 `items.status` 停在处理中，而 jobs 表里没有一条
        running/pending 的任务：

          ① job 已经跑完（state=done），但收尾的 `ingest.transition(...)`
             因为状态机不允许而抛异常。`pipeline._mark_raw_ready` 里那段
             `except` 会写 `transition_failed`，可如果连那条 update 都失败，
             条目就原样停在 extracting；
          ② job 行被级联删掉 / 库被外部脚本改过（用户提到过"脚本误改"）；
          ③ `enqueue` 抛异常，job 从未落库，而条目已经被 transition 到
             extracting（`items.py` 那段是"清了条目再重抛"，但别的路径没有）。

        这三种下 `requeue_stalled` 的 SELECT 返回 0 行 → 刷新等于没做事，
        用户只能重启（重启时 `_recover_stuck_items()` 会把它们兜住）——
        这正是"刷新没用、重启有用"的机理。

        ## 这里做什么

        找出 `items.status IN ('extracting','queued','ai_processing')`
        且**没有任何 running/pending job**、且**状态已经超过 threshold_s
        没动**的条目，落回可重试的失败态并写清原因。

        为什么是"落失败"而不是"退回队列"：
          · 退回 queued 需要知道该重跑哪个 kind，而这三种情况的 kind 已丢失；
          · 失败态用户能看见（审阅区显示 extract_failed）、能重试
            （extract_failed → queued 是合法迁移），也有明确的原因文字。
        把不可知的东西摊开成一个可操作的状态，比偷偷排队再卡一次诚实。

        ## 判据为什么用 items.created_at 而不是别的时间

        items 表没有 updated_at（见 schema）。处理中的条目里 created_at
        就是它进入流水线的时间；超过阈值还在处理中，本身就说明它没在动。
        真在跑的任务，jobs 表一定是 running —— 会被上面那段先救走，
        不会走到这里。

        Args:
            threshold_s: 多久没动静算卡死（与 requeue_stalled 同一阈值）

        Returns:
            修复的条目数
        """
        from datetime import datetime, timedelta

        cutoff = (datetime.now() - timedelta(seconds=int(threshold_s))).replace(
            microsecond=0
        ).isoformat()

        def _run(conn: sqlite3.Connection) -> int:
            # ① 有活任务的一律不动 —— 那些真在跑，或者会被上面的 jobs 回收救走
            rows = conn.execute(
                """
                SELECT i.id AS item_id, i.status AS status, i.created_at AS created_at
                FROM items i
                WHERE i.status IN ('extracting', 'queued', 'ai_processing')
                  AND COALESCE(i.created_at, '') < ?
                  AND NOT EXISTS (
                      SELECT 1 FROM jobs j
                      WHERE j.item_id = i.id AND j.state IN ('running', 'pending')
                  )
                """,
                (cutoff,),
            ).fetchall()
            if not rows:
                return 0

            n = 0
            for row in rows:
                st = str(row["status"] or "")
                # 处理中的状态该落到哪个失败态：与 `_recover_stuck_items` 同一口径
                fail_status = "ai_failed" if st == "ai_processing" else "extract_failed"
                conn.execute(
                    "UPDATE items SET status=?, error_reason=?, error_detail=? WHERE id=?",
                    (
                        fail_status,
                        "job_lost",
                        (
                            f"任务已丢失：条目在「{st}」停留超过 "
                            f"{int(threshold_s) // 60} 分钟，但队列里没有对应的"
                            f"运行中/排队任务（可能是迁移失败或任务记录被清理）。"
                            f"点「重试」会重新排队。"
                        )[:500],
                        row["item_id"],
                    ),
                )
                logger.warning(
                    "用户刷新：条目 %s 卡在 %s 且无活跃 job（created_at=%s），落为 %s",
                    row["item_id"],
                    st,
                    row["created_at"],
                    fail_status,
                )
                n += 1
            return n

        try:
            return int(self.db.write(_run) or 0)
        except Exception as exc:  # noqa: BLE001 - 修复失败不该让刷新整个失败
            logger.error("修复孤儿条目失败（不影响刷新）：%s", exc, exc_info=True)
            return 0

    def reclaim_stale_running(self) -> int:
        """把卡死的 running 任务放回 pending（否则它独占素材闸门）。

        ## 为什么需要

        `_claim_next` 的素材闸门假设"running 的 job 最终会结束"。
        一旦 handler 永远不返回（网络卡住的模型下载、死锁的引擎初始化），
        那条 job 就永远 running，**其它所有素材都排不上** —— 用户看到
        「第一条转写中」卡几小时，后面不动，也没有任何报错。

        判据是 `updated_at` 超过 `STALE_RUNNING_SECONDS` 没动过。
        worker 每推一次进度都会更新它（`set_item_progress` /
        `set_item_stage`），所以**真在干活的任务不会被误杀**。

        ## 回收之后必须防止立刻重入（这是 job 33 的真根因）

        改数据库状态**动不了那个线程**。所以回收之后：
          · 那条 job 会被 `_claim_next` 重新领走（attempts+1）；
          · 原线程还在跑，它继续写进度 → updated_at 又被刷活；
          · 30 分钟后再回收一次 → 又 +1 …… attempts 一路涨到 11，
            而且同一个 item 上有两条、三条线程在并行转写。

        按"线程还在不在本进程里"分两种处理：

        **① 线程已不在（进程重启残留 / 池子已回收）** → 放回 pending 重试。
           原来的做法。这条路径是安全的：没有第二个执行体。

        **② 线程还在**（`_inflight` 里有它）→ **判失败，不重入**。
           为什么不能放回 pending：Python 杀不掉线程，放回去等于让
           同一个 item 上有两个执行体并行跑 CPU 推理，只会更慢更乱。
           但也不能什么都不做 —— 它会一直占着 `_claim_next` 的素材闸门，
           后面所有素材都排不上（原始故障的"后面全部不动"）。
           所以判 failed：闸门立刻放开，条目落成用户看得见的失败态
           （红块 + 重试按钮），僵尸线程后续的写回被 token 挡掉。

        ## 为什么不会误杀"只是慢"

        判据是 `updated_at` 30 分钟没动过。真正在干活的每一段都会刷新它：
        转写每个分片报一次、下载每 5MB 报一次（见
        `media_service.resolve_local` 的心跳）、OCR 每帧报一次。
        """
        from datetime import datetime, timedelta

        # **必须与 `vault.now_iso()` 完全同格式**（`isoformat()`，T 分隔）。
        # 这里曾经写成 `isoformat(sep=" ")`（空格分隔），于是
        #   "2026-11-26T10:00:00" < "2026-11-26 10:00:00"
        # 恒为 False —— 回收永远一条都不命中，而且看起来"代码跑了"。
        # 字符串比较时间只在**格式完全一致**时才等价于时间比较。
        cutoff = (datetime.now() - timedelta(seconds=STALE_RUNNING_SECONDS)).replace(
            microsecond=0
        ).isoformat()

        with self._lock:
            alive = set(self._inflight)

        def _run(conn: sqlite3.Connection) -> tuple[int, int]:
            # 只回收**已经超时**的 running。updated_at 是 ISO 字符串，
            # 同格式下字典序 == 时间序，可以直接比较（now_iso 就是这个格式）。
            rows = conn.execute(
                "SELECT id, kind, item_id, attempts FROM jobs WHERE state='running' "
                "AND COALESCE(updated_at, '') < ?",
                (cutoff,),
            ).fetchall()
            if not rows:
                return 0, 0

            reclaimed = failed = 0
            for row in rows:
                job_id = int(row["id"])
                if job_id in alive:
                    # 线程还在 → 判死，别重入（见方法注释 ②）。
                    conn.execute(
                        "UPDATE jobs SET state='failed', worker_token=NULL, attempt_started_at=NULL, last_error=?, "
                        "updated_at=? WHERE id=? AND state='running'",
                        (
                            f"任务超过 {STALE_RUNNING_SECONDS // 60} 分钟没有任何进展，"
                            f"判定为卡死（执行线程未能退出）。"
                            f"已停止本次任务，可以点「重新采集」再试一次。",
                            now_iso(),
                            job_id,
                        ),
                    )
                    self._fail_item_after_exhaustion(
                        conn, row["item_id"], str(row["kind"] or ""), int(row["attempts"] or 0)
                    )
                    failed += 1
                    continue
                conn.execute(
                    "UPDATE jobs SET state='pending', worker_token=NULL, attempt_started_at=NULL, last_error=?, "
                    "updated_at=? WHERE id=? AND state='running'",
                    (
                        f"任务超过 {STALE_RUNNING_SECONDS // 60} 分钟没有进展，"
                        f"已自动放回队列重试",
                        now_iso(),
                        job_id,
                    ),
                )
                reclaimed += 1
            return reclaimed, failed

        try:
            reclaimed, failed = self.db.write_tx(_run)
        except Exception as exc:  # noqa: BLE001
            logger.error("回收僵尸任务失败（不影响调度）：%s", exc)
            return 0
        if failed:
            logger.warning(
                "判死 %s 个卡死的 running 任务（线程仍在进程内，无法重入）", failed
            )
        if reclaimed:
            logger.warning("回收 %s 个卡死的 running 任务（放回队列重试）", reclaimed)
        return reclaimed + failed

    @staticmethod
    def _gate_cutoff() -> str:
        """素材闸门的"还算活跃"时间下界（ISO 字符串，与 `now_iso()` 同格式）。

        ## 取 `STALE_RUNNING_SECONDS` 而不是更短

        这个值的含义是"多久没有心跳就认为它不在干了"。它必须**大于**
        任何单步阻塞的正常耗时，否则会把真在干活的任务挤下闸门，造成
        同一条素材上出现两个执行体。

        当前的单步上限（都写在代码里，改一边要一起看）：
          · yt-dlp 下载 / 转码：`asr_service.download_audio` 的 `timeout=900`
            （15 分钟）；走代理回退时会跑两次，最坏 ~30 分钟；
          · 原视频直链下载：`media_service.resolve_local` 的
            `httpx.Timeout(10.0, read=180.0)`，靠 5MB 心跳续命，不是时间上限；
          · faster-whisper 转写：无硬超时，但每个分段都会回调
            `on_progress`（30 秒音频一段），10 分钟素材 ≈ 每 10 秒一次心跳。

        **所以 30 分钟这个值刚好等于"下载最坏情况"**，对下载阶段是临界值 ——
        这就是为什么下载阶段必须有心跳（见 `media_service._stream_to_file`
        与 `asr_service` 的 `--newline` 进度读取）：有心跳就不依赖这个阈值。
        """
        from datetime import datetime, timedelta

        return (datetime.now() - timedelta(seconds=STALE_RUNNING_SECONDS)).replace(
            microsecond=0
        ).isoformat()

    def _evict_stale_gate_holders(self, conn: sqlite3.Connection) -> int:
        """把"占着闸门但已经没心跳"的 running job 就地处理掉。

        ## 为什么不能只靠 `reclaim_stale_running`

        那个方法在 `_dispatch_loop` 里**只在空闲 tick 调用**（约 1 分钟一次）。
        而闸门是每次 `_claim_next` 都读的 —— 也就是说闸门被僵尸占住的
        每一秒，用户贴的链接都进不来。同一轮里顺手让开，代价只有一条
        UPDATE，收益是"采集不会整个停摆"。

        ## 两种情形分开处理（与 `reclaim_stale_running` 同一套判断）

        · 线程**不在本进程**（崩溃/重启残留）→ 放回 pending 重试；
        · 线程**还在本进程**（杀不掉）→ 判失败，别再重入。
        两条路都会把闸门放开。
        """
        rows = conn.execute(
            "SELECT id, kind, item_id, attempts, worker_token FROM jobs "
            "WHERE state='running' AND item_id IS NOT NULL "
            "  AND COALESCE(updated_at, '') < ?",
            (self._gate_cutoff(),),
        ).fetchall()
        if not rows:
            return 0

        with self._lock:
            alive = set(self._inflight)

        moved = 0
        for row in rows:
            job_id = int(row["id"])
            attempts = int(row["attempts"] or 0)
            # 判死的门槛比 `MAX_JOB_ATTEMPTS` 低一档：**已经被回收过的**
            # 任务再卡一次就说明不是偶发，继续放回去只会让它反复占闸门。
            #
            # 这一条是"不阻塞其他素材"的关键。只让出+放回 pending 是不够的
            # —— 它 id 更小，下一轮 `_claim_next` 又会先领到它，用户新贴的
            # 素材照样排在后面（实测：让出后新素材仍然领不到）。
            # 判死之后它退出队列，闸门真正空出来。
            if job_id in alive or attempts >= 1:
                why = (
                    "执行线程未能退出"
                    if job_id in alive
                    else f"已被回收重试 {attempts} 次仍然再次卡住"
                )
                conn.execute(
                    "UPDATE jobs SET state='failed', worker_token=NULL, attempt_started_at=NULL, last_error=?, "
                    "updated_at=? WHERE id=? AND state='running'",
                    (
                        f"任务超过 {STALE_RUNNING_SECONDS // 60} 分钟没有任何进展，"
                        f"判定为卡死（{why}）。已停止本次任务并让出队列闸门，"
                        f"其它素材可以继续处理。可以点「重新采集」再试一次。",
                        now_iso(),
                        job_id,
                    ),
                )
                self._fail_item_after_exhaustion(
                    conn, row["item_id"], str(row["kind"] or ""), attempts
                )
            else:
                # 第一次被发现卡住 → 放回 pending 重试（可能是环境抖动）。
                conn.execute(
                    "UPDATE jobs SET state='pending', worker_token=NULL, attempt_started_at=NULL, last_error=?, "
                    "updated_at=? WHERE id=? AND state='running'",
                    (
                        f"任务超过 {STALE_RUNNING_SECONDS // 60} 分钟没有进展，"
                        f"已放回队列重试（并让出闸门）",
                        now_iso(),
                        job_id,
                    ),
                )
            moved += 1

        if moved:
            logger.warning(
                "素材闸门被 %s 个无心跳的 running 任务占着，已就地让开"
                "（否则用户新提交的素材一个都进不来）",
                moved,
            )
        return moved

    def _claim_next(self) -> dict[str, Any] | None:
        """原子地领取一个任务：**按素材提交顺序，一条素材跑完再跑下一条**。

        为什么不能只写 `ORDER BY id ASC`：
          调度线程是「领一条 → 丢进池子 → 立刻领下一条」，而 extract 走通用池、
          asr 走独立池 —— 两个池子并行。所以哪怕排序正确，第二条素材的 asr
          也会和第一条素材的 extract 同时跑，本机 CPU 上 asr 反而先结束，
          用户看到的仍然是「后面的任务先转写完了」。

        所以这里加两道闸：
          1) 同一条素材内部：任务严格按 id 先后（extract 没完就不排 asr）；
          2) 素材之间：**已有任务在跑时，只允许领同一条素材的任务** ——
             换素材必须等上一条整条做完。
        跨素材的先后按「该素材首个任务的 id」算，也就是提交顺序。

        `item_id` 为 NULL 的后台任务（reindex 等）不参与素材闸门，照旧可比。

        ## 领取时做的两件额外的事

        1. **生成 worker_token** 写进 job，并放进返回的 dict。
           handler 的每次写回都带它做条件，旧线程（回收后残留的那个）
           自动失效 —— 详见 `MAX_JOB_ATTEMPTS` 与 migrations 里的说明。
        2. **attempts 到顶就判死**，不再领取。
           这一条是"无限循环"的终点：没有它，reclaim → 重领 → 再 reclaim
           会转到天荒地老（job 33 的 attempts=11）。
        """

        def _run(conn: sqlite3.Connection) -> dict[str, Any] | None:
            # 谁在跑？有的话只能继续给同一条素材派活。
            #
            # ## 这条闸门曾经让整个采集功能瘫痪
            #
            # 判据只看 `state='running'`。于是一条永远不结束的 job
            # （item 7 的 asr 卡了 3.5 小时）就把闸门永久占住了 ——
            # 这 3.5 小时里**用户新贴的任何链接都不会被处理**。
            # 用户的感受不是"某条转写卡了"，而是"采集功能坏了、贴链接没反应"。
            #
            # 所以闸门必须只认**真的还在跑**的 job：
            #   · `updated_at` 在 `STALE_RUNNING_SECONDS` 内的（有心跳）；
            #   · 或者确实是本进程 in-flight 的（线程活着，只是刚超过阈值，
            #     下一轮 reclaim 会处理它）。
            # 超过阈值又不在 in-flight 的 → 不占闸，让队列继续往下走。
            # 那条僵尸 job 由 `reclaim_stale_running` 负责判死，不归这里管。
            running = conn.execute(
                "SELECT id, item_id FROM jobs "
                "WHERE state='running' AND item_id IS NOT NULL "
                "  AND COALESCE(updated_at, '') >= ? "
                "ORDER BY id ASC LIMIT 1",
                (self._gate_cutoff(),),
            ).fetchone()
            running_item = int(running["item_id"]) if running is not None else None

            # 兜底：库里 running 但已经超时（僵尸）→ 说明闸门该让开了，
            # 顺手判死它，别等下一轮 reclaim（那一轮要等 ~1 分钟）。
            self._evict_stale_gate_holders(conn)

            # 循环：为了让"判死"这一支不会把整个队列拖成空转。
            #
            # 判死时这条 job 已经变 failed，但那条 SQL 是在**同一个写事务里**
            # 才生效 —— 单次取一条 + 返回 None 的话，调度线程下一轮又会选到
            # 同一条（它还没提交），0.5 秒一次地空转。所以这里一次把待选池
            # 捞出来遍历：判死一条就接着看下一条。
            #
            # 上限 20 只是防"意外情况下死循环"的护栏；正常不会超过几条。
            for _ in range(20):
                if running_item is not None:
                    row = conn.execute(
                        "SELECT * FROM jobs WHERE state='pending' AND item_id=? "
                        "ORDER BY id ASC LIMIT 1",
                        (running_item,),
                    ).fetchone()
                else:
                    # 没有在跑的 → 取「提交最早的素材」的第一个待办任务；
                    # 同一素材内部按 id（extract 在前、asr 在后）。
                    #
                    # `item_id IS NULL` 的后台任务（reindex / backfill 之类）要排**最后**：
                    # SQLite 升序里 NULL 最小，不加这一列它们会抢在所有素材前面，
                    # 用户点了重建索引之后采集会先停住（实测被测试逮住过一次）。
                    row = conn.execute(
                        "SELECT * FROM jobs j WHERE j.state='pending' "
                        "ORDER BY CASE WHEN j.item_id IS NULL THEN 1 ELSE 0 END, "
                        "         (SELECT MIN(j2.id) FROM jobs j2 "
                        "          WHERE j2.item_id = j.item_id), "
                        "         j.id ASC "
                        "LIMIT 1"
                    ).fetchone()

                if row is None:
                    return None

                # attempts 到顶 → 永远不再领取，就地判死。
                #
                # 为什么判死必须放在"领取前"这一步，而不是 handler 里：
                # handler 可能根本不返回（模型下载卡死、ffmpeg 被锁），
                # 而这里是唯一"确定会被执行到"的地方。代价是要在 _claim_next
                # 里塞一段副作用，但换来的是循环一定有终点。
                if int(row["attempts"] or 0) >= MAX_JOB_ATTEMPTS:
                    conn.execute(
                        "UPDATE jobs SET state='failed', worker_token=NULL, attempt_started_at=NULL, "
                        "last_error=?, updated_at=? WHERE id=? AND state='pending'",
                        (
                            f"已自动重试 {MAX_JOB_ATTEMPTS} 次仍未成功，已停止重试。"
                            f"历史错误：{str(row['last_error'] or '无')[:400]}",
                            now_iso(),
                            row["id"],
                        ),
                    )
                    logger.error(
                        "job %s（item=%s kind=%s）重试 %s 次仍失败，判死",
                        row["id"],
                        row["item_id"],
                        row["kind"],
                        MAX_JOB_ATTEMPTS,
                    )
                    # 判死必须**同时**回写条目状态：只把 job 置 failed 的话，
                    # items.status 还停在 extracting，界面上它永远"转写中"，
                    # 既没有红块也没有重试按钮 —— 用户完全无法自救。
                    self._fail_item_after_exhaustion(
                        conn, row["item_id"], str(row["kind"] or ""), MAX_JOB_ATTEMPTS
                    )
                    continue

                token = uuid.uuid4().hex
                now = now_iso()
                # `attempt_started_at` 每次领取都刷新：前端计时器显示的是
                # "本次尝试跑了多久"。用 created_at 的话，reclaim 重试 11 次
                # 会累加成「⏱ 3:29:07」，用户以为程序跑崩了；而且
                # `_stage_progress` 用它估进度（elapsed/45s），卡住的 job
                # 会被算成"已推进到 80%"，进度条假装快完成了。
                cur = conn.execute(
                    "UPDATE jobs SET state='running', attempts=attempts+1, "
                    "worker_token=?, attempt_started_at=?, updated_at=? "
                    "WHERE id=? AND state='pending'",
                    (token, now, now, row["id"]),
                )
                # 竞态兜底：另一线程抢先改了这个任务就不再返回它
                if cur.rowcount == 0:
                    return None
                claimed = dict(row)
                # row 是 UPDATE 之前的快照，attempts 还是旧值 —— 用新值，
                # 否则调用方看到的次数永远差一，判死逻辑也会跟着错。
                claimed["attempts"] = int(row["attempts"] or 0) + 1
                claimed["worker_token"] = token
                return claimed
            return None

        return self.db.write_tx(_run)

    def _fail_item_after_exhaustion(
        self,
        conn: sqlite3.Connection,
        item_id: Any,
        kind: str,
        attempts: int,
    ) -> None:
        """job 重试用尽 → 把条目落到**用户看得见、可重试**的失败态。

        ## 为什么必须在队列层做，而不是指望 handler

        handler 可能根本没跑到收尾（卡在下载/推理里被 reclaim 掉了）。
        如果只把 job 置 failed，`items.status` 会永远停在 extracting ——
        界面一直转圈、重试接口因为状态不允许也直接拒绝，用户彻底卡死。
        （这正是 job 33 / item 7 的现场：3.5 小时无任何 error_reason。）

        ## 落哪个失败态

        按 job kind 分，不能一律 ai_failed：
        · asr / ocr / extract → `extract_failed`（前端归入「待采集」组，
          点重试会重跑抓取+转写，是对的路径）
        · ai / embed / layout / suggest → `ai_failed`（正文已经有了，
          重试只该重跑加工，不该把采集整条重跑）
        · audio → **不动条目**（见下面 v71m 说明）
        · 其它/后台任务（item_id 为空）→ 不动条目
        """
        if item_id is None:
            return
        try:
            iid = int(item_id)
        except (TypeError, ValueError):
            return

        # v71m（2026-11-30）：`audio` 只是"顺手把 mp3 存下来"，正文早就
        # 用字幕拿到了。它失败**绝不能**把条目打成 extract_failed ——
        # 那会让一条本来可用的笔记变成"采集失败"，而且用户点「重新采集」
        # 会重跑抓取+转写，正好回到我们要消除的那个问题。
        # handler 内部已经只记 warning，这里同样什么都不做。
        if kind == "audio":
            logger.warning(
                "item %s 的音频归档任务重试用尽（%s 次），仅未保留 MP3，条目状态不变",
                iid,
                attempts,
            )
            return

        if kind in ("asr", "ocr", "extract"):
            target, reason = "extract_failed", "extract_failed"
            label = "采集/转写"
        elif kind in ("ai", "embed", "layout", "suggest"):
            target, reason = "ai_failed", "ai_internal_error"
            label = "加工"
        else:
            return

        detail = (
            f"{label}任务已自动重试 {attempts} 次仍未成功，已停止重试。"
            f"可以点「重新采集」再试一次；反复失败请查看日志里的具体报错。"
        )
        # v73：终态守卫。已 reviewed/archived 的条目（比如补传视频重跑 ASR）
        # 重试耗尽时不能被打回失败态 —— 用户对已入库内容看到"采集失败"
        # 完全无从理解，且状态机本就没有 reviewed→extract_failed 这条边。
        row = conn.execute("SELECT status FROM items WHERE id = ?", (iid,)).fetchone()
        if row is None or str(row["status"] or "") in ("reviewed", "archived", "cancelled"):
            logger.warning("item %s 已是终态，跳过判死回写（%s）", iid, kind)
            return
        # 仍用 UPDATE 而非 transition（保留"人改过状态"竞态下的兜底能力），
        # 但 WHERE 再守一次中间态，防读后写之间又被人核准。
        conn.execute(
            "UPDATE items SET status=?, error_reason=?, error_detail=? "
            "WHERE id=? AND status NOT IN ('reviewed','archived','cancelled')",
            (target, reason, detail[:500], iid),
        )
        logger.error(
            "item %s 因 %s 任务重试用尽落为 %s（%s 次）", iid, kind, target, attempts
        )

    def _rescue_item_if_stuck(
        self, conn: sqlite3.Connection, job_id: int, token: str
    ) -> None:
        """任务失败时，如果条目还卡在"处理中"，立刻把它拉回失败态。

        ## 为什么还需要这一步（已经有了 `_fail_item_after_exhaustion`）

        那条只在"attempts 用尽"时触发。但**第一次**失败更常见：
        handler 抛异常 -> job 变 failed -> 条目还停在 extracting。此时：
          · `reclaim_stale_running` 不管它（job 已经不是 running）；
          · `_recover_stuck_items` 只在**启动时**跑一次；
          -> 用户要等到下次重启软件才能看到红块和重试按钮。
        实测症状就是这样：界面一直「转写中」，关掉重开才变「失败」。

        ## 为什么只救"处理中"的状态

        handler 可能已经**正确地**把条目落到了某个确定状态
        （例如 asr 在有正文时保留 extracted 并标记 asr_failed）。
        那时无条件覆盖会把"采集成功"打成"采集失败"。
        所以只动这三个中间态，其余一概不碰。

        ## 为什么校验 token

        被回收后残留的旧线程跑完也会走到这里。它不该再改条目 ——
        那条 job 已经由新线程接管了。
        """
        row = conn.execute(
            "SELECT item_id, kind, worker_token FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        if row is None:
            return
        if token and str(row["worker_token"] or "") != token:
            return
        if row["item_id"] is None:
            return
        iid = int(row["item_id"])
        kind = str(row["kind"] or "")

        cur = conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()
        if cur is None:
            return
        status = str(cur["status"] or "")
        if status not in ("extracting", "asr_processing", "ai_processing"):
            return

        if status == "ai_processing" and kind in ("ai", "embed", "layout", "suggest"):
            target, reason = "ai_failed", "ai_internal_error"
        elif kind in ("asr", "ocr", "extract"):
            target, reason = "extract_failed", "extract_failed"
        elif kind == "audio":
            # v71m：音频归档失败不该动条目状态（正文已经好了）。
            # 这里显式返回，不要落到下面那条"无法判定目标失败态"的 warning ——
            # 那会让日志看起来像出了未知问题。
            return
        else:
            # 不认识的 kind 组合时**不猜**：宁可留给启动自愈，
            # 也不要把一条 AI 任务打成采集失败（那样重试路径就错了）。
            logger.warning(
                "item %s 卡在 %s 且 %s 任务失败，无法判定目标失败态，留给启动自愈",
                iid,
                status,
                kind,
            )
            return

        conn.execute(
            "UPDATE items SET status=?, error_reason=?, error_detail=? WHERE id=?",
            (
                target,
                reason,
                f"任务执行失败（{kind}），已停止本次处理。"
                f"可以点「重新采集」再试一次；具体报错见任务详情。",
                iid,
            ),
        )
        logger.warning(
            "item %s 卡在 %s 而 %s 任务已失败，已拉回 %s", iid, status, kind, target
        )

    def _rescue(self, item_id: int | None, job_id: int, token: str, kind: str) -> None:
        """`_rescue_item_if_stuck` 的包装：绝不能因为救援失败再抛一次。"""
        if item_id is None:
            return

        def _run(conn: sqlite3.Connection) -> None:
            self._rescue_item_if_stuck(conn, job_id, token)

        try:
            self.db.write(_run)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "救援 item %s（job %s kind=%s）失败：%s", item_id, job_id, kind, exc
            )

    def _run_job(self, job: dict[str, Any]) -> None:
        kind = job.get("kind") or ""
        handler = self._handlers.get(kind)
        job_id = int(job["id"])
        item_id = job.get("item_id")
        token = str(job.get("worker_token") or "")

        if handler is None:
            self._finish(job_id, "failed", f"未注册的 job kind: {kind}", token)
            return

        # 立刻登记 in-flight：即使池子还没真正开跑，这段时间里它也算
        # "本进程正在跑它"，回收逻辑据此不会马上重复领取。
        with self._lock:
            self._inflight[job_id] = token

        # `audio`（只下载归档 MP3）走**通用池**，不走 asr 池。
        #
        # v71m 判断依据：asr 池在 CPU-only 上被夹到 1 个线程（见初始化处），
        # 把音频下载放进去会和转写抢同一个唯一线程 —— 一条视频在转写时，
        # 另一条的 mp3 下载得干等十几分钟。而下载是 IO 密集、几乎不吃 CPU，
        # 和转写不同质，本来就该并行。通用池有 2 个线程，够用。
        pool = self._asr_pool if kind == "asr" else self._pool
        try:
            pool.submit(self._execute, job_id, item_id, kind, handler, token)
        except RuntimeError:
            with self._lock:
                self._inflight.pop(job_id, None)
            self._finish(job_id, "failed", "任务池已关闭", token)

    def _execute(
        self,
        job_id: int,
        item_id: int | None,
        kind: str,
        handler: Callable[[int], Any],
        token: str = "",
    ) -> Any:
        """跑一个 handler，并把结果/异常**无条件**落回 jobs 表。

        ## 为什么要 `BaseException` 而不只是 `Exception`

        `KeyboardInterrupt` / `SystemExit` 不继承 Exception。handler 里
        任何一次 `sys.exit()`（第三方库里很常见）会让任务线程直接结束，
        job 永远 running、没有 last_error —— 界面表现为"卡死且无原因"。
        这不是理论问题：本进程曾经因为 ffmpeg 包装器调 `sys.exit(1)`
        而丢掉过整个 job 的失败原因。

        ## 为什么 finally 里也要写终态

        `_finish` 自己失败（DB 锁超时/磁盘满）时以前是 `except: pass`，
        于是 job 停在 running，30 分钟后被 reclaim 再来一轮 —— 无限循环。
        现在 _finish 失败会记日志 + 重试一次，并且 finally 里兜底清 in-flight。
        """
        try:
            # 把凭据放进线程上下文：pipeline 的 `_stage` / `_progress` 只拿得到
            # item_id，全靠这里把 token 传下去（见 `_token_cond`）。
            self._local.job_id = job_id
            self._local.token = token
            result = handler(item_id) if item_id is not None else handler(0)
        except BaseException as exc:  # noqa: BLE001 - 见上面的说明，必须含 BaseException
            detail = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=8)}"
            logger.error(
                "job %s（item=%s kind=%s）执行失败：%s", job_id, item_id, kind, exc, exc_info=True
            )
            # **顺序很重要**：先救援条目，再写 job 终态。
            #
            # `_finish` 会把 worker_token 置成 NULL（表示"这个 job 不再
            # 有人在跑"）。救援要靠 token 判断"我是不是当前持有者"，
            # 放到 _finish 之后自己就认不出自己了 —— 实测第一次跑就踩到。
            self._rescue(item_id, job_id, token, kind)
            self._finish(job_id, "failed", detail[:2000], token)
            return None
        else:
            self._finish(job_id, "done", None, token)
            return result
        finally:
            self._local.job_id = None
            self._local.token = None
            self._progress.pop(job_id, None)
            with self._lock:
                # 只有 token 对得上才摘除：如果这期间 job 已被回收并换了一个
                # token 重新领取，新线程会自己登记，别把它误删。
                if self._inflight.get(job_id) == token:
                    self._inflight.pop(job_id, None)

    def _finish(
        self,
        job_id: int,
        state: str,
        error: str | None,
        token: str = "",
    ) -> None:
        """写 job 终态。

        `token` 非空时校验：只有**当前持有这个 job 的线程**才能写终态。
        否则会出现这一幕 —— 旧线程被回收后终于跑完，把一条已经重跑
        成功的 job 改成 failed（或反之），用户看到的结果与真实相反。
        """

        def _run(conn: sqlite3.Connection) -> int:
            if token:
                cur = conn.execute(
                    "UPDATE jobs SET state=?, last_error=?, updated_at=?, "
                    "worker_token=NULL, attempt_started_at=NULL "
                    "WHERE id=? AND worker_token=?",
                    (state, error, now_iso(), job_id, token),
                )
            else:
                cur = conn.execute(
                    "UPDATE jobs SET state=?, last_error=?, updated_at=?, "
                    "worker_token=NULL, attempt_started_at=NULL "
                    "WHERE id=?",
                    (state, error, now_iso(), job_id),
                )
            return int(cur.rowcount)

        # 原来这里是 `except Exception: pass` —— 写终态失败等于 job 永远
        # running，之后被 reclaim 反复重领。至少要留痕，并且重试一次
        # （写失败几乎都是 SQLite busy，几十毫秒后就好了）。
        last_exc: Exception | None = None
        for attempt in (1, 2):
            try:
                changed = self.db.write(_run)
                if token and changed == 0:
                    # token 已被替换 → 这是一条尸体的迟到写回，丢弃是正确的。
                    logger.warning(
                        "job %s 的终态写回被丢弃（已被重新领取，token 不匹配）", job_id
                    )
                return
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                logger.error(
                    "写 job %s 终态失败（第 %s 次）state=%s：%s", job_id, attempt, state, exc
                )
                time.sleep(0.2)
        # v58 / T1.11：两次都失败原来直接 return —— job 永远停在 running，
        # 只能等 30 分钟回收。最后用**独立连接**直写（绕过可能堵着的 writer 队列）。
        try:
            conn = sqlite3.connect(self.db.db_path, timeout=5.0)
            try:
                conn.execute(
                    "UPDATE jobs SET state=?, last_error=?, updated_at=?, "
                    "worker_token=NULL WHERE id=?",
                    (state, f"终态写回失败（已兜底）：{last_exc}", now_iso(), job_id),
                )
                conn.commit()
                logger.warning("job %s 终态已用独立连接兜底写入", job_id)
            finally:
                conn.close()
        except Exception as exc2:  # noqa: BLE001
            logger.critical(
                "job %s 终态完全写不进去，任务可能卡在 running 直到回收：%s", job_id, exc2
            )

    # -- 心跳保活 ---------------------------------------------------------
    def keepalive(self, item_id: int | None, label: str = "处理中", interval: float = 30.0) -> Any:
        """上下文管理器：期间每隔 `interval` 秒刷一次 `updated_at`。

        ## 为什么需要（这是 30 分钟阈值会误杀的真实原因）

        判"僵尸"靠的是 `updated_at` 30 分钟没动。但有些阶段**天然没有进度回调**：

        · `asr_service.download_audio` 走 yt-dlp 子进程，`timeout=900`，
          走代理回退时会跑两次（最坏 ~30 分钟），期间一次进度都不报；
        · `media_service.extract_audio` 用 PyAV 解码整段视频，没有帧级回调。

        于是"正常下载 200MB + 慢网"就会被判成僵尸 —— 判据看的不是
        "有没有进展"，而是"有没有人写库"，两者不是一回事。

        修法就一条：**在长阻塞外面套一层定时写库**。这样判据重新变成
        "只要进程还在动就一直有心跳"，与"单步可能耗时多久"彻底解耦 ——
        比把阈值调到"下载 timeout × 2"稳得多（那是拿一个魔法数字去追
        另一个魔法数字，任何新增的慢步骤都会把平衡打破）。

        ## 为什么用心跳线程而不是改 yt-dlp 读进度

        读 yt-dlp 的 `--newline` 进度要改 `app/core/ytdlp.run()` —— 那里面
        有代理回退、超时、错误翻译三层逻辑，为一个进度展示去动它不划算，
        而且只覆盖 yt-dlp，PyAV 解码仍然无解。心跳线程对所有长阻塞都适用。

        ## 用法

            with queue.keepalive(item_id, "下载中"):
                result = asr_svc.transcribe_media(...)
        """
        # v58：在**创建线程的主线程**里取 token 并传下去。
        # _KeepAlive 是独立 daemon 线程，threading.local 在它里面是空的 ——
        # 原来 touch_item 靠 _token_clause() 读 self._local.token，
        # 心跳线程读不到 → SQL 不带 AND worker_token=? →
        # 已被 reclaim_stale_running 判死的 job 会被心跳持续刷活，
        # token 机制（防迟到写回）被完全抵消。
        return _KeepAlive(self, item_id, label, interval, token=self._current_token())

    # -- 进度 -------------------------------------------------------------
    def touch_item(
        self, item_id: int | None, label: str = "处理中", token: str | None = None
    ) -> None:
        """只刷新 `updated_at`（心跳），不改进度、不改阶段文字。

        与 `set_item_stage` 的区别：那个是"handler 主动汇报进展"，
        这个是"我还活着" —— 长阻塞阶段（yt-dlp 下载、PyAV 整段解码）
        没有任何进度信息可报，但必须让人知道它没死。
        """
        if not item_id:
            return
        # v58：token 显式传入（心跳线程没有 threading.local）。
        # 显式传 None 表示"调用方没有 token"，保持旧行为。
        if token is not None:
            cond = " AND worker_token=?" if token else ""
            extra: tuple[Any, ...] = (token,) if token else ()
        else:
            cond, extra_pair = self._token_clause()
            extra = tuple(extra_pair)

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                f"UPDATE jobs SET updated_at=? "
                f"WHERE item_id=? AND state='running'{cond}",
                (now_iso(), item_id, *extra),
            )

        try:
            self.db.write(_run)
        except Exception as exc:  # noqa: BLE001
            logger.debug("心跳刷新 item %s 失败：%s", item_id, exc)

    def _current_token(self) -> str:
        """本线程正在跑的 job 的领取凭据（不在 job 线程里时返回空串）。"""
        return str(getattr(self._local, "token", "") or "")

    def _token_clause(self) -> tuple[str, tuple[Any, ...]]:
        """进度写回的凭据条件。

        ## 为什么进度写也要校验

        `reclaim_stale_running` 只改数据库状态，**杀不掉那个线程**。
        被回收的 job 会被重新领取，而原线程还活着并持续调用
        `set_item_stage` / `set_item_progress` —— 它每次都会把
        `updated_at` 刷新成"刚刚"，于是下一次回收判据认为"它还在干活"，
        **回收永不生效**（job 33 卡 3.5 小时、attempts=11 就是这么来的）。

        带上 `AND worker_token=?` 之后，旧线程的 token 已经过期，它的
        进度更新一行都写不进去 → updated_at 停在回收那一刻 → 判据可靠。

        空 token（没在 job 线程里调用，例如测试或外部脚本）不加条件，
        保持原来的行为 —— 否则所有既有调用点都要改。
        """
        token = self._current_token()
        if not token:
            return "", ()
        return " AND worker_token=?", (token,)

    def set_progress(self, job_id: int, value: float) -> None:
        self._progress[job_id] = max(0.0, min(1.0, value))
        cond, extra = self._token_clause()

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                f"UPDATE jobs SET progress=?, updated_at=? WHERE id=?{cond}",
                (value, now_iso(), job_id, *extra),
            )

        try:
            self.db.write(_run)
        except Exception as exc:  # noqa: BLE001
            logger.debug("写 job %s 进度失败（不影响执行）：%s", job_id, exc)

    def set_item_stage(
        self, item_id: int | None, message: str, progress: float | None = None
    ) -> None:
        """更新条目当前在做什么（人话，不是百分比）。

        为什么需要：进度条只有百分比时，用户看到 45% 卡两分钟完全不知道
        在干什么。文字说的是「识别语音 3/13 段 · 预计还需 1m40s」这种事。

        progress 传 None 表示只改文字不动进度条。
        """
        if not item_id:
            return
        text = (message or "").strip()[:200]
        if not text and progress is None:
            return
        cond, extra = self._token_clause()

        def _run(conn: sqlite3.Connection) -> None:
            if progress is None:
                conn.execute(
                    f"UPDATE jobs SET message=?, updated_at=? "
                    f"WHERE item_id=? AND state='running'{cond}",
                    (text, now_iso(), item_id, *extra),
                )
            else:
                conn.execute(
                    f"UPDATE jobs SET message=?, progress=?, updated_at=? "
                    f"WHERE item_id=? AND state='running'{cond}",
                    (text, max(0.0, min(1.0, float(progress))), now_iso(), item_id, *extra),
                )

        try:
            self.db.write(_run)
        except Exception as exc:  # noqa: BLE001
            logger.debug("写 item %s 阶段文字失败（不影响执行）：%s", item_id, exc)

    def set_item_progress(self, item_id: int | None, value: float) -> None:
        """按条目更新进度（worker 只知道 item_id，不知道 job_id）。

        工作区的实时进度条读的就是 jobs.progress。
        """
        if not item_id:
            return
        cond, extra = self._token_clause()

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                f"UPDATE jobs SET progress=?, updated_at=? "
                f"WHERE item_id=? AND state='running'{cond}",
                (float(value), now_iso(), item_id, *extra),
            )

        try:
            self.db.write(_run)
        except Exception as exc:  # noqa: BLE001
            logger.debug("写 item %s 进度失败（不影响执行）：%s", item_id, exc)

    # -- 查询 -------------------------------------------------------------
    def list_jobs(
        self, state: str | None = None, kind: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if state:
            where.append("state = ?")
            params.append(state)
        if kind:
            where.append("kind = ?")
            params.append(kind)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        params.append(limit)
        rows = self.db.query(
            f"SELECT j.*, i.title AS item_title, i.source_url AS item_url, "
            f"i.platform AS item_platform, i.status AS item_status "
            f"FROM jobs j LEFT JOIN items i ON i.id = j.item_id "
            f"{clause} ORDER BY j.id DESC LIMIT ?",
            params,
        )
        return [dict(r) for r in rows]

    def queue_stats(self) -> dict[str, Any]:
        rows = self.db.query("SELECT state, COUNT(*) c FROM jobs GROUP BY state")
        by_state = {r["state"]: r["c"] for r in rows}
        return {
            "by_state": by_state,
            "pending": by_state.get("pending", 0),
            "running": by_state.get("running", 0),
            "failed": by_state.get("failed", 0),
            "done": by_state.get("done", 0),
        }

    def pending_items(self) -> list[dict[str, Any]]:
        """按**调度顺序**返回还没跑完的素材（批次 4 的排队位置靠它）。

        为什么顺序必须写在这里：`_claim_next` 的口径是
        「按该素材首个未完成任务的 id 升序」，正在跑的那条素材一定排最前
        （它的 MIN(id) 最小）。界面另写一套排序就会自相矛盾 ——
        显示「你排第 2」而实际先跑第 3 个。

        返回里带 `audio_ms`，供上层按「音频时长 × 速度系数」估等待时间。
        """
        rows = self.db.query(
            "SELECT j.item_id AS item_id, MIN(j.id) AS first_id, "
            "       COUNT(*) AS jobs, "
            "       SUM(CASE WHEN j.state = 'running' THEN 1 ELSE 0 END) AS running_jobs, "
            "       i.audio_ms AS audio_ms, i.title AS title "
            "FROM jobs j LEFT JOIN items i ON i.id = j.item_id "
            "WHERE j.state IN ('pending','running') AND j.item_id IS NOT NULL "
            "GROUP BY j.item_id ORDER BY first_id ASC"
        )
        return [dict(r) for r in rows]

    def retry_failed(self) -> int:
        """用户点「重试失败任务」：把所有 failed 的 job 放回 pending。

        `attempts` 一并清零。为什么必须清：`_claim_next` 在 attempts 到顶
        （3）时直接判死。用户**主动**点了重试还带着旧计数，那条 job 会在
        下次被领取的瞬间又判死一次 —— 界面上表现为"点了重试什么也没发生"。
        自动重试要封顶，人工重试不该封顶：人已经看过错误、判断值得再试。
        """

        def _run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "UPDATE jobs SET state='pending', last_error=NULL, attempts=0, "
                "worker_token=NULL, attempt_started_at=NULL, updated_at=? "
                "WHERE state='failed'",
                (now_iso(),),
            )
            return cur.rowcount

        return self.db.write(_run)

    def cancel(self, job_id: int) -> bool:
        def _run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "UPDATE jobs SET state='cancelled', worker_token=NULL, attempt_started_at=NULL, updated_at=? "
                "WHERE id=? AND state='pending'",
                (now_iso(), job_id),
            )
            return cur.rowcount

        return bool(self.db.write(_run))


    def cancel_for_item(self, item_id: int) -> int:
        """取消某条素材的所有未完成 job（任务栏 ✕ 用）。

        与 `cancel(job_id)` 的区别：
          · `cancel` 按单个 job id 取消，且**只处理 pending**
          · 这里按 item 批量取消，pending 与 running 都标成 cancelled

        running 也标 cancelled 是必要的：用户点了终止就不该让 worker 跑完
        再把条目推回完成态。worker 的进度更新都带 `state='running'` 条件，
        取消后那些更新自然不再生效。

        返回被取消的 job 条数。
        """
        def _run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "UPDATE jobs SET state='cancelled', worker_token=NULL, attempt_started_at=NULL, updated_at=? "
                "WHERE item_id=? AND state IN ('pending', 'running')",
                (now_iso(), item_id),
            )
            return cur.rowcount

        return int(self.db.write(_run))


class _KeepAlive:
    """`JobQueue.keepalive()` 的实现：后台线程定时刷新 `updated_at`。

    线程是 daemon：主流程异常退出时不会拖住进程。停止用 Event，
    退出时 `join(timeout)` 保证不会留下野线程（`dispose` 必须到达静止）。
    """

    def __init__(
        self,
        queue: JobQueue,
        item_id: int | None,
        label: str,
        interval: float,
        *,
        token: str = "",
    ) -> None:
        self._queue = queue
        self._item_id = item_id
        self._label = label
        # v58：token 在创建线程（= worker 线程）里取好，心跳线程直接用。
        # 不在心跳线程里读 threading.local —— 那里永远是空的。
        self._token = token
        # 下限 5 秒：再短就是在拿写库换 CPU（单 writer 队列是全局串行的，
        # 心跳太频会把真正的业务写操作挤在后面）。
        self._interval = max(5.0, float(interval))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> _KeepAlive:
        if not self._item_id:
            return self
        self._thread = threading.Thread(
            target=self._loop, name="sb-keepalive", daemon=True
        )
        self._thread.start()
        return self

    def _loop(self) -> None:
        # 只刷 updated_at，不改进度百分比 —— 进度是 handler 的事，
        # 心跳伪装成"进度在涨"会让用户看到条子凭空前进。
        while not self._stop.wait(self._interval):
            try:
                self._queue.touch_item(self._item_id, self._label, token=self._token)
            except Exception:  # noqa: BLE001 - 心跳绝不能影响主流程
                pass

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


_queue: JobQueue | None = None


def get_queue() -> JobQueue:
    global _queue
    if _queue is None:
        _queue = JobQueue()
    return _queue
