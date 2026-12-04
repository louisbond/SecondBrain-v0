"""任务投递与状态落定（批次 6 第 4 步）。

## 这一层管什么

`queue.py` 是**机制**：持久化、线程池、并发闸门、抢任务。
本模块是**语义**：什么情况下该排什么任务、排之前状态要不要先落定。

在这之前，这件事散在 13 个 `enqueue` 调用点和 30 个 `transition` 调用点里，
每个调用点自己决定「先改状态还是先入队」「失败了怎么办」。
三个真实的坑都出在这里：

| 现象 | 根因 |
|---|---|
| 队列满时条目卡在 `queued` 永远不动 | 先 `transition("queued")` 再 `enqueue`，后者抛 `QueueFull` |
| 采集完成后任务栏一直显示「进行中」 | 先 `enqueue` 再改状态，中间失败 |
| 重试按钮点了没反应，状态却变了 | transition 静默返回 False，调用方全都忽略返回值 |

第一条最典型：改了状态说明"我要跑了"，但实际没排上队 ——
条目就永远停在排队中，用户点多少次重试都是同一个结果。

## 顺序规则（本模块的唯一职责）

```
① 先问容量（ensure_capacity）—— 满了就在**什么都没改**的状态下抛 QueueFull
② 再改状态（transition）
③ 最后入队（enqueue）
```

第 ②③ 步之间仍可能失败（数据库锁、外键竞态），所以 `dispatch()` 在
`enqueue` 抛异常时**回滚状态**到调用方给的原值。不回滚的话就是开头那个
"卡在排队中"的现象。

## 为什么 `dispatch` 需要 `rollback_to`

调用方知道"这条本来是什么状态"，本模块不知道 —— 它只看到一个 item_id。
所以由调用方传入，失败时用它兜回去。传 `None` 表示"不改状态"，此时
不会尝试回滚（状态本来就没动）。

## 与 `queue.cancel_for_item` 的关系

那个方法是"用户点 ✕"，会连 `running` 一起标 cancelled。本模块不管取消，
只管投递 —— 混在一起会让"重试"和"终止"的语义纠缠不清。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "JOB_KINDS",
    "QUOTA_KINDS",
    "DispatchResult",
    "dispatch",
    "kinds_by_item",
]

#: 全部任务类型 —— **必须和 `pipeline.register_jobs()` 里注册的一一对应**。
#:
#: 这个常量原来写在 `queue.py` 里、只有 5 个值（extract / asr / ai / embed /
#: reindex），但实际注册并投递的有 8 种 —— `ocr` / `layout` / `suggest`
#: 全都不在里面，而且这个常量**从来没被任何代码读过**。
#:
#: 一个"只定义、不使用、且内容是错的"常量比没有常量更糟：它会让人
#: 以为"没在列表里的类型不存在"。现在它有了真实用途（`test_v70at`
#: 用它和 `register_jobs()` 做交叉校验），内容也补全了。
JOB_KINDS = (
    "extract",   # 抓取正文（链接）/ 转写（本地媒体）
    "asr",       # 单独的语音转写任务
    "audio",     # 只下载归档 MP3，不转写（v71m，配合「保留音频」）
    "ocr",       # 画面文字
    "ai",        # AI 摘要/标签/分区
    "layout",    # 按排版模板重排正文
    "suggest",   # 归档建议
    "embed",     # 生成向量
    "reindex",   # 重建索引（item_id 为 NULL）
    # v58 / T2.3：分钟级全库维护改后台 job（item_id 为 NULL，不占素材配额）
    "scan",              # 扫描存量 vault
    "rebuild_embeddings",  # 全库向量重建
)

#: 受队列配额约束的类型 —— 只有"用户新提交一个素材"会用到。
#:
#: 其余类型都是采集收尾时由 pipeline **自动补排**的后处理：素材已经在库里、
#: 正文已经写好，这时候因为"队列里还有 50 条别的素材"而拒绝入队，等于把
#: 已经采完的东西丢在半路，而且异常会被 worker 吞掉 —— 完全静默。
QUOTA_KINDS = frozenset({"extract", "asr"})


@dataclass
class DispatchResult:
    """一次投递的结果。"""

    #: 入队成功（或复用了已存在的同类型任务）
    ok: bool
    #: 复用的已有 job id（dedupe 命中时）
    job_id: int | None = None
    #: 失败原因，人话
    message: str = ""
    #: 是否因为队列满而失败（调用方据此回 429 而不是 500）
    queue_full: bool = False
    #: 队列满时的深度与上限（用来构造一个带真实数字的 `QueueFull`）
    depth: int = 0
    limit: int = 0


def dispatch(
    *,
    item_id: int,
    kind: str,
    priority: int = 5,
    dedupe: bool = True,
    set_status: str | None = None,
    rollback_to: str | None = None,
    svc: Any = None,
    queue: Any = None,
) -> DispatchResult:
    """排一个任务，并把条目状态落定到与它匹配的位置。

    顺序是**容量 → 状态 → 入队**，失败时回滚状态。三步的顺序由这个函数
    独占，调用方不需要（也不应该）自己排列。

    :param set_status: 入队前把条目改到这个状态；`None` 表示不动状态。
    :param rollback_to: 入队失败时把状态兜回这里；`None` 表示不兜。
        **只在 `set_status` 非 None 时有意义** —— 状态没动过就没什么可回滚。
    :param svc: `IngestService`（便于测试注入）；默认取全局单例。
    :param queue: `JobQueue`（同上）。
    """
    from app.services.ingest_service import get_ingest_service
    from app.workers.queue import QueueFull, get_queue

    svc = svc or get_ingest_service()
    queue = queue or get_queue()

    # ① 先问容量：满了就在**什么都没改**的状态下退出，
    #    这样调用方拿到 QueueFull 时库里干干净净。
    #
    # `getattr` 兜底：测试里注进来的假 queue 只实现了 `enqueue`。
    # 缺 `ensure_capacity` 时跳过预检 —— 真实的 `JobQueue` 一定有，
    # 而"测试替身不完整"不该让生产逻辑走另一条路（那才是最危险的分叉）。
    if kind in QUOTA_KINDS and hasattr(queue, "ensure_capacity"):
        try:
            queue.ensure_capacity(item_id)
        except QueueFull as exc:
            return DispatchResult(
                ok=False,
                message=str(exc),
                queue_full=True,
                depth=exc.depth,
                limit=exc.limit,
            )

    # ② 改状态。transition 会做合法性检查，非法就返回 False。
    #    **这里不能因为 False 就中止**：有些调用方的状态本来就已经是
    #    目标态（transition 对 `current == to_status` 返回 True），
    #    而另一些场景（如 pipeline 内部）状态由另一处代码管理。
    #    真正要紧的是"入队失败后能兜回"，那在下面处理。
    prev_status: str | None = None
    if set_status is not None:
        row = svc.db.query_one("SELECT status FROM items WHERE id = ?", (item_id,))
        prev_status = str(row["status"]) if row else None
        if not svc.transition(item_id, set_status):
            logger.warning(
                "任务投递：状态迁移被拒绝 item=%s %s → %s（仍继续入队）",
                item_id,
                prev_status,
                set_status,
            )

    # ③ 入队
    try:
        job_id = queue.enqueue(item_id, kind, priority=priority, dedupe=dedupe)
    except QueueFull as exc:
        _rollback(svc, item_id, prev_status, rollback_to)
        return DispatchResult(
            ok=False,
            message=str(exc),
            queue_full=True,
            depth=exc.depth,
            limit=exc.limit,
        )
    except Exception as exc:  # noqa: BLE001
        _rollback(svc, item_id, prev_status, rollback_to)
        logger.warning("任务投递失败 item=%s kind=%s：%s", item_id, kind, exc)
        return DispatchResult(ok=False, message=f"入队失败：{exc}")

    return DispatchResult(ok=True, job_id=job_id)


def _rollback(
    svc: Any, item_id: int, prev_status: str | None, rollback_to: str | None
) -> None:
    """入队失败后把状态兜回去。

    优先用 `rollback_to`（调用方指定），没给就用**实际读到的前一个状态**。
    后者更准 —— 调用方可能不知道条目此刻在哪。
    """
    target = rollback_to or prev_status
    if not target:
        return
    try:
        # 直接写状态，不走 transition：状态机只允许合法迁移，
        # 而"兜回原值"不一定是合法迁移（比如 queued → queued 之外的路径）。
        # 这里是在修正一个我们自己造成的中间态，属于内部操作。
        svc.db.write(
            lambda conn: conn.execute(
                "UPDATE items SET status = ? WHERE id = ?", (target, item_id)
            )
        )
    except Exception:  # noqa: BLE001 - 回滚失败不该盖住原始错误
        logger.warning("回滚条目状态失败 item=%s → %s", item_id, target)


def kinds_by_item(item_ids: list[int] | None = None) -> dict[int, list[str]]:
    """某个素材当前排了哪些任务（排查用）。

    `item_ids=None` 表示全部。返回 `{item_id: [kind, ...]}`，只含未完成的。
    """
    from app.workers.queue import get_queue

    q = get_queue()
    params: list[Any] = []
    clause = "WHERE j.item_id IS NOT NULL AND j.state IN ('pending','running')"
    if item_ids:
        placeholders = ",".join("?" * len(item_ids))
        clause += f" AND j.item_id IN ({placeholders})"
        params.extend(item_ids)
    rows = q.db.query(
        f"SELECT j.item_id AS item_id, j.kind AS kind FROM jobs j {clause} "
        "ORDER BY j.id ASC",
        params,
    )
    out: dict[int, list[str]] = {}
    for r in rows:
        out.setdefault(int(r["item_id"]), []).append(str(r["kind"]))
    return out
