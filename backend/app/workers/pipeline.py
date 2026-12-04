"""Worker 流水线：把 jobs 队列的 kind 映射到具体业务动作。

kind → handler：
- extract：平台适配器抓取 → 落 A 层 md → 落 extracted → 排 ai job
- asr：yt-dlp 抽音频 → faster-whisper 转写 → 文本写回 A 层 md（asr=true）→ 排 ai job
- ai：AI 契约调用 → 写 ai_suggestions → 状态 pending_review
- embed：bge-m3 编码 → 写 embeddings
- reindex：全库 md 重建索引
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from app.core import vault as vault_mod
from app.core.config import get_config
from app.core.db import get_db
from app.core.recognition import should_transcribe
from app.core.transcript import drop_section, render_timeline
from app.services.ingest import inbox_doc
from app.services.ingest_service import get_ingest_service
from app.workers.queue import JobQueue

logger = logging.getLogger(__name__)


def _subtitle_source_hint(item: dict[str, Any]) -> str:
    """这条素材是"转写来的"时，说明**为什么没走字幕**（v70az）。

    ## 为什么需要它

    用户 2026-11-27：「检查 B 站读字幕的模块到底实现了吗，怎么都是显示的
    转写视频」。字幕模块是完整的，但没配 Cookie 时 B 站对匿名请求返回
    空字幕列表 —— 5 条视频全部退到 ASR，而界面上只写「转写完成」，
    看不出"字幕没取到"。

    适配器本来在 `result.text` 里写过提示句，但走 ASR 时会被覆盖掉
    （A 层正文先写空 → 转写完成后 raw_text 换成纯转写文本）。

    所以在这里重新生成一句说明，追加到正文顶部。

    ## 只对 B 站说

    其它平台本来就只走转写（抖音/快手/小红书没有字幕接口可用），
    给它们加这句是噪声。只有"**本该有字幕却没拿到**"才值得解释。

    ## 不写 error

    这不是失败 —— 转写成功了，素材可用。写 `error_reason` 会让界面上
    出现红色失败态，反而误导用户去"重试"。
    """
    platform = str(item.get("platform") or "").lower()
    if platform != "bilibili":
        return ""

    # **必须走 `_read_cookie`，不能读 `config.collect.bilibili_cookie`**。
    #
    # 我第一版就是这么写错的：B 站 Cookie 实际存在 `secrets.json` 里
    # （加密，key 叫 `bilibili_cookie`），config.toml 里那行
    # `bilibili_cookie = ""` 根本不存在 —— 读它永远是空字符串，
    # 于是**明明配了 Cookie 也会被告知"未配置"**，提示完全反了。
    #
    # `_read_cookie` 已经处理了"secrets 优先 + cookie_file 回退"两条路，
    # 复用它才不会两边判断不一致。
    has_cookie = bool((_read_cookie("bilibili") or "").strip())
    if has_cookie:
        # 配了 Cookie 还是走到 ASR，说明这个视频**真的没有字幕**
        # （UP 主没传、也没开 AI 字幕）。这时不用提示 —— 正常情况。
        return ""
    return (
        "> 本条正文来自**语音转写**（未使用 B 站字幕）。\n"
        "> 原因：未配置 B 站登录态，匿名请求拿不到字幕列表"
        "（B 站对未登录用户恒定返回空字幕）。\n"
        "> 若想优先用字幕（更快、更准），可在「设置 → 采集 → B 站登录态」里配置 Cookie。"
    )


def _replace_transcript(body: str, text: str) -> str:
    """只替换主正文段，其余段落原样保留（批次 6 第 3 步）。

    旧实现在这里用 `splice_section` + `drop_section("ASR 转写全文")` 两步，
    目的是"老标题归一化成新标题"。结构层解析时已经把
    `## ASR 转写全文` 当主正文读进来，渲染统一写 `## 字幕/正文全文`，
    所以一步就够，也不会出现"两个正文段同时留着"。

    保留这个薄封装（而不是直接写 `AInboxDoc.parse(body)...`）是因为
    调用点要读起来像"换正文"这件事，而不是一串结构操作。
    """
    doc = inbox_doc.AInboxDoc.parse(body)
    doc.with_transcript(text)
    return doc.render()

# 短视频 CDN 常校验 Referer，按平台给下载请求带上（yt-dlp 走不到的直链场景）。
_MEDIA_REFERERS = {
    "douyin": "https://www.douyin.com/",
    "kuaishou": "https://www.kuaishou.com/",
    "xiaohongshu": "https://www.xiaohongshu.com/",
    "bilibili": "https://www.bilibili.com/",
}
_SHORT_VIDEO = frozenset(_MEDIA_REFERERS)
# 短于这个字数的「正文」基本只是标题/简介，真正有价值的是视频里的口播台词
_TRANSCRIPT_MIN_CHARS = 200


def _has_usable_text(item: dict[str, Any]) -> bool:
    """条目有没有"真实正文"（v58，用户截图里 77 字被误判为失败的 bug）。

    200 字阈值原本是为了区分「平台 SSR 给的完整文案」与「只有一句 desc」——
    按字数判断对**平台简介**是合理的。但 ASR 转写来的正文不一样：
    `asr=True` 明确标记了"这段是真正从音频转出来的"，短视频可能只有
    几十个字，那也是有效内容。

    原来 OCR 可选组件失败时，代码只看字数：77 字的 ASR 正文 < 200 →
    判成"两条路都没读出东西"→ 整条采集变成 red「采集失败」，
    错误展示成 ocr_failed。用户看到的是"没装 OCR 导致采集失败"，
    真相却是 ASR 明明成功了、只是没到人为的字数门槛。

    判据：asr=True 且有字 → 有效；否则才走 200 字门槛。
    """
    text = str(item.get("raw_text") or "").strip()
    if not text:
        return False
    if item.get("asr"):
        return True
    return len(text) >= _TRANSCRIPT_MIN_CHARS
# 抓取失败时统一告诉用户真正能走通的路，别再让人白填 Cookie / 反复重试链接。
_IMPORT_HINT = (
    "建议用采集区「导入视频/音频」上传本地文件，程序会转写口播并归档 MP3；"
    "也可以直接粘贴完整文案。"
)


def _progress(item_id: int, value: float) -> None:
    """上报任务进度（工作区实时进度条）。"""
    try:
        from app.workers.queue import get_queue

        get_queue().set_item_progress(item_id, value)
    except Exception:  # noqa: BLE001
        pass


def _stage(item_id: int, message: str, progress: float | None = None) -> None:
    """上报「当前在做什么」的人话文字（进度条旁边那行）。

    和 `_progress` 分开：进度是给条子看的，文字是给人看的。
    只有百分比时，用户看到 45% 卡两分钟完全不知道在干什么。
    """
    try:
        from app.workers.queue import get_queue

        get_queue().set_item_stage(item_id, message, progress)
    except Exception:  # noqa: BLE001
        pass


def _fmt_eta(seconds: float) -> str:
    """'1m40s' / '35s' —— 估算剩余时间。"""
    total = int(max(0.0, seconds))
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m{total % 60:02d}s"


def _safe_mb(path: str) -> float:
    """文件大小（MB）。取不到就返回 0 —— 日志辅助函数绝不许自己抛。"""
    try:
        return Path(path).stat().st_size / (1024 * 1024)
    except (OSError, ValueError):
        return 0.0


def _local_media_path(media_ref: str) -> str:
    """`file:<路径>` 或裸绝对路径 → 本地文件路径；不是本地文件就返回空串。

    上传接口在收文件时就抽好 MP3 并写进了 `items.audio_path`，于是 ASR 走
    「复用已归档音频」这条捷径——`ASRResult` 里没有 `video_path`，
    收尾的 `finalize()` 拿到空串什么也删不掉，`cache/incoming` 里就堆下
    一份原始文件（每传一次漏一份，5.8MB 起）。这里把路径补回去。
    """
    raw = (media_ref or "").strip()
    if raw.startswith("file:"):
        candidate = Path(raw[5:])
    elif raw and not raw.startswith("http"):
        candidate = Path(raw)
    else:
        return ""
    return str(candidate) if candidate.is_file() else ""


def _read_cookie(platform: str) -> str | None:
    """按平台读取登录态（从 secrets.json 读，界面上的配置项已移除）。

    设置页的「登录态 Cookie」模块已按用户要求删掉，但**读取能力保留** ——
    已存进 secrets.json 的登录态继续生效，否则抖音会彻底抓不到内容
    （实测：无 Cookie 时抖音 SSR 只返回空壳，连一句文案都拿不到；
    有 Cookie 才能拿到标题 + 文案 + 视频直链，进而转写口播台词）。

    B站沿用 Netscape 格式的 cookie_file；抖音/快手/小红书的 Cookie 是浏览器里
    复制出来的原始请求头字符串，存在 secrets.json，按平台分开。
    之前所有平台共用 B站那份 cookie_file —— 对抖音等于没有，
    但错误提示却一直写着「可填 Cookie 后重试」，属于开空头支票。
    """
    cfg = get_config()
    if platform == "bilibili":
        # 优先用已存的 Cookie（secrets.json 里的 bilibili_cookie），
        # 没存再回退到 Netscape 格式的 cookie_file（插件导出的 cookies.txt）。
        from app.core.config import read_secret

        sec = (read_secret("bilibili_cookie") or "").strip()
        if sec:
            return sec
        if not cfg.collect.cookie_file:
            return None
        from app.adapters.bilibili import parse_cookie_file

        return parse_cookie_file(str(cfg.collect.cookie_file))
    if platform in ("douyin", "kuaishou", "xiaohongshu"):
        from app.core.config import read_secret

        return read_secret(f"{platform}_cookie") or None
    return None


def _try_parser_api(url: str) -> Any:
    """第三方解析兜底。未启用时返回 None（调用方据此区分「没试」和「试了失败」）。"""
    try:
        from app.services import parser_api

        if not parser_api.available():
            return None
        return parser_api.parse(url)
    except Exception as exc:  # noqa: BLE001
        from app.adapters.base import ExtractResult

        return ExtractResult(
            ok=False, extractor="parser_api", error=f"第三方解析异常：{exc}"[:200]
        )


def handle_extract(item_id: int) -> None:
    """抓取任务。"""
    ingest = get_ingest_service()
    cfg = get_config()

    item = ingest.get_item(item_id)
    if item is None:
        return

    url = str(item.get("source_url") or "")
    platform = str(item.get("platform") or "web")
    title = str(item.get("title") or "")

    # 速记条目不走抓取
    if platform == "quick_note":
        return

    ingest.transition(item_id, "extracting")
    _progress(item_id, 0.2)

    from app.adapters import get_adapter

    adapter = get_adapter(
        platform, cookie=_read_cookie(platform), timeout=cfg.collect.web_timeout
    )
    if adapter is None:
        ingest.transition(
            item_id,
            "extract_failed",
            error_reason="no_adapter",
            error_detail=f"无 {platform} 适配器",
        )
        _notify_failed(item, f"无 {platform} 适配器")
        return

    try:
        result = adapter.extract(url)
    finally:
        # 适配器内部的 httpx.Client 带连接池 + TLS 上下文，
        # 用完必须 close，否则每次采集泄漏一个 client（长时间跑会耗尽句柄）。
        try:
            adapter.close()
        except Exception:  # noqa: BLE001
            pass
    _progress(item_id, 0.35)

    if not result.ok:
        primary_error = result.error or "抓取失败"
        # 平台不给匿名请求返回正文时，可选地交给第三方解析兜底。
        # 没开启就什么都不做 —— 不能悄悄把用户链接发给外部服务。
        fallback = _try_parser_api(url)
        if fallback is not None and fallback.ok:
            result = fallback
        else:
            detail = primary_error
            if fallback is not None and fallback.error:
                detail = f"{primary_error}；第三方解析：{fallback.error}"
            detail = f"{detail} {_IMPORT_HINT}"
            ingest.transition(
                item_id,
                "extract_failed",
                error_reason="extract_failed",
                error_detail=detail,
            )
            _notify_failed(item, detail)
            return

    # 抓到了「标题 + 一句 og 摘要」也返回 ok=True 的老路径到此为止。
    # 这类结果不是完整正文，入库只会多一条点开空空的素材 —— 直接退出，
    # 明确告诉用户去导入视频/音频。平台 SSR 给出的完整文案（哪怕只有一句
    # caption）标 complete=True，不受影响。
    if not result.complete:
        detail = (
            f"这个链接只抓到标题/简介，没有完整正文（{result.extractor}）。"
            f"{_IMPORT_HINT}"
        )
        ingest.transition(
            item_id,
            "extract_failed",
            error_reason="thin_content",
            error_detail=detail,
        )
        _notify_failed(item, detail)
        return

    # 解析结果常带着无水印视频直链（extra.media）。以前它只被记下来就丢了，
    # ASR 仍拿原始分享链接去跑 yt-dlp，而抖音要登录、快手短链常失效 →
    # 口播台词永远转不出来。现在：有直链 + 正文只是标题 → 直接转写这条直链。
    media = [str(m) for m in (result.extra or {}).get("media") or [] if m]
    media_url = next((m for m in media if m.startswith("http")), None)
    thin_text = len((result.text or "").strip()) < _TRANSCRIPT_MIN_CHARS
    # 勾了「采集音频」→ 强制转写（即使文本够长也下载音频，把口播和 MP3 一起归档）
    collect_audio = bool(item.get("collect_audio"))

    # v70bd（用户 2026-11-27）：「按理说链接和本地文件的各功能要差不多，
    # 怎么链接的【保留音频】不起作用」。
    #
    # ## 原来的 bug
    #
    # `media_available=bool(media_url)` —— 只看**适配器解析出的直链**。
    # 而适配器里只有抖音会返回 `extra["media"]`：
    #
    #     $ grep -rn '"media":' app/adapters/*.py
    #     app/adapters/douyin.py:209:  "media": media,
    #
    # B 站（以及快手/小红书的部分情况）**不返回直链**，于是：
    #   · `media_available` = False
    #   · `collect_audio and media_available` 永不成立
    #   · 用户勾了「保留音频」，却什么都不会发生 —— 无声无息
    #
    # 但 `asr_service.transcribe(url, ...)` **本来就支持直接吃原始链接**
    # （内部走 yt-dlp，第 3 条路径）。也就是说"没直链"不等于"转不了"。
    #
    # ## 修法
    #
    # 对**已知视频站**，原始链接本身就是可用媒体源（yt-dlp 认这些站）。
    # 只有纯文章链接（platform 不在视频站集合里）才算"没媒体"。
    #
    # 为什么安全：`transcribe()` 对 yt-dlp 失败有完整兜底（会返回
    # ok=False 并走"退回待采集"），不会因为这里放宽就卡死。
    url_playable = platform in _MEDIA_REFERERS and bool(url)
    media_available = bool(media_url) or url_playable

    # 识别策略（字幕优先 / 强制转写）在这里真正生效 ——
    # 以前这个配置只写不读，界面上是个假开关。现在由 recognition.should_transcribe
    # 统一判定：字幕优先时短视频+正文太薄才转写；强制转写时只要有可播源就转写。
    need_transcript = should_transcribe(
        policy=cfg.asr.recognition_policy,
        collect_audio=collect_audio,
        needs_asr=bool(result.needs_asr),
        media_available=media_available,
        thin_text=thin_text,
        short_video=platform in _SHORT_VIDEO,
    )

    # 需要 ASR：先落 A 层（**不写字幕正文**），把媒体地址存好，再排 asr job
    if need_transcript:
        # v64（用户反馈「强制转写时采集了两次，一次 B 站字幕、一次语音转写」）：
        # 以前这里把适配器抓到的字幕 `result.text` 先写进 A 层，转写完成后再覆盖，
        # 用户会看到正文先变一次、再变一次，像采了两遍。
        #
        # ## v70be（用户实测，2026-11-27）：正文留空是对的，但"空"本身要说话
        #
        # 真实产物 `2026-11-27-原来世间只有一门学科.md` 全文 358 字节，
        # `## 字幕/正文全文` 下面是空的，而 `items.raw_text` 有 63 字简介。
        # 因为一旦 asr job 永远不结束（见 queue 的 reclaim/attempts 修复），
        # md 就**永久**停在空正文 —— 用户打开只看到一个标题加一个空段落。
        #
        # 所以：正文写 `_pending_intro(result.text)`，而不是空串。
        #   · 有简介 → 简介 + 一句"未取到字幕，正在转写"；
        #   · 没简介 → 直接交给 `inbox_doc` 的占位说明（不留空标题）。
        # 转写成功后 `with_transcript` 会把整段换成真正文，所以这不会造成
        # "正文变两次"的观感 —— 第一次就是明确标注的临时内容。
        path = ingest.write_inbox(
            url=url,
            platform=platform,
            title=result.title or title,
            text=_pending_intro(result.text),
            extractor=result.extractor,
            asr=False,
            # v70：采集阶段只写缓存区，审阅通过才入 A 层
            staged=True,
        )
        ingest.update_item(
            item_id,
            title=result.title or title,
            raw_text=result.text or "",
            extractor=result.extractor,
            asr=False,
            inbox_path=path.as_posix(),
            media_url=media_url,
        )
        # **不能先标 extracted**：转写还没跑，标成「已采集」会让用户以为素材
        # 已经好了（点开只有一句简介），也会让「素材入库」抢在转写前把它推进
        # 加工队列。保持 extracting，等 handle_asr 结束再落 extracted /
        # extract_failed —— 采集区因此一直显示「采集中 · 语音转写」。
        _progress(item_id, 0.3)
        _enqueue(item_id, "asr")
        return

    # 有字幕/正文：直接落 A 层并排 ai job
    path = ingest.write_inbox(
        url=url,
        platform=platform,
        title=result.title or title,
        text=result.text,
        extractor=result.extractor,
        asr=result.asr,
        screenshots=result.screenshots,
        # v70：同上 —— 采集阶段写缓存区
        staged=True,
    )
    # 适配器可能已经拿到时长（B 站 `view` 接口的 duration，单位秒）。
    # 不写进库的话，字幕这条路**永远没有 audio_ms** —— 而
    # `_mark_content_warning` 靠它判断"正文相对时长是否太少"。
    # 实测（11-27 日志）：同一个视频字幕接口返回 0/377/2592/3813 字，
    # 377 字那次在 13 分钟视频里只有 29 字/分钟，界面却没有任何提示。
    # 有了这个字段，`incomplete_reason` 才能把这种残缺标出来。
    _extra = result.extra or {}
    _dur_ms = None
    try:
        _dur_s = int(_extra.get("duration") or 0)
        if _dur_s > 0:
            _dur_ms = _dur_s * 1000
    except (TypeError, ValueError):
        _dur_ms = None

    ingest.update_item(
        item_id,
        title=result.title or title,
        raw_text=result.text,
        extractor=result.extractor,
        asr=result.asr,
        inbox_path=path.as_posix(),
        # 只在这个分支写：ASR 分支的时长由 handle_asr 用真实音频写入，
        # 两边都写会互相覆盖。
        audio_ms=_dur_ms,
    )
    ingest.transition(item_id, "extracted")

    # v71m（2026-11-30）：勾了「保留音频」→ 排一条**只归档 MP3、不转写**的任务。
    #
    # 以前这个勾选会让 `should_transcribe` 返回 True，直接把已经拿到的字幕
    # 扔掉、跑本地 CPU 转写（日志实测：字幕 3813 字已到手，仍起 ASR）。
    # 现在正文照用字幕，mp3 在后台慢慢下 —— 两者彻底解耦。
    #
    # 为什么还要 `media_available`：纯文章链接（公众号/知乎）没有音频可归档，
    # 排了也是白跑一次注定失败的下载。
    if collect_audio and media_available:
        _enqueue_audio(item_id)

    # v31：不再自动排 ai job。
    # 采集区的定位是「经济工具拿原文」——抓取/转写完就交差。
    # AI 提取要点是**加工区**的活：要选模板、要指定字数档位（≥800 字）、
    # 要用户确认分区标签。放在采集阶段自动跑，会出现用户吐槽的
    # 「任务完成后突然开始 AI 提取要点，还没按 800 字要求」。
    #
    # v69h 修：向量生成统一放在 `_mark_raw_ready` 里（三条分支的汇聚点），
    # 这里不再单独排，避免同一条素材排两次 embed。
    _mark_raw_ready(item_id)


def _enqueue_embed(item_id: int) -> None:
    """给条目排一个 embed 任务（失败不影响采集主流程）。

    为什么用队列而不是同步调：采集是批量场景（用户可能一次贴 10 个链接），
    同步生成会把 worker 线程堵住；队列能让 UI 立刻显示"采完了"。

    v70g（用户 2026-11-23）：「删除任务也会弹出转写完成，逻辑不对」。
    日志里对应的就是这条：

        sqlite3.IntegrityError: FOREIGN KEY constraint failed
        at _enqueue_embed → queue.enqueue

    成因是**竞态**：采集末尾排 embed 的同时用户删掉了这条任务，
    jobs 的外键指向一个已经不存在的 item。这不是故障，是"人比机器快"。
    所以先确认条目还在；真撞上外键错误就**静默跳过**（别打 WARNING 吓人），
    其他异常照旧上报。
    """
    try:
        from app.core.db import get_db

        if get_db().query_one("SELECT id FROM items WHERE id = ?", (item_id,)) is None:
            return  # 条目已被删除，不必排 embed
        from app.workers.queue import get_queue

        get_queue().enqueue(item_id, "embed", priority=8)
    except Exception as exc:  # noqa: BLE001 - 索引类任务失败不该让采集回滚
        import logging

        if "FOREIGN KEY" in str(exc):
            logging.getLogger(__name__).debug("条目 %s 已删除，跳过排 embed", item_id)
            return
        logging.getLogger(__name__).warning(
            "采集完成但排 embed 任务失败：item=%s", item_id, exc_info=True
        )


def _auto_title_if_hash(item_id: int) -> None:
    """转写完成后，若标题还是哈希，用正文首句自动命名（v70z）。

    ## 为什么需要（用户 2026-11-24）

    原话：「除了我重命名的那个，文件名都没改过来」。

    实测用户的库：4 条里 3 条的 title 仍是 `9f662a26caad7ee84...` ——
    因为**本地导入时标题就取源文件名，而源文件名本身就是内容哈希**，
    转写完成后没人去改它。用户只能一条条手动「重命名」，
    否则知识库里全是哈希，根本没法认。

    ## 做法

    只在**标题看起来是哈希**时才动（用户自己起过名字的一律不碰，
    这是红线：不能覆盖用户的输入）。取正文首句 → `sanitize_filename`
    → 走 `rename_inbox` 把 md 文件一起改掉（否则 DB 改了、文件名没改，
    又变成"文件名和标题对不上"）。

    命名失败不影响主流程（改名是锦上添花，转写内容才是主体）。
    """
    import logging

    log = logging.getLogger(__name__)
    try:
        from app.core.title_hint import looks_like_hash

        ingest = get_ingest_service()
        item = ingest.get_item(item_id) or {}
        title = str(item.get("title") or "").strip()
        if not title or not looks_like_hash(title):
            return  # 用户自己命名的，绝不覆盖
        body = str(item.get("raw_text") or "")
        # 从正文里取一句像标题的话（复用 title_hint 的提取逻辑）
        from app.core.title_hint import title_hint

        readable = title_hint("", body, "", str(item.get("status") or ""))
        cand = str(readable or "").strip()
        # 太短/仍是哈希/括号占位（"（转写中 xxx）"）都不采用
        if len(cand) < 4 or looks_like_hash(cand) or cand.startswith("（"):
            return
        ingest.update_item(item_id, title=cand[:60])
        # 文件也一起改名（保留日期前缀）
        try:
            ingest.rename_inbox(item_id, cand[:60])
        except Exception as exc:  # noqa: BLE001 - 改名失败不影响采集结果
            log.warning("自动命名后改文件名失败 item=%s err=%s", item_id, exc)
        log.info("自动命名 item=%s → %s", item_id, cand[:40])
    except Exception as exc:  # noqa: BLE001 - 命名是锦上添花
        log.warning("自动命名失败 item=%s err=%s", item_id, exc)


def _drop_audio_if_not_requested(item_id: int) -> None:
    """转写完了，但用户没勾「保留音频」→ 把归档 MP3 删掉（v70q）。

    ## 为什么需要

    用户 2026-11-24：「我没选择【保留音频】，但还是有音频，改掉」。
    实测他的库：3 条全是 `collect_audio=0`，但 `audio_path` 都指向真实
    MP3 文件。

    根因：上传接口为了**转写**必须先把音频抽出来（ASR 直接读
    `items.audio_path` 那个 MP3，重试时也不用重新解码），而抽取用的是
    `media_service.archive()` —— 那是**内容寻址的永久归档**，
    写进去就一直在，压根没人看 `collect_audio` 这个开关。

    ## 做法

    保留抽取（不然转写没法跑），只在**采集收尾**时按开关决定去留：
      · collect_audio=1 → 留着（用户明确要）
      · collect_audio=0 → 删文件 + 清 audio_path/audio_hash/audio_ms

    audio_path 必须一起清空：只删文件会留下指向空路径的字段，
    前端「有音频」的判断和 `GET /api/items/{id}/audio` 都会出错。

    删不掉（被占用/只读）不算错误，只记日志 —— 采集主流程不能因为
    清理失败而失败。
    """
    ingest = get_ingest_service()
    item = ingest.get_item(item_id) or {}
    if not item:
        return
    if bool(item.get("collect_audio")):
        return  # 用户要保留

    audio_path = str(item.get("audio_path") or "").strip()
    if not audio_path:
        return  # 本来就没有

    import logging

    log = logging.getLogger(__name__)
    path = Path(audio_path)
    try:
        if path.is_file():
            path.unlink()
    except OSError as exc:
        # 删不掉就留着，但不能让条目继续声称"有音频"
        log.warning("清理音频失败 item=%s path=%s err=%s", item_id, audio_path, exc)
    try:
        ingest.update_item(item_id, audio_path="", audio_hash="", audio_ms=None)
    except Exception as exc:  # noqa: BLE001
        log.warning("清空音频字段失败 item=%s err=%s", item_id, exc)

    # v70ai：文件删了，md 里还挂着 `![[xxx.mp3]]` 和 frontmatter.audio_file ——
    # 打开 A 层原文就是一个"文件不存在"的坏块（Obsidian 里点不动、也播不了）。
    # 这里同步摘掉；用户之后勾「保留音频」重试时，ASR 收尾会把内嵌行加回去。
    try:
        _detach_audio_embed(item_id, path.name)
    except Exception as exc:  # noqa: BLE001 - 摘链接失败不该阻断采集收尾
        log.warning("从 md 摘除音频内嵌失败 item=%s err=%s", item_id, exc)


def _audio_file_relpath(audio_path: str) -> str:
    """把音频绝对路径换算成**便携**的相对路径（写进 md 的 frontmatter）。

    优先级：相对**笔记库**（`01_Inbox/assets/audio/x.mp3`）> 相对 data 目录
    > 原样绝对路径。

    为什么这么排（v60）：音频落在 A 层时，写笔记库相对路径最稳 ——
    换机器把整个库拷走仍然对得上；只拷 data 目录时次之；实在不行才存绝对
    路径，宁可不可移植也不能丢这条信息。
    """
    ap = Path(audio_path)
    cfg_now = get_config()
    for root in (cfg_now.vault.path, Path(cfg_now.data_dir)):
        try:
            rel = ap.resolve().relative_to(Path(root).resolve())
        except (ValueError, OSError):
            continue
        return rel.as_posix()
    return str(ap)


def _write_audio_meta_to_note(
    item_id: int,
    *,
    audio_path: str | None,
    audio_hash: str | None,
    duration_ms: int | None,
    extractor: str | None = None,
) -> bool:
    """把归档音频的信息写进 A 层 md：frontmatter 字段 + 正文内嵌播放器。

    ## 为什么抽成函数（v71m，2026-11-30）

    ASR 收尾里原来内联了这一段（约 25 行）。现在「只归档不转写」的
    `handle_audio` 也要做同样的事 —— 复制第二份意味着以后改一处漏一处，
    而这个项目已经因为"同一逻辑写两遍"栽过好几次。

    ## 写什么

    frontmatter：
      · `audio_file`      相对路径（见 `_audio_file_relpath` 的优先级）
      · `audio_hash`      内容哈希（去重锚点）
      · `audio_duration`  `m:ss`
    正文：
      · 顶部内嵌 `![[xxx.mp3]]`，Obsidian 打开 A 层原文即可播放

    返回是否真的改了文件（文件不存在 / 读不到 frontmatter 时为 False）。
    """
    item = get_ingest_service().get_item(item_id) or {}
    raw = str(item.get("inbox_path") or "").strip()
    if not raw:
        return False
    path = Path(raw)
    if not path.is_file():
        return False
    note = vault_mod.read_note(path)
    if note is None:
        return False

    fm = dict(note.frontmatter)
    body = note.body
    if extractor:
        fm["extractor"] = extractor
    if audio_hash:
        fm["audio_hash"] = audio_hash
    audio_name = ""
    if audio_path:
        fm["audio_file"] = _audio_file_relpath(audio_path)
        audio_name = Path(audio_path).name
    if duration_ms:
        fm["audio_duration"] = f"{duration_ms // 60000}:{duration_ms // 1000 % 60:02d}"

    # v62：音频"镶嵌"进正文，打开 A 层原文直接能播。
    # 文件名是内容 hash，Obsidian 能唯一解析；B 层按相对路径索引时音频跟着出现。
    if audio_name and f"![[{audio_name}]]" not in body:
        body = f"![[{audio_name}]]\n\n{body}"

    vault_mod.write_note_atomic(path, fm, body)
    return True


def _detach_audio_embed(item_id: int, audio_name: str) -> None:
    """把 md 里的音频内嵌行与 frontmatter 音频字段摘掉（对应文件已删）。"""
    ingest = get_ingest_service()
    item = ingest.get_item(item_id) or {}
    raw = str(item.get("inbox_path") or "").strip()
    if not raw or not audio_name:
        return
    path = Path(raw)
    if not path.is_file():
        return
    note = vault_mod.read_note(path)
    if note is None:
        return
    fm = dict(note.frontmatter)
    for key in ("audio_file", "audio_hash"):
        fm.pop(key, None)
    body = re.sub(rf"!\[\[{re.escape(audio_name)}\]\]\n*", "", note.body)
    vault_mod.write_note(path, fm, body)


def _mark_content_warning(item_id: int, audio_ms: int | None = None) -> None:
    """正文相对音频时长明显偏少时，把提示写进 `items.content_warning`.

    ## 判据在 `inbox_doc.incomplete_reason`（纯函数，可单测）

    这里只负责取数据 + 落库。**拿不到时长就不判** —— 编一个结论比
    不给结论更糟，用户会开始忽略这个标记（狼来了）。

    ## 为什么时长必须由调用方传进来（v71l，2026-11-30）

    原实现是「函数内重新 `get_item` 读 `audio_ms`」，注释却写着"用函数开头
    的快照、正好带着清理前的值"——**注释和代码是矛盾的**。真实执行顺序：

        _drop_audio_if_not_requested()   # audio_ms 在这里被清成 NULL
        _mark_content_warning()          # 再读一次 → 永远是 NULL
                                         # → incomplete_reason 直接返回空串

    也就是说这个提示**从未触发过**（`items.content_warning` 全库为 NULL）。
    现在改为由 `_mark_raw_ready` 在清理**之前**取快照、显式传进来。
    """
    try:
        from app.services.ingest import inbox_doc

        ingest = get_ingest_service()
        item = ingest.get_item(item_id) or {}
        # 优先用调用方给的（清理前的真实时长），没传才回退到库里现读
        dur = audio_ms if audio_ms is not None else item.get("audio_ms")
        reason = inbox_doc.incomplete_reason(
            str(item.get("raw_text") or ""),
            dur,
        )
        ingest.set_content_warning(item_id, reason)
        if reason:
            logger.warning("item=%s 内容可能不完整：%s", item_id, reason)
    except Exception:  # noqa: BLE001 - 标记失败不能阻断采集收尾
        logger.warning("标记内容完整性失败 item=%s", item_id, exc_info=True)


def _mark_raw_ready(item_id: int) -> None:
    """采集完成 → 停在「已采集」等用户核实（点「入库」才进「未加工」）。

    v0.10.1：以前采集完直接进 raw_ready（未加工），用户没有核实环节；
    现在按用户要求拆成两段：已采集（可删除/重新解析/入库）→ 点入库 → 未加工。

    **坑**：`ingest.transition()` 会把 error_reason 清成 None（默认值）。
    所以这里**必须把已有的错误原因带过去** —— 否则 ASR 失败的原因
    （"这段音频没有人声"之类）在转场时就被抹掉了。
    """
    ingest = get_ingest_service()
    item = ingest.get_item(item_id) or {}
    cur = str(item.get("status") or "")
    # 时长快照必须在清理**之前**取：`_drop_audio_if_not_requested()` 会把
    # audio_ms 清成 NULL（用户没勾"保留音频"时），之后再也读不到。
    # v71l（2026-11-30）：原实现让 _mark_content_warning 自己现读，
    # 于是永远读到 NULL → 内容完整性提示从未触发过。
    dur_snapshot = item.get("audio_ms")

    # v71ab（用户 2026-12-01）：「告警说 3504 字，原文框却空」。
    #
    # 告警读 `items.raw_text`，原文框读 md 的 body（见 items.py 的
    # get_item_content + 前端 bodyText.js 的 cleanBody）。采集走
    # `need_transcript` 分支时 md 故意只写占位等转写，正文暂存在 raw_text；
    # 若转写没真正落盘（有字幕但很短、OCR 补写失败、ASR 返回空但有简介），
    # 条目照样到这里标 extracted —— 于是两个字段分叉，用户看到的就是
    # 「黄条说取到 3504 字，下面却写还没有正文」。
    #
    # **必须放在汇聚点**，不能学 948 行只放失败路径：这个项目已经因为
    # 「加在一条分支上」栽过至少三次（v69h 的 embed、v71e 的告警、v70q 的音频）。
    # 也必须在 `ingest.transition()` 之前 —— `_flush` 会重写 frontmatter，
    # 晚于迁移会把刚改的 status 倒退回去。
    _flush_raw_text_to_inbox(item_id)

    # v70q：转写已完成，按「保留音频」开关决定音频去留。
    # 放在这里而不是各分支里 —— 采集收尾有三条分支（有字幕 / ASR 成功 /
    # 转写空但有正文），只加在一条上就会漏（这个项目已经栽过三次）。
    _drop_audio_if_not_requested(item_id)

    # v70z：标题还是哈希就用正文首句自动命名（用户重命名过的绝不覆盖）。
    _auto_title_if_hash(item_id)

    # v71e（用户 2026-11-28）：「内容提取不完整的要有记号作为提示」。
    #
    # 必须放在这里（三条分支的汇聚点），不能放各分支里 —— 只加一条就会漏，
    # 这个项目已经因为"加在分支上"栽过三次。
    # v71l：显式传清理前的时长，否则它拿不到时长、永远不判。
    _mark_content_warning(item_id, dur_snapshot)

    if cur == "extracted":
        # 已经在「已采集」，不重复 transition（同状态不是合法迁移）
        # v56：即便如此也补一次排版入队（dedupe 保证不重复跑）
        _enqueue_layout(item_id)
        # v69h：也要补 embed（dedupe 保证不重复）。这样"先 extracted 后
        # 走另一条收尾路径"的情况不会漏掉向量。
        _enqueue_embed(item_id)
        # 同理补一次索引：正文可能刚被重写过（转写/OCR 追加），
        # FTS 里还是旧内容。
        _reindex_inbox(item_id)
        # v62：归档建议不再在采集完成时自动跑 —— 改为打开核准页（入库前）按需触发
        _progress(item_id, 0.5)
        return
    try:
        ingest.transition(
            item_id,
            "extracted",
            error_reason=item.get("error_reason"),
            error_detail=item.get("error_detail"),
        )
    except Exception as exc:  # noqa: BLE001
        # v70u：**这里以前是 `pass`，是个真 bug。**
        #
        # 状态迁移失败的后果不是"少一次转场"那么简单：条目会**卡在原状态**
        # （通常是 extracting），而下面几行仍然照排 layout / embed job ——
        # 后台认为"采集完成"，界面上这条素材永远进不了审阅区。
        # 用户反复报"审阅区还是空"，这是一个可能的深层原因：
        # 任务栏按 status 统计（extracting → 算"采集中"），
        # 审阅队列按 status IN (...) 查（extracting 也在里面，所以能看到），
        # 但一旦迁移失败留下的是更早的状态或字段不一致，两边就会错位。
        #
        # 至少要留下痕迹：日志 + 把错误写给用户，而不是假装成功。
        import logging

        logging.getLogger(__name__).error(
            "采集收尾迁移失败 item=%s status=%s err=%s",
            item_id,
            cur,
            exc,
            exc_info=True,
        )
        try:
            ingest.update_item(
                item_id,
                error_reason="transition_failed",
                error_detail=f"状态迁移失败（当前 {cur}）：{exc}"[:500],
            )
        except Exception:  # noqa: BLE001 - 连留痕都失败，只能记日志
            pass
    # v56：正文就绪 → 自动排版（用 config 里持久化的排版提示词）
    _enqueue_layout(item_id)
    # v69h：正文就绪 → 生成向量。
    #
    # 为什么放在 _mark_raw_ready 而不是各个调用点：
    # 采集完成有三条分支（有字幕直接落 / ASR 转写成功 / 转写为空但有正文），
    # 全都会走到这里。只加在某一条上的结果就是"无字幕视频没有向量" ——
    # 实测用户给的 5 个 B 站视频**全部无字幕**，正好全落在漏掉的分支上。
    _enqueue_embed(item_id)
    # v69h：**重建这一篇的索引**。
    #
    # 这是个更隐蔽的 bug：A 层 md 一开始写的是**占位正文**
    # （"原始内容…/## 字幕正文全文/等待本地视频转写"），
    # FTS 索引的就是那段占位。转写完成后 `vault_mod.write_note` 把真实
    # 正文写进了 md，但**没有重新索引** —— 于是 md 里有内容、FTS 里没有。
    # 症状：用户拿转写里出现 5 次的词去搜，一条都搜不到。
    # 实测证据：`notes_fts.body` = "原始 内容 e3341add… 等待 本地 视频 转写"，
    # 而 md 正文是"啥是伟大的爱情…"。
    _reindex_inbox(item_id)
    # v62（用户 2026-11-20）：归档建议只在加工区/原创区「入库流程前」起作用，
    # 采集完成时不再自动跑（改由 review 详情接口按需触发，见 review_service）。
    _progress(item_id, 0.5)
    # v70ax：采集完成 → 发系统通知（用户 2026-11-27：「系统提示和软件内提示
    # 不同步」）。`_notify_done` 以前定义了但**从未被调用**，
    # 于是"采集完成"从来只有软件内 toast、没有系统通知。
    #
    # 放在这里（三条分支的汇聚点）而不是各分支里 —— 只加一条必漏。
    # `notify()` 内部会判"用户是否正在看软件"，在看就不发，不会重复打扰。
    _notify_done(item, str(item.get("platform") or ""))


def _reindex_inbox(item_id: int) -> None:
    """把该条目的原文 md 重新索引一次（失败不影响采集主流程）。

    v70：文件还在**缓存区**（未审阅通过）时直接跳过 —— 缓存区的草稿不该
    进 FTS / 图谱。等 `confirm-collect` 把它搬进 A 层时，`promote_inbox`
    会自己重建索引（见 ingest_service._index_promoted）。
    """
    try:
        from app.services.index_service import get_index_service

        svc = get_index_service()
        ingest = get_ingest_service()
        item = ingest.get_item(item_id) or {}
        inbox = str(item.get("inbox_path") or "")
        if not inbox:
            return
        if ingest.is_staged(inbox):
            return
        p = Path(inbox)
        if p.exists():
            svc.reindex_one(p)
    except Exception:  # noqa: BLE001 - 索引失败不该让采集回滚
        import logging

        logging.getLogger(__name__).warning(
            "采集完成但重建索引失败：item=%s", item_id, exc_info=True
        )


def _back_to_pending(item_id: int, detail: str) -> None:
    """采集失败 → 退回「待采集」。

    本地模型读不到字幕/音频时，条目不能停在「已采集」——
    那会让用户以为采集成功了，点开却只有一句简介。
    这里把它落到 extract_failed（前端采集队列的「待采集」组），
    保留失败原因，界面上是红色失败态，可以重新采集或删除。
    """
    ingest = get_ingest_service()
    item = ingest.get_item(item_id) or {}
    try:
        ingest.transition(
            item_id,
            "extract_failed",
            error_reason=str(item.get("error_reason") or "asr_failed"),
            error_detail=(detail or "未能读取字幕/音频")[:500],
        )
    except Exception as exc:  # noqa: BLE001
        # v70u：迁移失败必须留痕（原来 pass）。失败退回本身就是为了让用户
        # 看到"这条挂了、可以重试"，静默失败等于把它藏起来。
        import logging

        logging.getLogger(__name__).error(
            "退回待采集失败 item=%s err=%s", item_id, exc, exc_info=True
        )
    # v70t（用户 2026-11-24）：「强制转写后如果没选保留音频，用来转写的
    # 音频文件实际应该删除，你看看落实没有」。
    #
    # 查下来成功路径（_mark_raw_ready）已经清了，但**失败路径漏了** ——
    # 转写失败退回 extract_failed 时音频一直留在
    # `data/cache/review/assets/audio/`。用户这台机器转写失败很常见
    # （CPU 慢、无字幕视频多），音频会越积越多，而且用户明确没勾保留。
    #
    # 失败时更要清：这条素材本来就没转出东西，留着一份 MP3 毫无用处。
    # 用户点「重试」时 `_handle_asr_impl` 会从 media_url 重新下载/抽音频
    # （路径 2），不依赖这个残留文件。
    _drop_audio_if_not_requested(item_id)

    # 退回待采集时，**把 items.raw_text 里已有的内容写进 md 正文**。
    #
    # ## 为什么（用户实测，2026-11-27）
    #
    # `data/cache/review/2026-11-27-原来世间只有一门学科.md` 全文 358 字节，
    # `## 字幕/正文全文` 下面是空的，而 `items.raw_text` 有 63 字（UP主+简介）。
    # 原因是采集走了 `need_transcript` 分支：md 正文故意留空等转写
    # （v64 为了不让正文"先变一次再变一次"），简介只暂存在 raw_text 里。
    # 而这里 —— 转写失败、要退回待采集 —— **没有把它写回 md**。
    #
    # 于是用户打开笔记看到的是"一个标题 + 一个空段落"。
    # 63 字简介确实不足以当正文，但"63 字 + 一句说明"远好过"空标题"：
    # 至少能认出这是哪条内容、能决定重不重试。
    #
    # 为什么不做 ≥200 字的门槛：门槛只该决定"要不要退回失败"，
    # 不该决定"要不要把手上的内容显示出来"。有多少给多少。
    _flush_raw_text_to_inbox(item_id)
    _progress(item_id, 0.5)


#: 追加在"仅简介"正文后面的说明。**必须显眼**，否则用户会以为这是完整正文。
_PARTIAL_NOTE = (
    "> 以上是采集到的简介/标题，**未取到字幕或音频正文**。\n"
    "> 可以点「重新采集」再试一次，也可以手动补正文。"
)


def _keepalive(item_id: int, label: str) -> Any:
    """`JobQueue.keepalive()` 的安全包装：拿不到队列时退化成空上下文。

    为什么要包一层：pipeline 的 handler 在测试里可能没有队列（直接调
    `handle_asr`），而心跳只是"防误杀"的保险，不该成为前置依赖。
    """
    try:
        from app.workers.queue import get_queue

        return get_queue().keepalive(item_id, label)
    except Exception:  # noqa: BLE001
        import contextlib

        return contextlib.nullcontext()


def _pending_intro(text: str) -> str:
    """采集阶段写进 md 的"临时正文"：已有简介就带上，没有就交空串。

    为什么不能直接写 `result.text`（v64 的做法是写空串）：
      · 写 `result.text` → 用户看到正文先变一次再变一次，像采了两遍；
      · 写空串 → 转写卡住时 md 永久空着，用户完全不知道发生了什么。
    折中：写"简介 + 明确标注这不是最终正文"。一次就到位，且不会误导。
    """
    brief = (text or "").strip()
    if not brief:
        # 没有可展示的内容 → 交给 inbox_doc 的占位说明（PLACEHOLDER_PENDING）
        return ""
    return f"{brief}\n\n{_PARTIAL_NOTE}"


def _flush_raw_text_to_inbox(item_id: int) -> None:
    """把 `items.raw_text` 的现有内容写进 md 主正文（只增不减）。

    ## 三条约束

    1. **不覆盖已有正文**：md 里如果有真内容（上一次转写留下、用户手写），
       一个字都不许动。只在"md 正文为空 / 只有占位"时才写。
    2. **raw_text 也为空就什么都不做**：没内容可写，占位说明由
       `inbox_doc.render()` 负责，这里不重复造。
    3. **失败不影响主流程**：这是一个展示层的补救，写不进去只能留日志 ——
       不能因为 md 写失败让"退回待采集"这个动作本身失败。

    ## 为什么走 `AInboxDoc` 而不是拼字符串

    md 里有音频内嵌行、OCR 段、用户自己加的段。拼字符串就会像批次 3 那样
    把别的段吃掉。结构层解析 → 只改主正文 → 整体渲染，是唯一安全的做法。
    """
    ingest = get_ingest_service()
    item = ingest.get_item(item_id) or {}
    raw = str(item.get("raw_text") or "").strip()
    if not raw:
        return
    inbox = str(item.get("inbox_path") or "").strip()
    if not inbox:
        return
    path = Path(inbox)
    if not path.is_file():
        return

    note = vault_mod.read_note(path)
    if note is None:
        return
    doc = inbox_doc.AInboxDoc.parse(note.body)
    # 已经有真正文 → 不动。
    #
    # 判据必须和 `_update_inbox_body` 用同一套（`inbox_doc.is_placeholder_text`）：
    # `parse()` 只把 `PLACEHOLDER_PENDING` 还原成空串，但上传时写的
    # 「（等待本地视频转写）」这类占位它不认识 —— 只判 `strip()` 的话
    # 那个占位会被当成"已有真正文"，于是简介永远补不进去
    # （用户看到的是一个"等待转写"的占位，而不是已经抓到的简介）。
    if not inbox_doc.is_placeholder_text(doc.transcript):
        return

    doc.with_transcript(f"{raw}\n\n{_PARTIAL_NOTE}")
    fm = dict(note.frontmatter)
    # 状态**重新查一次**：`_back_to_pending` 里已经先 transition 过了，
    # 上面拿到的 `item` 是转场之前的快照，写回去会把状态倒退回旧值。
    fresh = ingest.get_item(item_id) or item
    fm["status"] = str(fresh.get("status") or "extract_failed")
    # 标一个字段让上层/界面知道"这段正文是简介兜底，不是真转写"。
    # 用 frontmatter 而不是正文标记，是为了别让它污染 FTS 里的正文统计。
    fm["transcript_partial"] = True
    try:
        vault_mod.write_note_atomic(path, fm, doc.render())
    except Exception:  # noqa: BLE001
        logger.warning(
            "退回待采集时把简介写回 md 失败 item=%s path=%s", item_id, inbox, exc_info=True
        )
        return
    logger.info(
        "item=%s 转写未成功，已把 %s 字简介写进 md 正文（标 transcript_partial）",
        item_id,
        len(raw),
    )


def handle_audio(item_id: int) -> None:
    """只归档音频（MP3 + 时长），**不转写**（v71m，2026-11-30）。

    ## 为什么需要这个任务

    界面上那个勾选框叫**「保留音频」**，用户勾它只想把 mp3 存下来。
    但原来的 `recognition.should_transcribe` 把它当成了"必须转写"：

        if collect_audio and media_available:
            return True

    于是已经拿到的 B 站字幕（实测 3813 字）被扔掉，改跑本地 CPU 转写。
    8.8 分钟的音频在无独显的机器上要啃十几分钟，只为留一个 mp3。

    现在拆开了：正文用字幕，mp3 由本任务在后台慢慢下。

    ## 为什么是独立任务而不是同步做

    `media_service.resolve_local` 的下载读超时是 180 秒，加上分片/代理回退
    可能几分钟。同步跑会**占着素材闸门**（同一时刻只跑一条素材）——
    用户一次贴 5 个链接，后面 4 个全在等第一个下载完，比原来更糟。

    ## 失败了怎么办

    **只记 warning，不把条目打成失败**。正文已经用字幕拿到了，
    音频是附赠品；为了一个 mp3 下载失败去卡住一条本来可用的笔记不划算。
    用户想补可以在采集区重新勾选后重试。
    """
    ingest = get_ingest_service()
    item = ingest.get_item(item_id)
    if item is None:
        return

    # 幂等：已经有归档好的音频就直接返回（重试 / 重复排队都不该重下）
    existing = str(item.get("audio_path") or "").strip()
    if existing and Path(existing).is_file():
        _stage(item_id, "音频已归档，跳过下载", 0.95)
        return

    media_ref = str(item.get("media_url") or "").strip()
    url = str(item.get("source_url") or "").strip()
    source = media_ref or url
    if not source:
        logger.info("item=%s 没有可下载的媒体源，跳过音频归档", item_id)
        return

    platform = str(item.get("platform") or "")
    referer = _MEDIA_REFERERS.get(platform)

    _stage(item_id, "下载音频并归档…", 0.6)
    logger.info("音频归档开始 item=%s 来源=%s platform=%s", item_id, source[:200], platform)

    from app.services.media_service import get_media_service

    media_svc = get_media_service()
    try:
        # 下载阶段必须有心跳：yt-dlp / httpx 读超时可能几分钟，
        # 队列判僵尸看的是"有没有人写库"，不是"有没有进展"。
        with _keepalive(item_id, "下载音频中"):
            archived = media_svc.archive_ref(source, item_id=item_id, referer=referer)
    except Exception as exc:  # noqa: BLE001 - 音频是附赠，不能拖垮采集
        logger.warning("音频归档异常 item=%s：%s", item_id, exc, exc_info=True)
        return

    if not archived.ok:
        # 只警告：正文已经用字幕了，这条素材仍然可用
        logger.warning(
            "音频归档失败 item=%s（正文不受影响，仅未保留 MP3）：%s",
            item_id,
            archived.error,
        )
        return

    audio_path = archived.audio_path
    # 按条目标题改名，与 A 层 md 同名（v65）：用户翻目录时找得到
    try:
        audio_path = media_svc.rename_audio(audio_path, str(item.get("title") or ""))
    except Exception as exc:  # noqa: BLE001 - 改名是锦上添花
        logger.warning("音频改名失败 item=%s：%s", item_id, exc)

    ingest.update_item(
        item_id,
        audio_path=audio_path,
        audio_hash=archived.audio_hash or None,
        audio_ms=archived.duration_ms or None,
    )

    # 写进 A 层 md：frontmatter 字段 + 正文内嵌播放器
    try:
        _write_audio_meta_to_note(
            item_id,
            audio_path=audio_path,
            audio_hash=archived.audio_hash,
            duration_ms=archived.duration_ms,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("音频信息写入 md 失败 item=%s：%s", item_id, exc, exc_info=True)

    _stage(item_id, "音频归档完成", 1.0)
    logger.info(
        "音频归档结束 item=%s 路径=%s 时长=%sms",
        item_id,
        audio_path,
        archived.duration_ms or 0,
    )


def handle_asr(item_id: int) -> None:
    """ASR 任务的兜底包装：任何未预期异常都必须把条目退回「待采集」。

    否则（例如本机缺少 faster-whisper、模型文件损坏）item 会停在
    extracting，界面只看到「任务失败」，既没有正文也无法重试。
    """
    try:
        _handle_asr_impl(item_id)
    except Exception as exc:  # noqa: BLE001
        # 留一条带 traceback 的日志：`jobs.last_error` 只存 2000 字，
        # 而排查"音频下载完成了、转写却静默卡住"要看完整调用栈。
        logger.error("ASR 任务失败 item=%s：%s", item_id, exc, exc_info=True)
        _back_to_pending(item_id, f"{type(exc).__name__}: {exc}"[:500])
        raise


def _handle_asr_impl(item_id: int) -> None:
    """ASR 转写任务：媒体 → 归档 MP3 → faster-whisper → 写回 A 层。

    三条路径，优先级从高到低：
    1. `items.audio_path` 已有归档 MP3 → 直接转写（重试不用重新下载/转码）
    2. `items.media_url` → 下载 + 抽 MP3 归档 → 转写（解析出的直链/用户上传）
    3. 原始链接 + yt-dlp（抖音/快手基本走不通：要登录、短链失效）

    转写过程中通过 `on_progress` 实时报「识别语音 N 段 · 预计还需 X」，
    而不是让进度条卡在 45% 一动不动。
    """
    ingest = get_ingest_service()

    item = ingest.get_item(item_id)
    if item is None:
        return

    url = str(item.get("source_url") or "")
    media_ref = str(item.get("media_url") or "").strip()
    archived_audio = str(item.get("audio_path") or "").strip()
    audio_hash = str(item.get("audio_hash") or "").strip()
    if not url and not media_ref and not archived_audio:
        return

    from app.services.asr_service import get_asr_service

    asr_svc = get_asr_service()

    def on_progress(done: int, total: float, pos: float) -> None:
        if total > 0:
            ratio = min(1.0, max(0.0, pos / total))
            _stage(
                item_id,
                f"识别语音 {done} 段 · {pos:.0f}/{total:.0f}s · "
                f"预计还需 {_fmt_eta(total - pos)}",
                0.45 + 0.25 * ratio,
            )
        else:
            _stage(item_id, f"识别语音 第 {done} 段…")

    if archived_audio and Path(archived_audio).exists():
        _stage(item_id, "复用已归档音频，开始识别…", 0.45)
        # 进转写前打一条**可事后核对**的日志。
        #
        # 为什么（用户实测的 3.5 小时卡死）：`audio/item7_*.m4a` 在 16:34
        # 就下载完成了（9.9MB），而 job 33 一直显示「下载并抽取音频…」、
        # progress 恒 0.43 —— 也就是说"下载完成"到"转写开始"之间**没有任何
        # 留痕**，事后完全无法区分"卡在下载"还是"卡在转写"。
        # 手动跑 asr_service.transcribe() 同一 URL 152 秒就出 3795 字，
        # 靠的就是"分开测两段"才知道卡的是队列而不是引擎。
        logger.info(
            "ASR 开始转写 item=%s 音频=%s 大小=%.1fMB 时长=%sms 模型=%s",
            item_id,
            archived_audio,
            _safe_mb(archived_audio),
            item.get("audio_ms") or 0,
            getattr(get_config().asr, "model_size", "?"),
        )
        # 心跳包住整段转写：`_transcribe_segments` 每个分段都会回调
        # on_progress，本来就有心跳；但**模型首次加载**（含 Hub 下载）
        # 在那之前，可能静默好几分钟。包一层不亏。
        with _keepalive(item_id, "识别中"):
            result = asr_svc.transcribe_file(archived_audio, on_progress=on_progress)
        result.audio_path = archived_audio
        result.audio_hash = audio_hash
        # 原始上传文件还在 cache/incoming 等着（OCR 抽帧要用），
        # 补回路径，收尾时 finalize 才知道该删谁。
        result.video_path = _local_media_path(media_ref)
    else:
        _stage(item_id, "下载并抽取音频（统一存 MP3）…", 0.43)
        logger.info(
            "ASR 开始下载/抽音频 item=%s 来源=%s platform=%s",
            item_id,
            (media_ref or url)[:200],
            item.get("platform"),
        )
        # **下载阶段必须有心跳**：yt-dlp 的 timeout 是 900 秒，走代理回退
        # 还会跑两次（最坏 ~30 分钟），期间一次进度都没有。而这个阶段
        # 恰好是"30 分钟没动就判僵尸"最容易误杀的地方 —— 判据看的是
        # "有没有人写库"，不是"有没有进展"。套一层定时写库就解耦了。
        with _keepalive(item_id, "下载中"):
            if media_ref:
                referer = _MEDIA_REFERERS.get(str(item.get("platform") or ""))
                result = asr_svc.transcribe_media(
                    media_ref, item_id=item_id, referer=referer, on_progress=on_progress
                )
            else:
                result = asr_svc.transcribe(url, item_id=item_id, on_progress=on_progress)

    logger.info(
        "ASR 结束 item=%s ok=%s 字数=%s 耗时=%sms 错误=%s",
        item_id,
        result.ok,
        len(str(result.text or "")),
        result.elapsed_ms,
        (result.error or "")[:200],
    )

    platform = str(item.get("platform") or "")

    if not result.ok:
        # 转写失败（本地模型读不到字幕/音频）→ **退回「待采集」**。
        #
        # 以前这里直接 _mark_raw_ready，条目就停在「已采集」了 ——
        # 用户看到的是"采集成功"，但正文里只有一句简介，字幕根本没读出来，
        # 也不知道该怎么通过的。现在退回 extract_failed（前端归入「待采集」组），
        # 错误原因保留，界面上是红色失败态，可以重新采集/删除。
        #
        # 例外：原文本身有实质内容（平台 SSR 给的完整文案）时，
        # 转写失败不影响这条素材可用 —— 那就保留「已采集」，
        # 只是标记 asr_failed 让用户知道音频没读出来。
        #
        # 音频若已归档，照样落库：它是人耳复核的载体，转写失败也有价值。
        if result.audio_path and Path(result.audio_path).exists():
            ingest.update_item(
                item_id,
                audio_path=result.audio_path,
                audio_hash=result.audio_hash or None,
                audio_ms=result.duration_ms or None,
            )
        detail = (result.error or "ASR 转写失败")[:500]
        # 已有正文（平台 SSR 给的完整文案）才有保留价值 ——
        # 正文得看 item.raw_text，不是 result.text（失败时那是空的转写结果）。
        has_real_text = _has_usable_text(item)
        ingest.update_item(
            item_id,
            extractor=f"{item.get('extractor')}+asr_failed",
            error_reason="asr_failed",
            error_detail=detail,
        )
        if has_real_text:
            _stage(item_id, "转写未成功，检查是否需要识别画面文字…", 0.7)
            if not enqueue_ocr_for_empty_asr(item_id, platform, result.video_path):
                _finish_media(item_id, result.video_path)
            _mark_raw_ready(item_id)
            return
        # 字幕也没读到 → 采集失败，退回待采集
        _stage(item_id, "转写未成功，退回待采集…", 0.7)
        if not enqueue_ocr_for_empty_asr(item_id, platform, result.video_path):
            _finish_media(item_id, result.video_path)
        _back_to_pending(item_id, detail)
        return

    # 文本写回 A 层 md（asr: true）
    # 双保险：空转写绝不覆盖已有正文（否则下游 AI 会拿到 0 字）
    if not str(result.text or "").strip():
        detail = "转写结果为空，未覆盖原有正文"
        has_real_text = _has_usable_text(item)
        ingest.update_item(
            item_id,
            error_reason="asr_empty",
            error_detail=detail,
        )
        if has_real_text:
            _stage(item_id, "转写结果为空，检查是否需要识别画面文字…", 0.7)
            if not enqueue_ocr_for_empty_asr(item_id, platform, result.video_path):
                _finish_media(item_id, result.video_path)
            _mark_raw_ready(item_id)
            return
        _stage(item_id, "转写结果为空，退回待采集…", 0.7)
        if not enqueue_ocr_for_empty_asr(item_id, platform, result.video_path):
            _finish_media(item_id, result.video_path)
        _back_to_pending(item_id, detail)
        return

    _stage(item_id, f"识别完成（{len(result.segments)} 段 / {len(result.text)} 字），整理文本…", 0.7)

    # v65（用户 2026-11-20）：A 层音频按条目标题命名，与 A 层 md 同名。
    # 内容寻址的 `<hash>.mp3` 只用来做去重锚点；用户翻 A 层、B 层按相对路径
    # 回指时，文件名跟标题一致才找得到。改名失败不影响后续流程（返回原路径）。
    if result.audio_path:
        try:
            from app.services.media_service import get_media_service as _ms

            result.audio_path = _ms().rename_audio(
                result.audio_path, str(item.get("title") or "")
            )
        except Exception:  # noqa: BLE001 - 改名是锦上添花，不能阻断转写收尾
            pass

    # 归档元数据落库：音频路径、哈希（去重锚点）、时长（进度 ETA 用）
    if result.audio_path or result.audio_hash or result.duration_ms:
        ingest.update_item(
            item_id,
            audio_path=result.audio_path or None,
            audio_hash=result.audio_hash or None,
            audio_ms=result.duration_ms or None,
        )

    # 分段落盘（带时间戳）。播放器跳转 / SRT 导出 / 重新校对全靠它。
    if result.segments and result.audio_hash:
        try:
            from app.services.media_service import TranscribeSegment, get_media_service

            get_media_service().save_segments(
                result.audio_hash,
                [TranscribeSegment(**s) for s in result.segments],
                {
                    "title": str(item.get("title") or ""),
                    "item_id": item_id,
                    "model": result.model,
                    "text": result.text,
                },
            )
        except Exception:  # noqa: BLE001
            # 分段落不了盘不影响正文（正文已经写进 raw_text 和 md），
            # 但播放器跳转 / SRT 导出 / 重新校对都会变成不可用。
            # 静默失败的症状是「这条视频有字幕但点不进那一段」，没人知道为什么。
            logger.warning(
                "分段结果落盘失败 item=%s hash=%s，播放器跳转/SRT 导出会不可用",
                item_id,
                result.audio_hash,
                exc_info=True,
            )

    inbox_path = item.get("inbox_path")
    if inbox_path:
        path = Path(inbox_path)
        if path.exists():
            note = vault_mod.read_note(path)
            if note is not None:
                fm = dict(note.frontmatter)
                fm["asr"] = True
                fm["extractor"] = "media_asr" if media_ref else "ytdlp_asr"
                # 音频相关字段（audio_file/audio_hash/audio_duration + 正文内嵌）
                # 由 `_write_audio_meta_to_note` 统一写 —— v71m 抽出来的公共实现，
                # 「只归档不转写」的 handle_audio 走同一份逻辑。
                if result.audio_path:
                    fm["audio_file"] = _audio_file_relpath(result.audio_path)
                if result.audio_hash:
                    fm["audio_hash"] = result.audio_hash
                if result.duration_ms:
                    fm["audio_duration"] = f"{result.duration_ms // 60000}:{result.duration_ms // 1000 % 60:02d}"
                body = note.body
                # v70ai（批次 3）：正文写带 `[mm:ss]` 的时间轴。
                #
                # 为什么必须和 DB 的 raw_text 分开：raw_text 是检索/向量/AI 的
                # 输入，带时间码会让 `[00:00]` 变成 `00`/`08` 这类数字 token
                # （FTS 里能搜到"00"命中所有视频），也会白占向量预算。
                # 所以 md 正文 = render_timeline(segments)，DB = result.text。
                timeline = result.text
                if bool(getattr(get_config().asr, "timestamp_body", True)):
                    timeline = render_timeline(result.segments, result.text)
                # 批次 6 第 3 步：改走结构层 —— 只换主正文段，OCR 段和
                # 用户自己加的段原样保留。旧实现里的
                # `splice_section` + `drop_section("ASR 转写全文")` 两步
                # 归一到 `AInboxDoc` 里（老标题在解析时就映射成新标题，
                # 不会出现同一份文本被两个段各索引一遍）。
                body = _replace_transcript(body, timeline)
                # v70az（用户 2026-11-27）：「检查 B 站读字幕的模块到底实现了吗，
                # 怎么都是显示的转写视频」。
                #
                # 查下来模块是完整的（`_fetch_subtitle` 走 x/player/v2），
                # 但**用户没配 Cookie**，而匿名请求 B 站返回的 subtitles
                # 恒为空数组 —— 于是 5 条 B 站视频全部 0 字字幕、全部退到 ASR。
                #
                # 为什么用户「看不出来」：适配器在 `result.text` 里写过
                # 「（未获取到字幕：B 站要求登录态…）」，但走 ASR 时
                # （a）A 层正文一开始写空、字幕只暂存 items.raw_text
                # （b）转写完成后 raw_text 被 `result.text`（纯转写）覆盖
                # 于是那句说明彻底消失，界面上只剩"转写完成"，看不出字幕没取到。
                #
                # 现在：把原因写进正文顶部的说明行（不是 error —— 这不是失败，
                # 转写本身是成功的），让用户一眼知道"这条是转写来的，
                # 而且是为什么"。同类提示只在没配 Cookie 时出现一次，
                # 不会每条都刷屏。
                src_hint = _subtitle_source_hint(item)
                if src_hint and src_hint not in body:
                    body = f"{src_hint}\n\n{body}"
                # v62（用户 2026-11-20）：原素材有音频时，音频"镶嵌"在文本里 ——
                # 用 Obsidian 内嵌语法 ![[文件名]]，打开 A 层原文就能直接播放；
                # 文件名是内容 hash，Obsidian 能唯一解析，B 层按相对路径索引过来
                # 时音频就跟着一起出现，不用再去媒体目录里翻。
                audio_name = Path(str(result.audio_path)).name if result.audio_path else ""
                if audio_name and f"![[{audio_name}]]" not in body:
                    body = f"![[{audio_name}]]\n\n{body}"
                vault_mod.write_note_atomic(path, fm, body)

    ingest.update_item(
        item_id,
        raw_text=result.text,
        extractor="media_asr" if media_ref else "ytdlp_asr",
        asr=True,
    )
    _notify_asr_done(str(item.get("title") or ""))
    _stage(item_id, "写入笔记…", 0.74)
    # v31：转写完成 → 原文就绪，不自动跑 AI。
    # OCR 视配置决定是否补画面文字（默认只在 ASR 空结果时跑，这里不会触发）。
    if not _maybe_enqueue_ocr(item_id, platform, result.video_path):
        _finish_media(item_id, result.video_path)
    _mark_raw_ready(item_id)


def handle_ocr(item_id: int) -> None:
    """画面文字识别：视频帧 → 带时间码的文本，补进 A 层正文。

    只有在 ASR 没转出东西（或配置成 always）时才会排进来。
    结果作为独立段落 `## 画面文字（OCR）` 追加，**不覆盖** ASR 正文 ——
    OCR 有噪声（水印、UI、图表数字），混进正文会让下游 AI 摘要跑偏。
    """
    ingest = get_ingest_service()
    item = ingest.get_item(item_id)
    if item is None:
        return

    platform = str(item.get("platform") or "web")
    media_ref = str(item.get("media_url") or "").strip()
    if not media_ref:
        detail = "没有可用的视频来源，无法识别画面文字"
        ingest.update_item(
            item_id,
            error_reason="ocr_skipped",
            error_detail=detail,
        )
        if not _has_usable_text(item):
            _back_to_pending(item_id, detail)
            return
        _mark_raw_ready(item_id)
        return

    from app.services.media_service import get_media_service

    media = get_media_service()
    referer = _MEDIA_REFERERS.get(platform)
    _stage(item_id, "准备视频画面…", 0.76)
    ok, local, error = media.resolve_local(media_ref, item_id=item_id, referer=referer)
    if not ok or not local:
        detail = (error or "视频不可读")[:400]
        ingest.update_item(
            item_id,
            error_reason="ocr_failed",
            error_detail=detail,
        )
        if not _has_usable_text(item):
            _back_to_pending(item_id, detail)
            return
        _mark_raw_ready(item_id)
        return

    from app.services.ocr_service import get_ocr_service

    ocr_svc = get_ocr_service()

    def on_progress(done: int, total: int) -> None:
        if total > 0:
            _stage(
                item_id,
                f"识别画面文字 {done}/{total} 帧",
                0.76 + 0.12 * min(1.0, done / total),
            )

    _stage(item_id, "识别画面文字…", 0.76)
    result = ocr_svc.transcribe_video(
        local,
        duration_ms=int(item.get("audio_ms") or 0),
        on_progress=on_progress,
        asr_text=str(item.get("raw_text") or ""),
    )

    if not result.ok:
        detail = (result.error or "画面文字识别失败")[:400]
        ingest.update_item(
            item_id,
            error_reason="ocr_failed",
            error_detail=detail,
        )
        _finish_media(item_id, local)
        # 正文也是空的话，ASR 和 OCR 两条路都没读出东西 → 退回待采集
        if not _has_usable_text(item):
            _back_to_pending(item_id, detail)
            return
        _mark_raw_ready(item_id)
        return

    # 带时间码的结果落盘（工件目录按音频哈希归档；没有音频时按条目编号）
    bucket = str(item.get("audio_hash") or f"item{item_id}")
    try:
        import json

        target = media.dir("ocr") / f"{bucket}.json"
        target.write_text(
            json.dumps(
                {
                    "item_id": item_id,
                    "frames": result.frames,
                    "lines": [line.as_dict() for line in result.lines],
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass

    existing = str(item.get("raw_text") or "").strip()
    # 重试 OCR 时先把旧 OCR 段从 raw_text 里剪掉，否则每跑一次叠一份
    # （旧实现是 `existing + 新段`，同一个视频重试两次就是两份画面文字）。
    #
    # 注意这里是 **DB 的 raw_text**（纯文本，没有 `##` 标题），
    # 所以走 transcript 的段操作；md 那边走结构层，两条路别混。
    base = drop_section(existing, "画面文字（OCR）").strip()
    ocr_block = f"## 画面文字（OCR）\n{result.text}"
    new_text = f"{base}\n\n{ocr_block}" if base else ocr_block

    _stage(item_id, "把画面文字写进笔记…", 0.9)

    inbox_path = item.get("inbox_path")
    written = False
    if inbox_path:
        note_file = Path(inbox_path)
        if note_file.exists():
            note = vault_mod.read_note(note_file)
            if note is not None:
                fm = dict(note.frontmatter)
                fm["ocr"] = True
                fm["extractor"] = f"{item.get('extractor') or 'media'}+ocr"
                # 批次 6 第 3 步：**只替换 OCR 自己那一段**，不碰
                # `## 字幕/正文全文`。旧实现在这里用 raw_text（纯文本）重建
                # 整个正文段，ASR 写的时间轴会被无提示地换成纯文本 ——
                # 而 raw_text 正是因为"要纯文本"才不带时间码的。
                # 现在由结构层保证：改 ocr 字段，transcript 字段原样保留。
                doc = inbox_doc.AInboxDoc.parse(note.body)
                doc.with_ocr(result.text)
                vault_mod.write_note_atomic(note_file, fm, doc.render())
                written = True

    if not written:
        # 没有可写的 A 层文件时新建一个，保证正文可查
        note_file = ingest.write_inbox(
            url=str(item.get("source_url") or ""),
            platform=platform,
            title=str(item.get("title") or f"画面文字-{item_id}"),
            text=new_text,
            extractor="ocr",
            asr=False,
            # v70：OCR 还在采集阶段，同样只写缓存区
            staged=True,
        )
        ingest.update_item(item_id, inbox_path=note_file.as_posix())

    ingest.update_item(
        item_id,
        raw_text=new_text,
        extractor=f"{item.get('extractor') or 'media'}+ocr",
        # **空串 = 清空**（update_item 里 None 表示"这个字段不动"）。
        # 原来传 None，OCR 明明成功了，error_reason 还留着 asr_failed，
        # 界面一直显示红色失败标记。
        error_reason="",
        error_detail="",
    )
    _finish_media(item_id, local)
    _mark_raw_ready(item_id)


def _finish_media(item_id: int, video_path: str) -> None:
    """收尾：按配置决定原视频去留（删掉 / 移到 media/video）。

    **必须在 ASR 和 OCR 都跑完之后调**。ASR 一完成就删，
    OCR 就没画面可抽帧了 —— 而且这个 bug 表现成「OCR 偶尔为空」，
    很难查。
    """
    try:
        from app.services.media_service import get_media_service

        item = get_ingest_service().get_item(item_id) or {}
        bucket = str(item.get("audio_hash") or f"item{item_id}")
        get_media_service().finalize(video_path, bucket)
    except Exception:  # noqa: BLE001
        # 收尾失败不影响转写结果，但**必须留痕**：finalize 负责删原视频
        # （用户没勾保留时）。静默失败的症状是磁盘一点点涨、谁也查不出
        # 是哪一步漏删 —— "不重要"和"看不见"是两件事。
        logger.warning("收尾清理媒体失败 item=%s path=%s", item_id, video_path, exc_info=True)


def _log_ocr_decision(tag: str, detail: str) -> None:
    """记录一次 OCR 触发判定（跑或跳过都记）。

    ## 为什么用 `logger.info` 而不是 `print`（v70au 修）

    原来这里是 `print(...)` —— 在**开发时**（控制台跑）能看见，
    但打包后的程序 `console=False`，**stdout 没有窗口**，
    而那些 print 也不会进 `data/logs/app.log`（那套是 logging handler）。

    结果就是：用户问「这个视频为什么没跑 OCR」，日志里一片空白。
    我自己在真机验证时就撞上了 —— 抓不到任何 `[ocr]` 行。

    用 `logger` 之后，`setup_logging()` 装的文件 handler 会把它写进
    `data/logs/app.log`、`<vault>/_reports/logs/app.log` 和程序目录三处，
    用户随手就能翻到。
    """
    logger.info("[ocr] %s %s", tag, detail)


#: 兼容旧名（有测试/脚本可能直接引用）
_log_ocr_skip = _log_ocr_decision


def _screen_has_text(cfg: object, video_path: str) -> bool:
    """判断画面上的「内容文字」是否够多，够多就该跑 OCR。

    v70ag（用户 2026-11-26：「先跑 8/60，看效果再决定」）。

    **为什么不用 ASR 字密度**（原计划，实测推翻）：
    22 条真实口播样本的字密度下限是 **189 字/分**，中位 308。
    阈值定 80 或 150 都永远触发不了；而教学类视频口播是连续的，
    密度同样不低。所以「密度低 → 需要 OCR」这个因果不成立。
    完整数据见 `docs/OCR_THRESHOLD_STUDY.md`。

    改用屏幕分区统计（`OcrService.probe_text_density`）：
      · 边缘行数 ≥ 8 —— 有标签栏/任务栏/菜单，说明是桌面录屏
      · 中部字符 ≥ 60 —— 屏幕中部有正文
    实测边缘行数在 5 个样本上完全分离（教学 13.9+ vs 口播 2.0）。
    """
    try:
        from app.services.ocr_service import get_ocr_service

        svc = get_ocr_service()
        if not svc.available():
            return False
        density = svc.probe_text_density(
            video_path,
            frames=int(getattr(cfg, "sparse_probe_frames", 4)),
        )
    except Exception as exc:  # noqa: BLE001
        # 判定失败不能拦住主流程 —— 判不出就不跑 OCR（保守）
        _log_ocr_decision(Path(video_path).name[:24], f"跳过：画面探测失败（{type(exc).__name__}）")
        return False

    edge = float(density.get("edge_lines") or 0)
    mid_lines = float(density.get("mid_lines") or 0)
    mid_chars = float(density.get("mid_chars") or 0)
    edge_th = float(getattr(cfg, "sparse_edge_lines", 8.0))
    mid_th = float(getattr(cfg, "sparse_mid_lines", 10.0))

    # 把三个数字都打出来 —— 用户问"这个视频为什么没跑 OCR"时，
    # 光看结论（跑/不跑）没用，要看是哪个判据差多少。
    tag = Path(video_path).name[:24]
    # 三个数字**永远都打**，不管最终命中哪条判据。
    #
    # 为什么：排查时需要交叉校验口径。比如 `mid_chars` 和 `mid_lines`
    # 量级差 3~10 倍，一旦两者接近就说明统计又抄错了（v70au 踩过）。
    # 只打"命中的那个数字"会让这种交叉校验无从下手。
    detail = f"（中部 {mid_lines:.1f} 行 / {mid_chars:.0f} 字）"
    if edge >= edge_th:
        _log_ocr_decision(
            tag,
            f"触发：边缘行数 {edge:.1f} ≥ {edge_th:g}（桌面上有标签栏/任务栏）{detail}",
        )
        return True
    # 中部判据用**行数**而不是字符数（v70au 按 22 个样本重新校准）。
    #
    # 为什么换：`mid_chars` 在一行超长文字上会爆掉 —— 实测有个口播视频
    # 中部只有 1 行水印却有 99.2 字，拿字符数当判据会把它判成"屏幕字多"。
    # 而行数的分离度好得多：教学 12.0~33.2、口播 0.8~8.2，**完全分离**。
    if mid_lines >= mid_th:
        _log_ocr_decision(
            tag,
            f"触发：中部行数 {mid_lines:.1f} ≥ {mid_th:g}（屏幕上有正文）{detail}",
        )
        return True
    _log_ocr_decision(
        tag,
        f"跳过：边缘 {edge:.1f} < {edge_th:g} 且中部行数 "
        f"{mid_lines:.1f} < {mid_th:g}{detail}",
    )
    return False


def _maybe_enqueue_ocr(item_id: int, platform: str, video_path: str) -> bool:
    """按配置决定是否排 OCR 任务。返回是否排了。

    四档语义见 `OCRConfig` 的 docstring：
      · asr_empty（默认）— 只有 ASR 空才跑，本函数直接返回 False
        （空结果由 `enqueue_ocr_for_empty_asr` 单独触发）
      · sparse — ASR 有内容，但画面上文字多时也跑（本函数处理）
      · always — 无条件跑
      · off — 从不跑

    B站默认跳过：官方字幕 API 已经给了高质量文本，OCR 无增益。
    """
    try:
        cfg = get_config()
    except Exception:  # noqa: BLE001
        return False

    if not cfg.ocr.enabled or cfg.ocr.auto_trigger == "off":
        return False
    skip = {p.strip() for p in str(cfg.ocr.skip_platforms or "").split(",") if p.strip()}
    if platform in skip:
        return False

    # 没有视频就没有帧，OCR 无从下手
    if not video_path or not Path(video_path).exists():
        return False

    trigger = str(cfg.ocr.auto_trigger or "asr_empty")
    if trigger == "always":
        _enqueue(item_id, "ocr", priority=6)
        return True
    if trigger == "sparse" and _screen_has_text(cfg.ocr, video_path):
        _enqueue(item_id, "ocr", priority=6)
        return True
    # 不在这里重复记日志：`_screen_has_text` 已经打出了完整原因
    # （三个数字 + 各自与阈值的比较）。再记一句"文字太少"只会
    # 让日志里每个视频出现两条一模一样的结论，反而增加阅读成本。
    return False  # asr_empty：由失败分支单独触发


def enqueue_ocr_for_empty_asr(item_id: int, platform: str, video_path: str) -> bool:
    """ASR 空结果/失败时的 OCR 入口（受 auto_trigger 约束）。"""
    try:
        cfg = get_config()
    except Exception:  # noqa: BLE001
        return False
    if not cfg.ocr.enabled or cfg.ocr.auto_trigger == "off":
        return False
    skip = {p.strip() for p in str(cfg.ocr.skip_platforms or "").split(",") if p.strip()}
    if platform in skip:
        return False
    if not video_path or not Path(video_path).exists():
        return False
    _enqueue(item_id, "ocr", priority=6)
    return True


def handle_layout(item_id: int) -> None:
    """v56 自动排版任务：正文就绪后，用选中的排版提示词排版并写 layout_text。

    · 内置「无」（prompt_id=0）→ **不排版、不写 layout_text**，任务直接结束。
      v58 改：以前这里会原样抄一遍 layout_text，导致审阅区永远多出一个
      和原文一模一样的「排版结果」框（用户 2026-11-20 反馈）。
    · 自定义提示词 → 本地 ollama，失败如实记 error_detail，**不影响主采集流程**。
    排版是锦上添花，失败不该把已采集的素材打回失败态。
    """
    from app.services.layout_service import get_layout_prompt_service

    ingest = get_ingest_service()
    item = ingest.get_item(item_id)
    if item is None:
        return
    raw_text = str(item.get("raw_text") or "")
    if not raw_text.strip():
        return

    # 用哪条提示词：读 config.toml 里持久化的选择（0 = 内置「无」= 不排版）
    from app.core.config import get_config

    prompt_id = int(get_config().collect.layout_prompt_id or 0)
    # v60：-1 是内置「结构化整理」（会真的排版），只有 0（「无」）才跳过
    if prompt_id == 0:
        return

    _progress(item_id, 0.45)
    try:
        result = get_layout_prompt_service().apply(
            raw_text, prompt_id=prompt_id, item_id=item_id
        )
        if not result.get("ok"):
            # 本地模型没装/失败：记进 error_detail 但不改 status
            ingest.update_item(
                item_id,
                error_reason="layout_failed",
                error_detail=str(result.get("error") or "排版失败")[:500],
            )
    except Exception as exc:  # noqa: BLE001 - 排版失败不拖垮采集
        ingest.update_item(
            item_id,
            error_reason="layout_failed",
            error_detail=f"排版异常：{str(exc)[:400]}",
        )
    finally:
        _progress(item_id, 0.5)


def _persist_suggestions(item_id: int, result: Any) -> None:
    """把 AI 契约结果里的标签/分区建议落到 ai_suggestions（v61 抽出）。

    handle_ai（AI 总结作业）与 handle_suggest（归档建议作业）共用：
    前者同时写摘要，后者只写建议、不动 status/summary。
    """
    from app.core.db import get_db

    db = get_db()

    def _run(conn: Any) -> None:
        conn.execute(
            "DELETE FROM ai_suggestions WHERE note_path = ?", (f"item:{item_id}",)
        )
        for tag in result.tags:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'tag', ?, '', 'pending', ?)",
                (f"item:{item_id}", tag, vault_mod.now_iso()),
            )
        for name in result.new_tags:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'new_tag', ?, ?, 'pending', ?)",
                (
                    f"item:{item_id}",
                    name.get("name", ""),
                    name.get("reason", ""),
                    vault_mod.now_iso(),
                ),
            )
        for part in result.partitions:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'partition', ?, '', 'pending', ?)",
                (f"item:{item_id}", part, vault_mod.now_iso()),
            )
        for name in getattr(result, "new_partitions", None) or []:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'partition_new', ?, ?, 'pending', ?)",
                (
                    f"item:{item_id}",
                    name.get("name", ""),
                    name.get("reason", ""),
                    vault_mod.now_iso(),
                ),
            )
        for kw in result.keywords:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'related_keyword', ?, '', 'pending', ?)",
                (f"item:{item_id}", kw, vault_mod.now_iso()),
            )
        # v61 兜底：本地小模型常只给摘要/关键词、不给标签，
        # 这时用关键词前 3 个当「新标签」候选，保证归档建议不至于空白。
        if not (list(result.tags) or list(result.new_tags)):
            for kw in [str(k).strip() for k in (result.keywords or []) if str(k).strip()][:3]:
                conn.execute(
                    "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                    "suggestion_reason, status, created_at) "
                    "VALUES(?, 'new_tag', ?, ?, 'pending', ?)",
                    (f"item:{item_id}", kw, "关键词兜底：模型没给标签，先用关键词", vault_mod.now_iso()),
                )

    db.write_tx(_run)


def handle_suggest(item_id: int) -> None:
    """归档建议：采集完成后给出标签/分区候选（只算不写库）。

    v74：改成关键词路径（jieba + 词表打分），不再调任何模型 ——
    AI 总结仍走 create 链，智能检索/周报仍走 extract 链；
    这条纯归类用不上语义理解，调模型只是白烧额度。
    只产出 ai_suggestions，**不写摘要、不改 status** —— 审阅区显示成
    虚线 chip，点一下即采纳。
    """
    ingest = get_ingest_service()
    item = ingest.get_item(item_id)
    if item is None:
        return
    raw = str(item.get("raw_text") or "").strip()
    if len(raw) < 40:
        return
    # v71ap：允许对已入 summary 的条目重算建议（自动开关开启时每条都要有）。
    # 旧建议由 _persist_suggestions 的 DELETE + INSERT 覆盖，不会重复追加。
    _progress(item_id, 0.3)
    try:
        # v74：归类建议走关键词路径，不再调模型。
        # 它只做「词表命中 + 正文高频词」，与 AI 路径同产 AIResult 契约，
        # 下游 _persist_suggestions 无需改动。摘要/检索/周报仍走 API。
        from app.services.quick_suggest import quick_suggest_result

        result = quick_suggest_result(str(item.get("title") or ""), raw, max_chars=3000)
    except Exception as exc:  # noqa: BLE001 - 建议失败不影响采集
        ingest.update_item(
            item_id, error_reason="suggest_failed", error_detail=str(exc)[:300]
        )
        return
    if result.ok:
        try:
            _persist_suggestions(item_id, result)
        except Exception as exc:  # noqa: BLE001
            # v58 / T1.11：原来 pass，job 标 done 但建议静默丢失。
            # 至少记 error_reason（不改 status，采集主流程不受影响）。
            logger.error("建议落库失败（item=%s）：%s", item_id, exc, exc_info=True)
            try:
                ingest.update_item(
                    item_id, error_reason="suggest_persist_failed",
                    error_detail=str(exc)[:300],
                )
            except Exception:  # noqa: BLE001 - 记日志优先，写失败不再套娃
                pass
    _progress(item_id, 0.5)


def _enqueue_suggest(item_id: int) -> None:
    """排队一条归档建议（低优先级，dedupe 保证同一素材不重复跑）。

    v63：改成按钮手动触发后，用户可能连点几下 —— dedupe 让重复点击不叠任务。
    """
    # v58：原来 except pass 静默吞掉入队失败 —— 端点照样返回 200
    #「已排队」，用户点完没反应也没报错。改成抛给调用方（端点有 500 处理）。
    from app.workers.queue import get_queue

    get_queue().enqueue(item_id, "suggest", priority=8, dedupe=True)


def handle_ai(item_id: int) -> None:
    """AI 契约任务：调用 AI → 落 ai_suggestions → pending_review。"""
    from app.providers.ai_service import get_ai_service

    ingest = get_ingest_service()
    db = get_db()

    item = ingest.get_item(item_id)
    if item is None:
        return

    raw_text = str(item.get("raw_text") or "")
    if not raw_text.strip():
        ingest.transition(
            item_id,
            "ai_failed",
            error_reason="empty_content",
            error_detail="没有可摘要的内容",
        )
        return

    ingest.transition(item_id, "ai_processing")
    _progress(item_id, 0.8)

    try:
        result = get_ai_service().analyze(raw_text, title=str(item.get("title") or ""))
    except Exception as exc:  # noqa: BLE001
        # 任何未预期异常都必须把条目落回失败态，
        # 否则条目永远停在 ai_processing，界面一直转圈、也无法重试。
        ingest.transition(
            item_id,
            "ai_failed",
            error_reason="ai_internal_error",
            error_detail=f"{type(exc).__name__}: {exc}"[:500],
        )
        raise
    if not result.ok:
        ingest.transition(
            item_id,
            "ai_failed",
            error_reason="ai_contract_failed",
            error_detail=result.error or "AI 契约失败",
        )
        return


    def _run(conn) -> None:
        conn.execute(
            "DELETE FROM ai_suggestions WHERE note_path = ?", (f"item:{item_id}",)
        )
        for tag in result.tags:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'tag', ?, '', 'pending', ?)",
                (f"item:{item_id}", tag, vault_mod.now_iso()),
            )
        for name in result.new_tags:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'new_tag', ?, ?, 'pending', ?)",
                (
                    f"item:{item_id}",
                    name.get("name", ""),
                    name.get("reason", ""),
                    vault_mod.now_iso(),
                ),
            )
        for part in result.partitions:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'partition', ?, '', 'pending', ?)",
                (f"item:{item_id}", part, vault_mod.now_iso()),
            )
        # 词表外的新分区建议（用户勾选确认后才建分区）
        for name in getattr(result, "new_partitions", None) or []:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'partition_new', ?, ?, 'pending', ?)",
                (
                    f"item:{item_id}",
                    name.get("name", ""),
                    name.get("reason", ""),
                    vault_mod.now_iso(),
                ),
            )
        for kw in result.keywords:
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status, created_at) VALUES(?, 'related_keyword', ?, '', 'pending', ?)",
                (f"item:{item_id}", kw, vault_mod.now_iso()),
            )
        conn.execute(
            "UPDATE items SET title = COALESCE(NULLIF(?, ''), title), "
            "ai_summary = ?, ai_summary_type = ?, ai_model = ? WHERE id = ?",
            (
                result.title_suggestion,
                result.summary,
                result.summary_type,
                result.provider,
                item_id,
            ),
        )

    db.write_tx(_run)
    ingest.transition(item_id, "pending_review")

    # 待核准提醒（隔天集中核核准动线）
    try:
        from app.services.notifier import notify_review_ready

        pending = (
            db.scalar("SELECT COUNT(*) FROM items WHERE status = 'pending_review'") or 0
        )
        notify_review_ready(int(pending))
    except Exception:
        # v73：通知坏了必须留痕，原来 pass 让"没弹提醒"变成无解黑盒。
        logger.warning("待核准提醒发送失败", exc_info=True)


def handle_embed(item_id: int) -> None:
    """单条 embedding（bge-m3）。"""
    from app.services.embedding_service import get_embedding_service

    svc = get_embedding_service()
    if not svc.available():
        return
    svc.embed_note_by_item(item_id)


def handle_reindex(item_id: int) -> None:
    """全库重建索引。"""
    from app.services.index_service import get_index_service

    get_index_service().reindex_all()


def handle_scan(item_id: int) -> None:
    """扫描存量 vault（后台任务版，v58 / T2.3）。"""
    from app.services.index_service import get_index_service

    get_index_service().scan_vault(include_tool_dirs=True)


def handle_rebuild_embeddings(item_id: int) -> None:
    """全库向量重建（后台任务版，v58 / T2.3）。"""
    from app.services.embedding_service import get_embedding_service

    get_embedding_service().rebuild_all()


def _enqueue_audio(item_id: int) -> None:
    """排一条「只归档音频」的任务（v71m）。

    仿 `_enqueue_embed` 的写法：先确认条目还在（采集末尾排任务的同时用户
    可能已经删了它，jobs 外键会失败），真撞上外键错误就静默跳过 ——
    那是"人比机器快"，不是故障。
    """
    try:
        from app.core.db import get_db

        if get_db().query_one("SELECT id FROM items WHERE id = ?", (item_id,)) is None:
            return  # 条目已被删除
        from app.workers.queue import get_queue

        # priority=6：排在 extract/asr(默认5之后? 见 enqueue 语义) —— 用与 layout
        # 相当的档位，别抢采集/转写的资源。
        get_queue().enqueue(item_id, "audio", priority=6, dedupe=True)
    except Exception as exc:  # noqa: BLE001 - 音频归档失败不该让采集回滚
        import logging

        if "FOREIGN KEY" in str(exc):
            logging.getLogger(__name__).debug("条目 %s 已删除，跳过排 audio", item_id)
            return
        logging.getLogger(__name__).warning(
            "采集完成但排 audio 任务失败：item=%s", item_id, exc_info=True
        )


def _enqueue(item_id: int, kind: str, priority: int = 5) -> None:
    from app.workers.queue import get_queue

    get_queue().enqueue(item_id, kind, priority=priority)


def _enqueue_layout(item_id: int) -> None:
    """v56：正文就绪后入队自动排版（失败不抛，绝不影响采集主流程）。"""
    try:
        from app.workers.queue import get_queue

        get_queue().enqueue(item_id, "layout", priority=7, dedupe=True)
    except Exception:  # noqa: BLE001
        pass


def _notify_failed(item: dict[str, Any], reason: str) -> None:
    """抓取失败 toast（§5.1）。

    同 `_notify_done`：用 `title_hint` 把哈希标题换成可读的，
    否则系统通知里是一串 `3de65a1abd...`，等于没说清是哪条失败。
    """
    try:
        from app.core.title_hint import title_hint
        from app.services.notifier import notify_item_failed

        display = title_hint(
            str(item.get("title") or ""),
            str(item.get("raw_text") or ""),
            str(item.get("source_name") or ""),
            "extract_failed",
            # 列名是 `audio_ms`（不是 duration_ms —— 那是输出字段名）
            duration_ms=item.get("audio_ms"),
        )
        notify_item_failed(display or str(item.get("source_url") or ""), reason)
    except Exception:
        logger.warning("失败通知发送失败", exc_info=True)


def _notify_done(item: dict[str, Any], platform_label: str = "") -> None:
    """采集完成的系统通知。

    **自己重查一次 item**：`_mark_raw_ready` 里拿到的 `item` 是转场**之前**
    的快照，title 可能还是哈希、正文还是占位。通知文案要给人看，
    必须用收尾之后的真实标题（`title_hint` 会把哈希换成正文首句）。
    """
    try:
        from app.core.title_hint import title_hint
        from app.services.ingest_service import get_ingest_service
        from app.services.notifier import notify_item_done

        item_id = item.get("id")
        fresh = get_ingest_service().get_item(int(item_id)) if item_id else None
        rec = fresh or item
        display = title_hint(
            str(rec.get("title") or ""),
            str(rec.get("raw_text") or ""),
            str(rec.get("source_name") or ""),
            str(rec.get("status") or ""),
            duration_ms=rec.get("audio_ms"),
        )
        notify_item_done(
            display or str(rec.get("source_url") or ""),
            platform_label or str(rec.get("platform") or ""),
        )
    except Exception:
        logger.warning("完成通知发送失败", exc_info=True)


def _notify_asr_done(title: str) -> None:
    try:
        from app.services.notifier import notify_asr_done

        notify_asr_done(title)
    except Exception:
        logger.warning("ASR 完成通知发送失败", exc_info=True)


def resume_pending_ai(queue: JobQueue) -> int:
    """服务启动时**只续跑被中断的** AI 任务。

    条件：条目已经处于 ai_processing（说明用户/加工区主动发起过），
    且没有在跑的同名 job。

    不再对 extracted（原文就绪）的条目自动补 AI：采集链路的终点就是原文，
    自动补写会让「采集完什么都没点，模型却开始跑」——既违背采集区的定位，
    也会在批量导入后突然打满 CPU。
    """
    from app.core.db import get_db

    db = get_db()
    rows = db.query(
        "SELECT i.id FROM items i "
        "WHERE i.status = 'ai_processing' "
        "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.item_id = i.id "
        "AND j.kind = 'ai' AND j.state IN ('pending','running'))"
    )
    count = 0
    for row in rows:
        item_id = int(row["id"])
        try:
            queue.enqueue(item_id, "ai", priority=6)
            count += 1
        except Exception:  # noqa: BLE001
            continue
    return count


def register_workers(queue: JobQueue) -> None:
    """注册所有 job handler。"""
    queue.register("extract", handle_extract)
    queue.register("asr", handle_asr)
    # v71m：「保留音频」只归档 mp3，不转写（与 asr 彻底解耦）
    queue.register("audio", handle_audio)
    queue.register("ocr", handle_ocr)
    queue.register("ai", handle_ai)
    queue.register("layout", handle_layout)
    queue.register("suggest", handle_suggest)
    queue.register("embed", handle_embed)
    queue.register("reindex", handle_reindex)
    queue.register("scan", handle_scan)
    queue.register("rebuild_embeddings", handle_rebuild_embeddings)
