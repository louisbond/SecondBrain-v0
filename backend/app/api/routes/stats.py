"""统计看板 API（只读）。

只有一条路由：`GET /api/stats/overview?days=7`。
参数不做 ge/le 约束 —— 越界由 service 夹住并回显实际窗口，
这样前端传 0 或 999 得到的是「被纠正后的结果」，而不是 422。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.services.stats_service import DEFAULT_WINDOW_DAYS, get_stats_service

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("/overview")
async def overview(days: int = DEFAULT_WINDOW_DAYS) -> dict[str, Any]:
    """看板一次性数据：卡片 + 状态分档 + 按天序列 + 图谱统计。"""
    return get_stats_service().overview(days)


@router.get("/charts")
async def charts(days: int = DEFAULT_WINDOW_DAYS) -> dict[str, Any]:
    """看板图表数据（v47）。

    用户要求「去掉没用的数据图，换成有用的，起码五个」。这里一次给齐，
    前端每个图一个字段，不用各打一个接口：

      · `funnel`    采集→审阅→加工→入库 的四段漏斗（真实卡在哪一步）
      · `platforms` 素材来源平台分布（抖音/小红书/网页…）
      · `partitions` 笔记的分区分布（哪个分区在长）
      · `levels`    A/B/C/D 四层的文件占比
      · `ai_ratio`  AI 参与率（有摘要的笔记 ÷ 全部）
      · `weekly`    最近 7 天的采集/入库双序列
    """
    from app.core.config import get_config
    from app.core.db import get_db

    db = get_db()
    cfg = get_config()

    def q(sql: str, args: tuple = ()) -> list[tuple]:
        try:
            # v58 / T2.1：SELECT 必须走读连接。
            # 原来用 db.execute() —— 那会把 SELECT 塞进**单 writer 队列**，
            # 排在所有写操作后面。采集/转写正忙时，统计接口要等好几秒。
            # db.query() 走 thread-local 读连接，完全不进队列。
            return db.query(sql, args)
        except Exception:  # noqa: BLE001
            return []

    # v68：漏斗图已按用户要求移除（「去掉采集漏斗」），对应的统计一并删除，
    # 免得留一段"算了没人看"的死代码。

    # ---- 平台分布 ----
    platforms = [
        {"label": str(r[0] or "未知"), "value": int(r[1])}
        for r in q(
            "SELECT platform, COUNT(*) AS n FROM items GROUP BY platform ORDER BY n DESC LIMIT 8"
        )
    ]

    # ---- 分区分布（按 notes 的分区路径）----
    partitions = [
        {"label": str(r[0] or "未分区"), "value": int(r[1])}
        for r in q(
            """SELECT COALESCE(p.path, '未分区') AS name, COUNT(*) AS n
               FROM notes nt
               LEFT JOIN note_partitions np ON np.note_id = nt.id
               LEFT JOIN partitions p ON p.id = np.partition_id
               WHERE COALESCE(nt.archived, 0) = 0
               GROUP BY name ORDER BY n DESC LIMIT 8"""
        )
    ]

    # ---- 四层文件占比 ----
    from pathlib import Path as _P

    levels = []
    for key, label, dir_key in (
        ("A", "A 采集原文", "inbox_dir"),
        ("B", "B 加工产物", "processed_dir"),
        ("C", "C 原创笔记", "notes_dir"),
    ):
        try:
            d = _P(cfg.vault.dir(dir_key))
            n = sum(1 for _ in d.rglob("*.md")) if d.exists() else 0
        except Exception:  # noqa: BLE001
            n = 0
        levels.append({"key": key, "label": label, "value": n})
    try:
        d_layer = int(q("SELECT COUNT(*) FROM jobs")[0][0]) if q("SELECT COUNT(*) FROM jobs") else 0
    except Exception:  # noqa: BLE001
        d_layer = 0
    levels.append({"key": "D", "label": "D 系统日志", "value": d_layer})

    # ---- AI 参与率 ----
    total_notes = int(q("SELECT COUNT(*) FROM notes WHERE COALESCE(archived,0)=0")[0][0]) if q(
        "SELECT COUNT(*) FROM notes WHERE COALESCE(archived,0)=0"
    ) else 0
    ai_notes = int(
        q(
            """SELECT COUNT(*) FROM notes
               WHERE COALESCE(archived,0)=0 AND COALESCE(digested,0)=1"""
        )[0][0]
    ) if q("SELECT COUNT(*) FROM notes WHERE COALESCE(archived,0)=0 AND COALESCE(digested,0)=1") else 0

    # ---- 周内双序列 ----
    weekly = []
    try:
        for r in q(
            """SELECT substr(COALESCE(created_at, ''), 1, 10) AS d, COUNT(*) AS n
               FROM items
               WHERE COALESCE(created_at, '') >= date('now', ?)
               GROUP BY d ORDER BY d""",
            (f"-{int(days)} day",),
        ):
            weekly.append({"date": str(r[0]), "value": int(r[1])})
    except Exception:  # noqa: BLE001
        weekly = []

    # ---- v68：AI 工作流（替换原来的「AI 参与率」单环）----
    #
    # 用户要求：「看板的 ai 参与率改为 ai 工作流，里面分别统计 api 大模型
    # 和本地大模型的工作详情」。
    #
    # `items.ai_model` 存的是 provider 名（openai_compat / ollama），
    # 据此把"做过 AI 总结的条目"分成两档。再补上"各自写了多少字"
    # 与"最近一次什么时候干的"，才叫"工作详情"而不是一个百分比。
    def _wf(provider_key: str, like: str) -> dict[str, Any]:
        row = db.query_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(ai_summary)), 0) AS chars, "
            "       MAX(COALESCE(processed_at, created_at)) AS last_at "
            "FROM items WHERE ai_summary != '' AND LOWER(ai_model) LIKE ?",
            (like,),
        )
        return {
            "key": provider_key,
            "count": int(row["n"]) if row else 0,
            "chars": int(row["chars"]) if row else 0,
            "last_at": str(row["last_at"] or "") if row else "",
        }

    api_wf = _wf("api", "%openai%")
    # 本地：ollama 是主要来源；另外把"没记 provider 但有摘要"的老数据也算进来
    local_row = db.query_one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(ai_summary)), 0) AS chars, "
        "       MAX(COALESCE(processed_at, created_at)) AS last_at "
        "FROM items WHERE ai_summary != '' AND (LOWER(ai_model) LIKE '%ollama%' "
        "     OR ai_model IS NULL OR ai_model = '')",
        (),
    )
    local_wf = {
        "key": "local",
        "count": int(local_row["n"]) if local_row else 0,
        "chars": int(local_row["chars"]) if local_row else 0,
        "last_at": str(local_row["last_at"] or "") if local_row else "",
    }

    # 按 kind 拆任务量：AI 总结 / 转写 / 抓取 / 向量，各自跑了多少次、失败几次
    job_stats: list[dict[str, Any]] = []
    for row in q(
        "SELECT kind, COUNT(*) AS total, "
        "       SUM(CASE WHEN state = 'failed' THEN 1 ELSE 0 END) AS failed "
        "FROM jobs GROUP BY kind ORDER BY total DESC"
    ):
        job_stats.append(
            {"kind": str(row[0]), "total": int(row[1] or 0), "failed": int(row[2] or 0)}
        )

    return {
        "ok": True,
        "platforms": platforms,
        "partitions": partitions,
        "levels": levels,
        # v68：保留 ai_ratio（兼容老前端/老测试），新界面用 ai_workflow
        "ai_ratio": {
            "covered": ai_notes,
            "total": total_notes,
            "ratio": round(ai_notes / total_notes, 4) if total_notes else 0.0,
        },
        "ai_workflow": {
            "api": api_wf,
            "local": local_wf,
            "jobs": job_stats,
        },
        "weekly": weekly,
    }


@router.get("/layers")
async def layers() -> dict[str, Any]:
    """A/B/C/D 四层的入库 MD 内容情况 + 四个模块的当前状态（v45）。

    A/B/C 是 MD 层（01_Inbox / 02_Processed / 03_Notes）；
    D 是系统日志层（`_reports`）：运行日志在 `_reports/logs/`，报表在 `_reports/*.md`。
    """
    return get_stats_service().layers()


@router.post("/layers/d/export")
async def export_d_layer() -> dict[str, Any]:
    """把 D 层（系统日志）导出成一份 MD 报表，落在 vault 的 `_reports/`。

    用户要求：「D 不以 MD 存储，但可选择导出 MD」。所以这是**按需**动作，
    不是每次看板都写盘；导出的文件名带日期，重复导出会追加序号而不是覆盖。
    """
    from pathlib import Path

    from app.core import vault as vault_mod
    from app.core.config import get_config

    cfg = get_config()
    svc = get_stats_service()
    data = svc.layers()
    d_layer: dict[str, Any] = next((x for x in data["layers"] if x["key"] == "D"), {})

    # 最近失败任务：给运维一个可直接看的清单
    rows = svc.db.query(
        "SELECT id, item_id, kind, state, COALESCE(last_error, '') AS last_error, updated_at "
        "FROM jobs WHERE state = 'failed' ORDER BY id DESC LIMIT 50",
        (),
    )
    lines = [
        "# 系统日志导出",
        "",
        f"- 导出时间：{vault_mod.now_iso()}",
        f"- 任务记录：{d_layer.get('files', 0)} 条",
        f"- 失败任务：{d_layer.get('failed', 0)} 条",
        "",
        "## 最近失败任务（最多 50 条）",
        "",
    ]
    if not rows:
        lines.append("（没有失败任务）")
    else:
        lines.append("| 任务 | 条目 | 类型 | 时间 | 错误 |")
        lines.append("|---|---|---|---|---|")
        for r in rows:
            err = str(r["last_error"] or "").replace("|", "\\|")[:120]
            lines.append(
                f"| {r['id']} | {r['item_id']} | {r['kind']} | {r['updated_at']} | {err} |"
            )

    reports_dir = Path(cfg.vault.dir("reports"))
    reports_dir.mkdir(parents=True, exist_ok=True)
    from datetime import date

    path = vault_mod.unique_path(reports_dir, f"系统日志-{date.today().isoformat()}")
    vault_mod.write_note(path, {"type": "report", "kind": "system_log"}, "\n".join(lines))
    return {"ok": True, "path": path.as_posix(), "jobs": d_layer.get("files", 0)}
