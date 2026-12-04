"""工作区 API：解析模板 CRUD + 模板化解析 + 配图插入 + 实时状态。"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.config import APP_VERSION
from app.services.ingest_service import get_ingest_service
from app.services.template_service import get_template_service
from app.services.workbench_service import get_workbench_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workbench", tags=["workbench"])


class TemplateIn(BaseModel):
    name: str
    body: str = ""
    description: str = ""


class TemplatePatch(BaseModel):
    name: str | None = None
    body: str | None = None
    description: str | None = None


# 哪些状态跑完 AI 总结后可以进「待手核」。
# v58：加工区不再要求用户先把条目点进「待加工」，直接对 extracted 生成，
# 所以这些来源状态都必须能迁移到 pending_review（见 ingest_service.VALID_TRANSITIONS）。
# 哪些状态允许被 AI 总结推进到 pending_review。
#
# v68（用户要求）：「未经审阅通过的文件，加工区却已经可选择，逻辑要改为
# 经过审阅通过的文件才会出现在 AI 总结的选择区」。
#
# 所以 **`extracted` 被移出**：那是"采集完、等人在采集区审阅"的状态。
# 只有真正点过「审阅通过」的条目才会变成 raw_ready / ready_to_parse，
# 它们才该出现在 AI 总结的选择区。
#
# 保留 ai_failed：审阅通过过、AI 挂了，用户重试要能再推一次。
#
# v68：`ai_processing` 也必须在里面 —— 生成前我们主动把状态切到"加工中"
# （让任务栏能显示进度），生成成功后要能从"加工中"推进到"待手核"。
# 漏了它就会出现**条目永远卡在「加工中」**、任务栏数字不下来
# （v68 自检抓到：test_parse_batch_separate_writes_each_item 期望
#  pending_review 却拿到 ai_processing）。
_PARSED_FROM = {"ready_to_parse", "raw_ready", "ai_failed", "ai_processing"}


class ParseIn(BaseModel):
    item_id: int
    template_id: int | None = None
    min_chars: int = Field(default=800, ge=1, le=20000)
    # ai = 大模型按模板生成（默认，原行为）；local = 本地机械排版（不调模型，
    # CPU-only / 未配 AI 时用，产物不落 ai_summary、不算 AI 参与）
    mode: str = Field(default="ai", pattern="^(ai|local)$")


class ParseBatchIn(BaseModel):
    """批量总结：默认每篇各自生成一篇；merge=True 时合并成一篇。

    `item_ids` 上限 6 篇：本地模型单篇 1–3 分钟，串行 6 篇约 6–18 分钟，
    仍在 HTTP 超时（30 分钟）内；再多就会把请求拖死。
    """

    item_ids: list[int] = Field(min_length=1)
    template_id: int | None = None
    min_chars: int = Field(default=800, ge=1, le=20000)
    mode: str = Field(default="ai", pattern="^(ai|local)$")
    merge: bool = False


class ParseTextIn(BaseModel):
    """粘贴一段文字直接生成总结（不基于已有条目）。"""

    text: str
    template_id: int | None = None
    min_chars: int = Field(default=800, ge=1, le=20000)
    mode: str = Field(default="ai", pattern="^(ai|local)$")


class ScreenshotIn(BaseModel):
    position: int = 0
    image_ref: str
    caption: str = ""


class QueueRunRequest(BaseModel):
    # 一次最多跑几条（夹到 1–20：本地模型单条 1–3 分钟，跑太多会长时间占满 CPU）
    limit: int = Field(default=3, ge=1, le=20)


# ---------------------------------------------------------------- 实时状态
@router.get("/status")
async def status(limit: int = 50) -> dict[str, Any]:
    """工作区实时状态（阶段 / 进度 / 成败）。

    v58 / T2.2：snapshot() 对每条素材做查询 + 文件 stat，
    这个接口被前端 2 秒轮询 —— 直接在 async 路由里跑会阻塞事件循环。
    """
    return await asyncio.to_thread(get_workbench_service().snapshot, limit=limit)


@router.get("/progress")
async def progress() -> dict[str, Any]:
    """顶栏全局进度：不用跳到状态页也能看到「正在做什么」。
    """
    return get_workbench_service().progress()


@router.post("/refresh")
async def refresh() -> dict[str, Any]:
    """用户点「刷新」：**真的做事**，不只是重新拉数据（v71h）。

    ## 为什么需要这个端点（用户 2026-11-29 一针见血）

    原话：「为什么需要有重启才能解决的问题，那刷新岂不是很鸡肋」

    **他说得对。** 之前界面「刷新」只是 `pollAll()` —— 重新拉一次接口
    数据。而任务卡在 `jobs.state='running'` 时，数据库里没变，前端再怎么
    拉都还是"转写中 99%"。用户只能关程序重开。

    这个端点做两件事：
      1. 把**停滞超过 10 分钟**的任务退回队列（`requeue_stalled`）
      2. 返回回收了几条，前端可以据此提示"已重新排队 N 条"

    阈值 10 分钟与前端 `taskStall.js` 的 `STALL_MINUTES` 一致 ——
    用户在界面看到「⚠ 已 12 分钟没有进展」时点刷新，就能真的救回来。

    注意：**不能放在 `/progress` 里**。那个接口前端每 2 秒轮询一次，
    在里面收任务等于"每 2 秒自动杀一次卡住的任务"，会误杀正在慢速
    推进的长任务（转写大文件时进度回调本来就可能间隔几分钟）。
    """
    try:
        from app.workers.queue import get_queue

        n = get_queue().requeue_stalled(threshold_s=600)
    except Exception as exc:  # noqa: BLE001 - 回收失败不该让刷新整个失败
        logger.warning("刷新时回收停滞任务失败：%s", exc, exc_info=True)
        n = 0
    return {"ok": True, "requeued": int(n)}


# ---------------------------------------------------------------- 模板 CRUD
@router.post("/queue/{item_id}/toggle")
async def toggle_queue(item_id: int) -> dict[str, Any]:
    """未加工 ↔ 待加工：点一下进队列，再点一下退回。

    · raw_ready（未加工）→ ready_to_parse（待加工）
    · ready_to_parse（待加工）→ raw_ready（未加工）
    """
    svc = get_ingest_service()
    item = svc.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    st = str(item.get("status") or "")
    if st == "raw_ready":
        svc.transition(item_id, "ready_to_parse")
        target = "ready_to_parse"
    elif st == "ready_to_parse":
        svc.transition(item_id, "raw_ready")
        target = "raw_ready"
    else:
        raise HTTPException(
            status_code=409, detail=f"当前状态「{st}」不能切换加工队列"
        )
    return {"ok": True, "status": target, "item": svc.get_item(item_id)}


@router.post("/queue/run")
async def run_queue(req: QueueRunRequest) -> dict[str, Any]:
    """把「待加工」队列真正跑起来（v44）。

    背景：`ready_to_parse` 这个状态以前**没有任何消费者** —— 用户把素材加入
    「待加工」，除了状态变了之外什么都不发生，那个队列只是个标记。
    这里补上显式触发：按 id 顺序取最早的 `limit` 条，逐条入 `ai` 任务
    （队列里注册的 `handle_ai`：AI 提取 → pending_review）。

    为什么是手动触发而不是自动：采集链路的终点是「原文就绪」，批量导入后
    自动跑模型会让 CPU 瞬间打满（本地模型一次 1–3 分钟，队列并发 2）。
    所以由用户点一下「开始处理」，一次跑几条。
    """
    svc = get_ingest_service()
    limit = max(1, min(int(req.limit or 3), 20))
    ids = svc.ready_to_parse_ids(limit)
    from app.workers.queue import get_queue

    queue = get_queue()
    enqueued: list[int] = []
    for item_id in ids:
        try:
            queue.enqueue(item_id, "ai", priority=6)
            enqueued.append(item_id)
        except Exception:  # noqa: BLE001 - 单条入队失败不该让整批失败
            continue
    remaining = svc.count_by_status("ready_to_parse")
    return {
        "ok": True,
        "requested": limit,
        "enqueued": enqueued,
        "enqueued_count": len(enqueued),
        "remaining": remaining,
        "message": (
            f"已提交 {len(enqueued)} 条去跑 AI"
            if enqueued
            else "「待加工」里没有可处理的条目"
        ),
    }


@router.get("/templates")
async def list_templates() -> dict[str, Any]:
    svc = get_template_service()
    # 总是补齐缺失的内置模板（用户删过就不再补，但没删过就应该在）
    svc.seed_defaults()
    return {"templates": svc.list()}


# ---------------------------------------------------------------- 排版提示词（v48）
class LayoutPromptIn(BaseModel):
    name: str
    body: str = ""


class LayoutApplyIn(BaseModel):
    """对某条素材的原文应用排版。"""

    item_id: int | None = None
    prompt_id: int = 0
    text: str = ""


@router.get("/layout-prompts")
async def list_layout_prompts() -> dict[str, Any]:
    """排版提示词列表（内置的「基础排版」在第一位）。"""
    from app.services.layout_service import get_layout_prompt_service

    return {"ok": True, "prompts": get_layout_prompt_service().list()}


@router.post("/layout-prompts")
async def create_layout_prompt(req: LayoutPromptIn) -> dict[str, Any]:
    from app.services.layout_service import get_layout_prompt_service

    svc = get_layout_prompt_service()
    try:
        return {"ok": True, "prompt": svc.create(req.name, req.body)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/layout-prompts/{prompt_id}")
async def delete_layout_prompt(prompt_id: int) -> dict[str, Any]:
    from app.services.layout_service import get_layout_prompt_service

    svc = get_layout_prompt_service()
    if not svc.delete(prompt_id):
        raise HTTPException(status_code=400, detail="内置的「基础排版」不能删除")
    return {"ok": True, "prompts": svc.list()}


@router.post("/layout/apply")
async def apply_layout(req: LayoutApplyIn) -> dict[str, Any]:
    """对采集到的文字做排版（v56）。

    · prompt_id=0（内置「原始」）→ 保持原文，不调模型、不改一个字；
    · 自定义提示词 → 按提示词走**本地 ollama** 重排，失败明确报错、不回退 API。

    给了 item_id 时，结果同时写回该条目的 layout_text。
    """
    from app.services.layout_service import get_layout_prompt_service

    svc = get_layout_prompt_service()
    text = req.text
    if req.item_id is not None and not text:
        ingest = get_ingest_service()
        item = ingest.get_item(req.item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="条目不存在")
        text = str(item.get("raw_text") or "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="没有可排版的正文")

    result = svc.apply(text, prompt_id=req.prompt_id, item_id=req.item_id)
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=result.get("error") or "排版失败")
    return result


@router.post("/templates")
async def create_template(req: TemplateIn) -> dict[str, Any]:
    svc = get_template_service()
    try:
        return {"ok": True, "template": svc.create(req.name, req.body, req.description)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/templates/{template_id}")
async def update_template(template_id: int, req: TemplatePatch) -> dict[str, Any]:
    svc = get_template_service()
    try:
        return {
            "ok": True,
            "template": svc.update(
                template_id, name=req.name, body=req.body, description=req.description
            ),
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/templates/{template_id}")
async def delete_template(template_id: int) -> dict[str, Any]:
    svc = get_template_service()
    if not svc.delete(template_id):
        raise HTTPException(status_code=404, detail="模板不存在")
    return {"ok": True}


# ---------------------------------------------------------------- 模板化解析
@router.post("/parse")
async def parse_with_template(req: ParseIn) -> dict[str, Any]:
    """按模板生成解析结果（≥min_chars 字，不足则重新生成）。"""
    ingest = get_ingest_service()
    item = ingest.get_item(req.item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="条目不存在")

    text = str(item.get("raw_text") or "")
    if not text.strip():
        # 没有正文时回落到 A 层 md 全文
        from pathlib import Path

        from app.core import vault as vault_mod

        inbox_path = str(item.get("inbox_path") or "")
        if inbox_path:
            note = vault_mod.read_note(Path(inbox_path))
            if note is not None:
                text = note.body

    # ---- 本地排版路径（mode=local）：不调用大模型 ----
    if req.mode == "local":
        from app.providers.ai_service import local_template_layout

        tpl = (
            get_template_service().get(int(req.template_id))
            if req.template_id
            else None
        )
        result = local_template_layout(str(tpl["body"]) if tpl else "", text)
        if tpl and result.get("ok"):
            result["template"] = {
                "id": tpl.get("id"),
                "name": tpl.get("name"),
                "description": tpl.get("description"),
            }
        # 不落 ai_summary、不转状态：机械排版不等于"AI 加工完成"，
        # 也不该计入「AI 参与率」（metrics 的口径分母是 ai_summary 非空）。
        return result

    from app.core import ai_activity
    from app.providers.ai_service import get_ai_service

    # 必须丢进线程池：analyze_with_template 内部是**阻塞**的 HTTP 调用
    # （本地 14B 模型生成 800 字要 1-3 分钟）。直接在 async 路由里同步调用
    # 会把整个 uvicorn 事件循环冻住 —— 期间连 /api/health、顶栏进度轮询都
    # 收不到响应，前端 30 秒超时后报"后端在执行长任务"，用户只能看着卡死。
    ai_service = get_ai_service()
    # 预计耗时只用于顶栏进度条的进度/ETA，估不准不影响生成本身。
    # 用**实际生效**的字数（素材短时会被下调）来估，否则 ETA 差好几倍。
    from app.providers.ai_service import _effective_min_chars

    effective_min = _effective_min_chars(req.min_chars, len(text))
    # v73：单条 parse 与批量 _generate_for 口径一致 —— 生成前真正落到
    # ai_processing，否则任务栏「加工中」永远 0，用户以为按钮没生效。
    # 白名单与 _PARSED_FROM / VALID_TRANSITIONS 对齐；失败不影响生成本身。
    try:
        _st = str((item or {}).get("status") or "")
        if _st in _PARSED_FROM:
            ingest.transition(req.item_id, "ai_processing")
    except Exception:  # noqa: BLE001 - 状态迁移不该阻断生成
        pass
    ai_activity.start(
        "AI 总结",
        item_id=req.item_id,
        est_s=ai_service.estimate_create_seconds(effective_min),
    )
    try:
        result = await asyncio.to_thread(
            ai_service.analyze_with_template,
            text,
            template_id=req.template_id,
            min_chars=req.min_chars,
        )
    finally:
        ai_activity.finish()
    if result.get("template"):
        result["template"] = {
            "id": result["template"].get("id"),
            "name": result["template"].get("name"),
            "description": result["template"].get("description"),
        }
    # 生成成功就把 AI 稿落到 ai_summary：生成标签时优先用它（比原文更贴用户
    # 自己认可的表达），也方便用户离开加工区后再回来看到上次的产物。
    if result.get("ok") and str(result.get("content") or "").strip():
        try:
            ingest.update_item(
                req.item_id,
                ai_summary=str(result.get("content") or "").strip(),
                # 登记实际生效的创作 provider（此前漏写，摘要来源无从追溯）
                ai_model=ai_service.router.current_name or "",
                # 生成成功 → 清掉上一次的失败标记（界面上的红色 ✗ 要消失）
                error_reason="",
                error_detail="",
            )
            # 待加工 → 待入库（加工完成，等用户手核确认）
            item_now = ingest.get_item(req.item_id)
            # v58：AI 总结完成就算「加工完成」。以前只认 ready_to_parse，
            # 而加工区实际是直接在 extracted 上跑总结的 → 状态永远停在
            # 「待加工」，任务栏也不会把它算进「待手核」。
            if item_now and item_now.get("status") in _PARSED_FROM:
                ingest.transition(req.item_id, "pending_review")
        except Exception:  # noqa: BLE001 - 落库失败不影响本次返回
            pass
    elif not result.get("ok"):
        # 加工失败：状态不动（留着可重试），只给 A 层文件名加标识
        try:
            ingest.mark_parse_failed(req.item_id)
        except Exception:  # noqa: BLE001
            pass
    return result


# ---------------------------------------------------------------- 配图
@router.post("/parse/batch")
async def parse_batch(req: ParseBatchIn) -> dict[str, Any]:
    """批量总结：默认每篇各自生成一篇；`merge=True` 合并成一篇。

    为什么要这个端点：前端「选文件可多选」早就做好了（`useParsePanel`），
    但后端只有单条 `/parse` —— 一次选 3 篇会直接 404。
    `mode='separate'` 逐条调用同一套生成逻辑，各自落 `ai_summary`
    （于是每篇素材的核准卡都能看到自己的那篇）；`merge=True` 把多篇正文
    拼成一份再生成，结果落到**第一条**并回传 `merged_from`。

    上限 6 篇：本地模型单篇 1–3 分钟，串行 6 篇约 6–18 分钟，
    仍在 30 分钟 HTTP 超时内；再多会把请求拖死（前端也有同一处提示）。
    """
    ingest = get_ingest_service()
    ids = [int(i) for i in req.item_ids][:6]
    if not ids:
        raise HTTPException(status_code=400, detail="没有选择素材")

    results: list[dict[str, Any]] = []

    if req.merge:
        # ---- 合并成一篇：拼正文 → 生成一次 → 落第一条 ----
        parts: list[str] = []
        titles: list[str] = []
        for iid in ids:
            item = ingest.get_item(iid)
            if item is None:
                continue
            text = str(item.get("raw_text") or "")
            if not text.strip():
                text = _inbox_body(item)
            if text.strip():
                titles.append(str(item.get("title") or f"#{iid}"))
                parts.append(f"## {item.get('title') or f'#{iid}'}\n\n{text}")
        if not parts:
            raise HTTPException(status_code=400, detail="选中的素材都没有正文")
        merged_text = "\n\n---\n\n".join(parts)
        payload = ParseIn(
            item_id=ids[0],
            template_id=req.template_id,
            min_chars=req.min_chars,
            mode=req.mode,
        )
        # 复用单条路径的生成 + 落库 + 状态流转，只是正文来自合并稿：
        # 先把合并稿临时写进第一条的 raw_text 会污染原文，所以这里直接调服务。
        result = await _generate_for(
            item_id=payload.item_id,
            text=merged_text,
            template_id=payload.template_id,
            min_chars=payload.min_chars,
            mode=payload.mode,
        )
        # v60：合并成功后自动命名第一条，并把其余素材退出待加工队列
        # （用户要求「合并完的文件只有一个文件名」，不要多份残留）。
        merged_title = ""
        merged_others: list[dict[str, Any]] = []
        if result.get("ok"):
            merged_title = _summary_title(
                str(result.get("content") or ""),
                titles[0] if titles else "",
            )
            # 模板的第一行常常是通用小节名（「一句话结论」「核心要点」…），
            # 拿它当文件名会每篇都撞名 —— 这种情况改用时间戳式命名。
            if merged_title in _GENERIC_TITLES:
                merged_title = "合并总结 " + datetime.now().strftime("%Y-%m-%d %H:%M")
            if merged_title:
                ingest.update_item(ids[0], title=merged_title)
                ingest.rename_inbox(ids[0], merged_title)
            # v68：所有参与合并的素材都要退出待加工队列。
            #
            # 两个坑：
            #  · 以前只遍历 ids[1:] —— 第一条（**合并结果的落点**）自己仍是
            #    ready_to_parse，在待加工列表里挂着，用户以为合并没成功；
            #  · 但第一条不能退回 raw_ready —— 它刚被 _generate_for 推到
            #    pending_review（带着新生成的摘要），退回去等于把成果标记抹掉。
            #    所以第一条单独处理：只清标记，不动状态。
            for idx, other in enumerate(ids):
                it = ingest.get_item(other)
                if it is None:
                    continue
                st = str(it.get("status") or "")
                moved = False
                if idx > 0 and st in ("ready_to_parse", "extracted", "pending_review"):
                    # 其余素材 → raw_ready（未加工），离开待加工队列
                    moved = ingest.transition(other, "raw_ready")
                ingest.update_item(
                    other,
                    error_reason="",
                    error_detail=f"已合并进《{merged_title or titles[0]}》",
                )
                merged_others.append(
                    {"item_id": other, "title": str(it.get("title") or ""), "moved": moved}
                )
        return {
            "ok": bool(result.get("ok")),
            "mode": "merge",
            "merged_from": ids,
            "merged_titles": titles,
            "title": merged_title,
            "merged_others": merged_others,
            "content": str(result.get("content") or ""),
            "chars": int(result.get("chars") or 0),
            "error": str(result.get("error") or ""),
            "template": result.get("template"),
            "results": [
                {
                    "item_id": ids[0],
                    "title": titles[0] if titles else "",
                    "ok": bool(result.get("ok")),
                    "chars": int(result.get("chars") or 0),
                    "content": str(result.get("content") or ""),
                    "error": str(result.get("error") or ""),
                }
            ],
        }

    # ---- separate：逐条各自生成 ----
    for iid in ids:
        item = ingest.get_item(iid)
        title = str((item or {}).get("title") or f"#{iid}")
        if item is None:
            results.append(
                {"item_id": iid, "title": title, "ok": False, "chars": 0, "error": "条目不存在"}
            )
            continue
        text = str(item.get("raw_text") or "") or _inbox_body(item)
        if not text.strip():
            results.append(
                {"item_id": iid, "title": title, "ok": False, "chars": 0, "error": "没有正文"}
            )
            continue
        try:
            r = await _generate_for(
                item_id=iid,
                text=text,
                template_id=req.template_id,
                min_chars=req.min_chars,
                mode=req.mode,
            )
            results.append(
                {
                    "item_id": iid,
                    "title": title,
                    "ok": bool(r.get("ok")),
                    "chars": int(r.get("chars") or 0),
                    "content": str(r.get("content") or ""),
                    "error": str(r.get("error") or ""),
                    "template": r.get("template"),
                }
            )
        except Exception as exc:  # noqa: BLE001 - 单篇失败不该让整批失败
            results.append(
                {
                    "item_id": iid,
                    "title": title,
                    "ok": False,
                    "chars": 0,
                    "error": str(exc)[:200],
                }
            )
    return {
        "ok": any(x["ok"] for x in results),
        "mode": "separate",
        "count": len(results),
        "ok_count": sum(1 for x in results if x["ok"]),
        "results": results,
    }


@router.post("/parse/text")
async def parse_text(req: ParseTextIn) -> dict[str, Any]:
    """粘贴一段文字直接生成总结（不落库、不建条目）。

    前端「粘文字」模式只需要 `{ok, content, chars}`：生成后显示在
    「AI 总结详情」框里，用户确认入库时才写 B 层。所以这里不建临时
    素材条目 —— 建了反而会在采集队列里多出一条用户没采过的素材。
    """
    text = str(req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="粘贴内容为空")
    return await _generate_for(
        item_id=None,
        text=text,
        template_id=req.template_id,
        min_chars=req.min_chars,
        mode=req.mode,
    )


# 模板里常见的小节名：不能当文件名（否则每次合并都叫「一句话结论」）
_GENERIC_TITLES = {
    "一句话结论",
    "核心要点",
    "要点摘要",
    "一句话总结",
    "总结",
    "摘要",
    "概述",
    "主要内容",
    "要点",
    "结论",
}


def _summary_title(content: str, fallback: str = "") -> str:
    """v60：合并总结后自动命名。

    用户要求「合并完的文件只有一个文件名，文件名是总结时自动命名」——
    从生成的总结里取第一行有意义的内容做标题（去掉 markdown 标记、
    序号、书名号），截到 40 字；实在取不到再用第一条素材的旧标题。
    """
    import re

    for raw in str(content or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        # 跳过表格/分隔线/纯符号行
        if set(line) <= set("-|*_ ="):
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^(\d+[.、)]|[-*+]\s+)\s*", "", line)
        line = line.strip(" *_`「」【】[]()（）")
        if len(line) >= 4:
            return line[:40]
    return (fallback or "").strip()[:40]


def _inbox_body(item: dict[str, Any]) -> str:
    """条目没有 raw_text 时，回落到 A 层 md 正文。"""
    inbox_path = str(item.get("inbox_path") or "")
    if not inbox_path:
        return ""
    from pathlib import Path

    from app.core import vault as vault_mod

    note = vault_mod.read_note(Path(inbox_path))
    return note.body if note is not None else ""


async def _generate_for(
    *,
    item_id: int | None,
    text: str,
    template_id: int | None,
    min_chars: int,
    mode: str,
) -> dict[str, Any]:
    """生成一段总结（单条 / 合并 / 粘贴共用）。

    `item_id` 为空 = 不落库（粘贴模式）。有 item_id 时与 `/parse` 的行为
    完全一致：写 `ai_summary`、`ready_to_parse → pending_review`、
    失败时给 A 层文件名打标识。
    """
    # ---- 本地排版：不调用大模型 ----
    if mode == "local":
        from app.providers.ai_service import local_template_layout

        tpl = (
            get_template_service().get(int(template_id)) if template_id else None
        )
        result = local_template_layout(str(tpl["body"]) if tpl else "", text)
        if tpl and result.get("ok"):
            result["template"] = {
                "id": tpl.get("id"),
                "name": tpl.get("name"),
                "description": tpl.get("description"),
            }
        return result

    from app.core import ai_activity
    from app.providers.ai_service import _effective_min_chars, get_ai_service

    ai_service = get_ai_service()
    effective_min = _effective_min_chars(min_chars, len(text))
    # v68（用户要求）：「加工区 ai 总结时状态栏没同步更新到【加工中】」。
    #
    # 根因：生成过程**从来没把条目状态切到 `ai_processing`** —— 它直接
    # 从 raw_ready 跑到 pending_review，于是任务栏那 1 秒内的"加工中"计数
    # 永远是 0，用户只看到一个不动的前端进度条。
    #
    # 这里在调用模型前真正落库状态，结束后由下方逻辑推进到 pending_review /
    # ai_failed。前端任务栏读的是 items.status，所以才会跟着变。
    ingest_svc = get_ingest_service()
    if item_id is not None:
        try:
            _st = str((ingest_svc.get_item(item_id) or {}).get("status") or "")
            # v71g（用户 2026-11-28）：「状态栏加工中始终为零」。
            #
            # 原来只允许这四个状态切过去，漏了 **`pending_review`** ——
            # 而「重新分析」正是在 pending_review 的条目上点的
            # （核准区那一排待手核素材全是这个状态）。
            # 于是重跑 AI 时状态一直不切，任务栏「加工中」永远 0。
            #
            # 也补上 `ai_processing`（重复点不该报非法迁移，直接跳过）。
            if _st in (
                "raw_ready",
                "ready_to_parse",
                "ai_failed",
                "extracted",
                "pending_review",  # ← 新增：重新分析走这条
            ):
                try:
                    ingest_svc.transition(item_id, "ai_processing")
                except Exception:  # noqa: BLE001
                    # 该状态不在 VALID_TRANSITIONS 里就跳过，不阻断生成
                    pass
        except Exception:  # noqa: BLE001 - 状态切换失败不该拦住生成
            pass

    ai_activity.start(
        "AI 总结",
        item_id=item_id,
        est_s=ai_service.estimate_create_seconds(effective_min),
    )
    try:
        # 阻塞 HTTP 调用必须丢线程池：否则会冻住 uvicorn 事件循环，
        # 连 /api/health 与顶栏轮询都收不到响应。
        result = await asyncio.to_thread(
            ai_service.analyze_with_template,
            text,
            template_id=template_id,
            min_chars=min_chars,
        )
    finally:
        ai_activity.finish()

    if result.get("template"):
        result["template"] = {
            "id": result["template"].get("id"),
            "name": result["template"].get("name"),
            "description": result["template"].get("description"),
        }

    content = str(result.get("content") or "").strip()
    if item_id is None:
        return result

    ingest = get_ingest_service()
    if result.get("ok") and content:
        try:
            ingest.update_item(
                item_id,
                ai_summary=content,
                ai_model=ai_service.router.current_name or "",
                error_reason="",
                error_detail="",
            )
            item_now = ingest.get_item(item_id)
            if item_now and item_now.get("status") in _PARSED_FROM:
                ingest.transition(item_id, "pending_review")
        except Exception:  # noqa: BLE001 - 落库失败不影响本次返回
            pass
    elif not result.get("ok"):
        try:
            ingest.mark_parse_failed(item_id)
        except Exception:  # noqa: BLE001
            pass
    return result


# ---------------------------------------------------------------- 配图
@router.post("/items/{item_id}/screenshots")
async def insert_screenshot(item_id: int, req: ScreenshotIn) -> dict[str, Any]:
    """在正文指定位置插入配图。"""
    svc = get_ingest_service()
    try:
        return svc.insert_screenshot(item_id, req.position, req.image_ref, req.caption)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/items/{item_id}/screenshots/{index}")
async def remove_screenshot(item_id: int, index: int) -> dict[str, Any]:
    svc = get_ingest_service()
    try:
        return svc.remove_screenshot(item_id, index)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------- 图谱
@router.get("/graph")
async def graph(
    limit: int = 400, include_tags: bool = True, include_partitions: bool = True,
    level: str = "all",
) -> dict[str, Any]:
    """图谱数据（前端用自研 3D 力导向引擎渲染）。

    `level` 接受 `all` / `inbox`(A) / `processed`(B) / `note`(C)。
    v71w 起支持三层分别成图（用户：「a/b/c 层要分成三棵树状图」）。
    """
    from app.services.graph_service import get_graph_service

    # v58 / T2.2：build() 读最多 400 个 md 做图谱，必须在线程里跑
    return await asyncio.to_thread(
        get_graph_service().build,
        limit=limit,
        include_tags=include_tags,
        include_partitions=include_partitions,
        level=level,
    )


@router.get("/graph/three-trees")
async def graph_three_trees(limit: int = 400) -> dict[str, Any]:
    """一次返回 A / B / C 三棵树（v71w）。

    三层切换要瞬时响应，所以一次拿全、前端本地切换。
    详见 `GraphService.build_three_trees` 的取舍说明。
    """
    from app.services.graph_service import get_graph_service

    # v58 / T2.4：三棵树各读一遍全库 md
    return await asyncio.to_thread(get_graph_service().build_three_trees, limit=limit)


@router.post("/graph/rename")
async def graph_rename(payload: dict[str, Any]) -> dict[str, Any]:
    """节点改名（v71w）：改文件名 + title + 重建索引。"""
    from app.services.graph_service import get_graph_service

    path = str(payload.get("path") or "").strip()
    title = str(payload.get("title") or "").strip()
    if not path or not title:
        raise HTTPException(status_code=400, detail="path 与 title 都不能为空")
    try:
        return get_graph_service().rename_node(path, title)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/graph/move")
async def graph_move(payload: dict[str, Any]) -> dict[str, Any]:
    """节点移动到库内另一个目录（v71w）。"""
    from app.services.graph_service import get_graph_service

    path = str(payload.get("path") or "").strip()
    target_dir = str(payload.get("target_dir") or "").strip()
    if not path or not target_dir:
        raise HTTPException(status_code=400, detail="path 与 target_dir 都不能为空")
    try:
        return get_graph_service().move_node(path, target_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/graph/edge")
async def graph_add_edge(payload: dict[str, Any]) -> dict[str, Any]:
    """新增手动关系边（v71w）。"""
    from app.services.graph_service import get_graph_service

    try:
        return get_graph_service().add_edge(
            str(payload.get("source") or ""),
            str(payload.get("target") or ""),
            str(payload.get("label") or ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/graph/edge")
async def graph_remove_edge(source: str, target: str) -> dict[str, Any]:
    """删除手动关系边（v71w）。"""
    from app.services.graph_service import get_graph_service

    return get_graph_service().remove_edge(source, target)


@router.get("/review-queue")
async def review_queue(limit: int = 500) -> dict[str, Any]:
    """审阅区队列（v70s）。

    用户 2026-11-24：「旧病复发了，这一模块关乎后面的整个流程的进行，
    不要老是出问题。而且【ai总结】的文件好像就一直能正常进入【核准】，
    没出过错。这两个过程相似，怎么差别这么大。」

    差别就在取数方式：

      · 核准区 `review_service.list_pending()` → 后端
        `SELECT ... WHERE status = 'pending_review'`，一次查准。
      · 审阅区以前是前端 `status(500)` 拉全量再客户端 filter ——
        四个环节任一出错都会让它变空，而且全静默。

    这个接口把审阅区的取数**也变成后端查**，和核准区同一套路。
    前端拿到什么显示什么，不再自己筛。
    """
    from app.services.ingest_service import get_ingest_service

    items = get_ingest_service().list_review_queue(limit=limit)

    # 标题也要过一遍 title_hint（v70s）。
    #
    # 用户库里的 title 常是内容哈希（平台导出的文件名本身就是哈希），
    # 任务栏走 status() 会显示可读标题、审阅区却显示一串哈希 ——
    # 同一批数据两个样子，用户只会觉得"又坏了"。
    # 这里复用 title_hint，和 status() / 核准区保持同一口径。
    # **不改 DB 的 title**（那是溯源用的）。
    from app.core.md_check import md_exists
    from app.core.title_hint import title_hint

    for it in items:
        # v70u：**补 md_missing** —— v70s 把审阅区改走后端查询时漏了这个字段，
        # 而审阅区列表靠它显示「文件已删」标记。漏掉之后那个标记全部失效
        # （标记永远不出现，用户看不出哪些素材的源文件已经没了）。
        # 这是典型的"改了取数路径、忘了带字段"，所以在这里集中补齐。
        _p = str(it.get("inbox_path") or "").strip()
        it["md_missing"] = bool(_p) and not md_exists(_p)
        body = str(it.get("raw_text") or "")
        it["title"] = title_hint(
            str(it.get("title") or ""),
            body,
            str(it.get("source_name") or ""),
            str(it.get("status") or ""),
            # v70ax：转写中还没正文时，时长是唯一有意义的区分依据。
            # 这条链路的 item 来自 `_item_dict`，列名是 `audio_ms`。
            duration_ms=it.get("audio_ms"),
        )
    return {"items": items, "total": len(items)}


@router.get("/vault-tree")
async def vault_tree() -> dict[str, Any]:
    """vault 目录树（快速跳转）。"""
    from app.services.graph_service import get_graph_service

    return {"tree": get_graph_service().vault_tree()}


@router.get("/aggregate")
async def aggregate(limit: int = 50) -> dict[str, Any]:
    """整合区一次性数据：回顾卡片 + 周报 + 图谱统计。"""
    from app.services.graph_service import get_graph_service
    from app.services.recap_service import get_recap_service

    # v58 / T2.2：整块都是同步磁盘读（图谱 300 个 md + 周报写盘），
    # 全丢线程里，避免阻塞 2 秒轮询的 status 接口。
    def _load() -> dict[str, Any]:
        recap = get_recap_service()
        graph_data = get_graph_service().build(limit=300)
        try:
            card = recap.recap_card()
        except Exception as exc:  # noqa: BLE001
            card = {"error": str(exc)}
        try:
            weekly = recap.weekly_report(0)
        except Exception as exc:  # noqa: BLE001
            weekly = {"error": str(exc)}
        stats = {}
        if hasattr(recap, "stats"):
            try:
                stats = recap.stats()
            except Exception:  # noqa: BLE001
                stats = {}
        return {
            "card": card,
            "weekly": weekly,
            "graph_stats": graph_data.get("stats", {}),
            "stats": stats,
        }

    return await asyncio.to_thread(_load)


@router.get("/chars-presets")
async def chars_presets() -> dict[str, Any]:
    """解析结果的字数档位。"""
    from app.providers.ai_service import DEFAULT_MIN_CHARS, MIN_CHARS_PRESETS

    return {"presets": MIN_CHARS_PRESETS, "default": DEFAULT_MIN_CHARS}


# ---------------------------------------------------------------- 功能区
@router.get("/diagnose")
async def diagnose() -> dict[str, Any]:
    """自检诊断：配置 / 数据库 / 索引 / Provider / ASR / 磁盘。

    v39：实现搬到 `app/services/diagnostics.py` —— 诊断是领域逻辑，
    不该住在路由里。`/api/health` 现在复用同一份检查，
    不会再出现"health 说好、diagnose 说坏"的两套结论。
    """
    from app.services.diagnostics import collect_checks, summarize

    checks = collect_checks()
    state = summarize(checks)
    return {
        "ok": state["ok"],
        "degraded": state["degraded"],
        "checks": checks,
        "version": APP_VERSION,
    }


@router.post("/cache/clean")
async def clean_cache(keep_audio: bool = False) -> dict[str, Any]:
    """清理缓存（音频缓存、临时目录），不动 md 与数据库。"""
    import shutil
    from pathlib import Path

    from app.core.config import get_config

    cfg = get_config()
    removed: dict[str, Any] = {}

    audio_dir = Path(cfg.data_dir) / "cache" / "audio"
    if audio_dir.exists() and not keep_audio:
        files = list(audio_dir.glob("*"))
        for f in files:
            f.unlink(missing_ok=True)
        removed["audio_files"] = len(files)

    cache_dir = Path(cfg.data_dir) / "cache"
    for sub in ("images", "tmp"):
        target = cache_dir / sub
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
            removed[sub] = True

    return {"ok": True, "removed": removed}


@router.post("/backup")
async def backup() -> dict[str, Any]:
    """导出备份：数据库副本（md 是真相源，留在 vault 里不动）。

    ## v70be：**绝不能用 shutil.copy2 复制正在运行的库**

    这个端点原来是 `shutil.copy2(db_file, target)` —— 而本项目的库是
    **WAL 模式**（`journal_mode=WAL`），最近的事务先写进 `-wal` 文件，
    主文件里还没有。直接 copy 主文件得到的是：能正常打开、最近的事务全丢。
    不知道的人拿去恢复 → 数据回退。

    这不是理论风险：2026-11-26 我用同样的写法覆盖回用户的库，
    WAL 未 checkpoint → `database disk image is malformed`，库直接写坏。

    ## 正确做法：`VACUUM INTO`

    它在**同一个读事务**里把整个库重写成一份自洽的新文件：不需要停服务、
    不需要 checkpoint、不依赖 -wal 是否已落盘。产出的副本立刻可用。

    为什么不先 `wal_checkpoint(TRUNCATE)` 再 copy：checkpoint 要拿排他锁，
    服务在跑时很可能拿不到（超时了也照样 copy，反而更糟）；
    而 VACUUM INTO 只要读锁，与在线服务天然兼容。

    退回 copy2 时在返回值里标 `"safe": false` —— 宁可给带警告的副本，
    也不要给用户一个"看起来成功"的假象。
    """
    # v58 / T1.8：备份实现抽到 backup_service，手动与自动共用一份。
    # 原来这里内联了一份 `_do_backup`，自动备份又要写一份 —— 两份实现
    # 迟早分叉（项目里 harness.py 漏改 model_dir 就是这么来的）。
    #
    # 必须丢线程池：`VACUUM INTO` 是同步 SQLite 调用，库越大越久，
    # 直接在 async 路由里跑会冻结事件循环（v71b 实测过的坑）。
    from app.services.backup_service import backup_db

    result = await asyncio.to_thread(backup_db, "secondbrain")

    # 保留原来的响应形状（前端/脚本已在用 ok/path/size/safe/note）
    return result.to_dict()
