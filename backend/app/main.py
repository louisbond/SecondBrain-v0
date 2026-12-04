"""FastAPI 应用入口。

对齐 v0.5.0 §3.1：
- 桌面常驻服务（本机，不上外网），端口 7688，被占自动顺延并在 UI 顶部提示实际端口；
- LAN 开关默认关闭；开启时强制 token 校验（hmac.compare_digest 比对）；
- 静态页壳可无 token 加载，API 必须 token；
- 开机自启（任务计划程序，托盘图标 P10）。
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import APP_VERSION, get_config, mask_secret, store
from app.core.db import get_db
from app.core.frontend_path import find_frontend_dist
from app.core.runtime_state import effective_port, get_runtime, restart_required
from app.core.tls import enable_system_trust_store
from app.core.tokenizer import jieba_error, search_mode
from app.workers.queue import QueueFull


class _CachedStaticFiles(StaticFiles):
    """给带 hash 的静态资源加长缓存（文件名变了就等于内容变了）。"""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


def _is_api(path: str) -> bool:
    """是否属于 API 命名空间。

    注意入参形态：SPA 兜底是 `@app.get("/{full_path:path}")`，拿到的
    `full_path` **没有前导斜杠**（"api/stats/nope"）。以前这里判
    `startswith("/api")`，永远为 False —— 于是所有拼错的 /api 路径都
    落进 SPA 兜底，返回 200 + index.html 的 HTML。前端拿 HTML 去
    JSON.parse，报的是「Unexpected token <」，而不是一个清楚的 404。
    """
    normalized = path.lstrip("/")
    return normalized == "api" or normalized.startswith("api/")


def _is_loopback(host: str) -> bool:
    """请求是否来自本机。LAN token 是防「别人连进来」的，不该把本机窗口也锁在外面。

    FastAPI TestClient 的 client.host 是 "testclient"，属于进程内调用，
    不是外部设备，按回环豁免。
    v73：删掉原来靠测试环境变量短路的后门 ——
    任何能设该变量的进程都绕过 token 校验，生产代码不该认测试环境变量。
    """
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def _boot_scan() -> None:
    """启动后台增量刷新索引（模块级，避免遮蔽 lifespan 内的同名 import）。

    用户要求「每周回顾和看板的模块内容在登入软件时自动更新」：
    md 是真相源，SQLite 只是索引；外部编辑器改过文件后索引不会自己动，
    所以每次启动都补一次增量扫描。
    """
    import time as _time

    _time.sleep(3)
    try:
        from app.services.index_service import get_index_service

        # v69d：**必须 include_tool_dirs=True**。
        #
        # 踩过的坑：`TOOL_DIRS` 包含 01_Inbox / 02_Processed / 03_Notes，
        # 而 scan_vault 默认排除它们。可这三层正是**软件自己写出来的 md**
        # （A 层原素材、B 层提炼稿、C 层原创笔记）——
        # 结果启动后索引里一篇自家笔记都没有：搜不到、图谱里没有、
        # 双链解析失效。用户口径是「软件中创建的 md 也要和 Obsidian 笔记
        # 一样能被关键词/双链/标签/分区检索」，所以这里必须扫全库。
        r = get_index_service().scan_vault(include_tool_dirs=True)
        _boot_logger.info("启动自动刷新索引：%s 篇（看板已同步）", r.indexed)
    except Exception as exc:  # noqa: BLE001
        _boot_logger.warning("启动自动刷新失败（不影响使用）：%s", exc)


def _boot_check_frontend() -> None:
    """启动自检：前端产物里有没有"没人引用的旧 chunk"（v71q）。

    ## 为什么要每次启动都查

    台账 P16 复发过 4 次，每次现象都是"某页加载旧代码 / 你说改了没效果"。
    根因是运行目录里同时躺了新老两套 `assets/*.js`，WebView2 命中旧的。

    `deploy_dist.py` 部署时会清 `assets/`，正常路径不会积累。
    但手工拷贝、构建中断、换机器还原都可能留下残留 ——
    而这类问题**没有任何外部症状**，只有用户觉得"改了没生效"。

    启动时花几毫秒扫一遍（38 个文件、纯字符串查找），发现就写 WARNING。
    代价极低，收益是把"沉默的旧代码"变成日志里的一句话。

    ## 为什么只警告不自动删

    删错一个正在被动态 import 的 chunk 会导致页面白屏 ——
    比"留着一个没用的文件"严重得多。报告出来让人决定。
    """
    import time as _time

    # 等 8 秒：让前端的首屏资源先加载完，别和启动抢 IO
    _time.sleep(8)
    # 统一用 logger（不是 print）：打包版 print 只进 console.log，
    # 而用户/排查时看的是 app.log。正常与异常走同一个出口，
    # 才不会出现"正常时看不到、出问题时才冒出来"的分裂。
    import logging as _logging

    _log = _logging.getLogger("sb.app")
    try:
        from app.core.frontend_path import check_frontend_assets

        snap = check_frontend_assets()
        if snap["dist"] is None:
            # 没构建前端（API-only 模式）是合法状态，不算问题
            return
        if snap["orphans"]:
            _log.warning(
                "前端产物里有 %s 个没人引用的 chunk：%s —— "
                "它们不会被加载，但会占空间；如果怀疑「改了没生效」，"
                "先重新 npm run build 再部署（详见 docs/issues/08）",
                len(snap["orphans"]),
                ", ".join(snap["orphans"][:6]),
            )
        else:
            _log.info("前端产物自检通过（无孤儿 chunk）")
    except Exception as exc:  # noqa: BLE001 - 自检失败不该影响启动
        _log.warning("前端产物自检失败（不影响使用）：%s", exc)


async def lifespan(app: FastAPI):
    """服务启停：初始化 DB、启动任务队列、注册 worker。"""
    # 必须在任何 HTTP 客户端之前：让 TLS 校验走系统证书存储，
    # 否则交叉签名证书链（如火山方舟）会被 certifi 判为"找不到本地签发者"。
    enable_system_trust_store()

    cfg = get_config()
    # v58：首次运行在库里建齐 A/B/C/D 四层目录，并把新建项写进日志
    _created = cfg.vault.ensure()
    if _created:
        logging.getLogger("sb.app").info(
            "vault 首次运行补建目录：%s（库：%s）", ", ".join(_created), cfg.vault.path
        )
    db = get_db()

    # v58（双系统）：配置里存着另一系统的盘符（D:）时，自动换到本系统
    # 实际存在的盘（E:）并写回配置 —— vault / 嵌入模型目录 / 转写模型目录。
    # 只认"当前不存在 + 其它盘符有唯一同构路径"，绝不猜、绝不创建目录。
    try:
        from app.core.config import repair_drive_paths

        if repair_drive_paths():
            cfg = get_config()  # store.reload() 后重取，后续全用修正后的路径
    except Exception as exc:  # noqa: BLE001 - 修正失败不该阻止启动
        logging.getLogger("sb.app").warning("双系统路径自动修正失败：%s", exc)

    # v58：老的单接口配置（ai.openai_compat + ark_api_key）自动迁成档案。
    # 幂等；失败只 warning，绝不阻止启动（配置目录可能不可写）。
    try:
        from app.core.ai_profiles import ensure_legacy_migrated

        ensure_legacy_migrated()
    except Exception as exc:  # noqa: BLE001 - 迁移是便利功能，不是启动前提
        logging.getLogger("sb.app").warning(
            "老接口配置迁移失败（可在「接口设置」手工添加）：%s", exc
        )

    # 提取链走本地时启动即拉起（后台线程，不拖慢启动）。
    # v58：原来判全局 cfg.ai.provider，但去掉顶部 provider 页签后，
    # 本地开关写在 provider_extract —— 必须按链路解析。
    from app.core.config import resolve_chain_provider

    if resolve_chain_provider(cfg, "extract") == "ollama" and cfg.ai.auto_start_ollama:
        from app.services.ollama_service import ensure_running_async

        ensure_running_async(cfg.ai.ollama.base_url)

    from app.workers.pipeline import register_workers
    from app.workers.queue import get_queue
    from app.workers.scheduler import get_scheduler

    queue = get_queue()
    register_workers(queue)
    queue.start()

    # 续跑未完成的 AI 任务（重启后自动把"原文就绪"的素材送进待核准）
    try:
        from app.workers.pipeline import resume_pending_ai

        resumed = resume_pending_ai(queue)
        if resumed:
            _boot_logger.info("续跑 %s 条未完成的 AI 任务", resumed)
    except Exception as exc:  # noqa: BLE001
        _boot_logger.warning("续跑失败（不影响启动）：%s", exc)

    scheduler = get_scheduler()
    scheduler.start()

    # 安全/体验（2026-11-07）：索引为空时自动建一次。
    # md 是真相源，重建幂等；否则首次运行或换了 vault 之后全文搜索全空，
    # 用户只会看到"搜不到任何东西"，以为搜索功能坏了。
    try:
        from app.services.index_service import get_index_service

        index_svc = get_index_service()
        if not index_svc.db.scalar("SELECT COUNT(*) FROM notes"):
            # 同上：必须扫工具目录，否则软件自己写的 A/B/C 三层 md 进不了索引
            _scan = index_svc.scan_vault(include_tool_dirs=True)
            _boot_logger.info("空索引，已自动扫描 vault：%s 篇", _scan.indexed)
    except Exception as exc:  # noqa: BLE001
        _boot_logger.warning("自动扫描失败（不影响启动）：%s", exc)

    # v46：**登录即刷新**（用户要求）。
    # 看板四层与每周回顾读的是 SQLite 索引，而 md 是真相源 ——
    # 用户在 Obsidian / 资源管理器里改了文件，索引不会自己更新，
    # 于是看板显示的还是昨天的数字。
    # 启动 3 秒后跑一次**增量**扫描（按 mtime 跳过未变文件，大库也很快），
    # 不阻塞启动。
    #
    # 注意：`_boot_scan` 定义在**模块级**（文件下方），不在本函数里。
    # 若在这里定义并在内部 `from ... import get_index_service`，
    # 这个名字会变成整个 lifespan 的局部变量，本函数上面那次
    # 空索引扫描就会 UnboundLocalError —— exe 直接起不来（v34 踩过）。
    try:
        import threading as _threading

        _threading.Thread(target=_boot_scan, daemon=True).start()
        # v71q：前端产物自检（孤儿 chunk）。与索引刷新并行，
        # 互不依赖；失败只打印，不影响启动。
        _threading.Thread(target=_boot_check_frontend, daemon=True).start()
    except Exception as exc:  # noqa: BLE001
        _boot_logger.error("启动刷新线程未启动：%s", exc)

    app.state.db = db
    app.state.queue = queue
    app.state.scheduler = scheduler

    # AI 降级 toast 钩子（§6.1：自动降级时通知用户）
    try:
        # 注意：`get_config` 已在**模块顶部**导入（第 25 行）。
        # 这里绝对不能再写 `from app.core.config import get_config` ——
        # 函数内任何位置的 import 都会让这个名字变成**整个函数的局部变量**，
        # 于是本函数开头 `cfg = get_config()` 那一行会抛
        # UnboundLocalError: cannot access local variable 'get_config'
        # （v34 踩过：exe 启动直接失败，服务起不来）。
        from app.providers.ai_providers import get_router
        from app.services.notifier import notify_fallback

        # 也不能用 router.current_name —— `_trigger_fallback()` 会先把
        # `_current` 改成 ollama 再回调，那时读到的是备链名，
        # 提示会变成"ollama 失败，已降级到 ollama"。用配置里的主链名。
        get_router().set_fallback_listener(
            lambda reason: notify_fallback(get_config().ai.provider, reason)
        )
    except Exception:
        logging.getLogger("sb").exception("注册 AI 降级通知监听器失败")

    try:
        yield
    finally:
        scheduler.stop()
        queue.stop()


# /docs、/redoc、/openapi.json 默认关闭：这三个是给开发者用的，
# 对普通用户只是信息暴露面（局域网内可枚举全部接口路径）。
# 需要调试时：set SECOND_BRAIN_DEV_DOCS=1 再启动。
_DEV_DOCS = os.environ.get("SECOND_BRAIN_DEV_DOCS") == "1"

app = FastAPI(
    title="SecondBrain",
    version=APP_VERSION,
    description="自用优先的个人知识库：采集 → 提炼 → 创作 → 运维",
    lifespan=lifespan,
    docs_url="/docs" if _DEV_DOCS else None,
    redoc_url="/redoc" if _DEV_DOCS else None,
    openapi_url="/openapi.json" if _DEV_DOCS else None,
)

# 安全整改（2026-11-07）：原先 allow_origins=["*"] 允许**任意网页**跨域读取
# /api/*（笔记原文、音频、/api/settings 里的分享链接），且浏览器发起的请求源就是
# 127.0.0.1，lan_token_guard 的 loopback 豁免等于不设防。
# 本应用前后端同源同端口，不存在合法的跨源调用 —— 连读都不该给。
# 这里直接拒绝带异源 Origin 的请求（CORS 只阻止"读"，这层连"发"都拒）。


@app.middleware("http")
async def cross_origin_guard(request: Request, call_next):
    """拒绝一切跨源请求：浏览器跨域 fetch/表单必带 Origin，同源请求不带。"""
    origin = (request.headers.get("origin") or "").strip().lower()
    if origin:
        host = (request.headers.get("host") or "").strip().lower()
        if not host or origin not in (f"http://{host}", f"https://{host}"):
            return JSONResponse(
                status_code=403,
                content={"detail": "cross-origin request blocked"},
            )
    return await call_next(request)


@app.middleware("http")
async def host_guard(request: Request, call_next):
    """只接受本机/局域网 IP 的 Host，阻断 DNS rebinding（Host: evil.com）。"""
    host = (request.headers.get("host") or "").split(":")[0].strip().lower()
    cfg = get_config()
    from app.core.runtime_state import get_runtime

    allowed = {"", "127.0.0.1", "localhost", "::1"}
    # v72b：认运行时绑定，不认配置开关。端口/绑定顺延或残留时，
    # 配置说 allow_lan=false 但实例仍绑 0.0.0.0 —— 这里若直接 400，
    # 用户连「去设置页开启 LAN」的提示都看不到，只看到 invalid host header。
    # 放行 host 后由 lan_token_guard 给出真实原因码。
    bound_host = str(get_runtime().get("host") or cfg.web.host)
    if cfg.web.allow_lan or bound_host in ("0.0.0.0", "::"):
        from app.core.network import lan_ips

        # v72：多网卡 / VPN 时手机可能在非默认路由那张网上，全部放行
        for item in lan_ips():
            if item.get("ip"):
                allowed.add(str(item["ip"]).lower())
    if host not in allowed:
        return JSONResponse(status_code=400, content={"detail": "invalid host header"})
    return await call_next(request)


def _lan_auth_reason(
    allow_lan: bool, token: str, provided: str
) -> tuple[str, int, str] | None:
    """非回环 API 请求的鉴权结论；None = 放行。

    v72b：错误必须**说真话**。上一版把三种完全不同的情况写成同一句
    假话（无论 LAN 开关如何都说已开启），用户照着提示排查一路走错。
    这里按真实原因分三态，前端才能给出能照做的指引。

    安全底线不变：LAN 开启且非回环时必须校验 token，绝不裸奔。
    """
    if not allow_lan:
        return (
            "lan_disabled",
            403,
            "局域网访问未开启。请到 设置 → 常规设置 → 网络 打开「允许局域网访问」，"
            "点「立即重启」后用手机重试。",
        )
    if not token:
        return (
            "token_missing",
            403,
            "局域网已开启但访问口令还没有生成。请在电脑上重新点一次"
            "「复制带 token 的手机链接」。",
        )
    if not hmac.compare_digest(provided, token):
        return (
            "token_invalid",
            401,
            "口令不正确或已过期。请重新复制电脑上「带 token 的手机链接」，"
            "整条粘贴到下面的输入框。",
        )
    return None


@app.middleware("http")
async def lan_token_guard(request: Request, call_next):
    """跨设备的 API 请求必须带 token（静态页壳可无 token 加载）。

    v0.7.5：本机回环请求豁免。否则开启 LAN 后，桌面窗口打开的
    `http://127.0.0.1:7688` 没带 token，所有 /api 全 401 —— 手机还没连上，
    本机先白屏了。token 的用途是防别人连进来，不是给自己上锁。
    """
    cfg = get_config()
    if (
        _is_api(request.url.path)
        and not _is_loopback(request.client.host if request.client else "")
    ):
        provided = (
            request.headers.get("x-sb-token")
            or request.query_params.get("token")
            or request.cookies.get("sb_token")
            or ""
        )
        reason = _lan_auth_reason(bool(cfg.web.allow_lan), str(cfg.web.token or ""), provided)
        if reason:
            code, status, detail = reason
            return JSONResponse(
                status_code=status,
                content={"detail": detail, "code": code},
            )
    return await call_next(request)


_boot_logger = logging.getLogger("sb.app")
_access_logger = logging.getLogger("sb.access")


# v73：4xx 的 detail 可能回显 token / API Key / Cookie（鉴权与参数校验错误
# 常见这种写法）。原样写进日志会把密钥落盘，所以记日志前先遮一遍。
# 放在 access_log 之外：test_v72c_upload_diagnosis.py 用固定窗口切函数体。
_SECRET_IN_DETAIL = re.compile(
    r"(?i)\b(token|api[_-]?key|secret|password|authorization|cookie)\b"
    r"(\s*[:=]\s*)([\"']?)([^\s\"',;&}]+)"
)
_BEARER_IN_DETAIL = re.compile(r"(?i)\bBearer\s+([A-Za-z0-9._~+/=-]+)")


def _redact_detail(detail: str) -> str:
    """遮掉 detail 里的密钥类值；普通文案（中文错误提示）原样保留。"""
    # Bearer 必须先遮：否则 authorization 规则会把 "Bearer" 当值遮掉，
    # 真正的 token 反而留下。
    out = _BEARER_IN_DETAIL.sub(lambda m: f"Bearer {mask_secret(m.group(1))}", detail)
    return _SECRET_IN_DETAIL.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{mask_secret(m.group(4))}",
        out,
    )


@app.middleware("http")
async def access_log(request: Request, call_next):
    """把请求写进日志（方法 / 路径 / 状态 / 耗时）。

    uvicorn 自带的 access log 在桌面模式（console=False）下会整个丢掉 ——
    它把 handler 挂在 stderr 上，而窗口程序没有控制台。结果出问题时
    日志里只有「启动」和「退出」两行，用户说"卡"也只能靠猜。
    这里自己记，慢请求标 WARNING，静态资源只在超时时记。
    """
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        _access_logger.exception(
            "%s %s 未捕获异常", request.method, request.url.path
        )
        raise
    cost_ms = (time.perf_counter() - started) * 1000
    is_api = request.url.path.startswith("/api/")
    if is_api:
        # API 一律禁缓存。WebView2 会对没有缓存头的 GET 做启发式缓存，
        # 于是出现"界面显示旧数据、后端日志里完全没有这次请求"的现象 ——
        # 排查时会误判成后端卡死。
        response.headers["Cache-Control"] = "no-store"
    if is_api or cost_ms > 1000:
        level = logging.WARNING if cost_ms > 1000 else logging.INFO
        # v72c：4xx 必须把响应体记下来。手机上传大文件失败时只看到 400，
        # 而真正原因（multipart 解析 / filename 丢后缀 / host 头）在 detail 里。
        # 只改异常处理器会漏掉框架层 400，所以放在这个统一的中间件里。
        detail = ""
        if is_api and 400 <= response.status_code < 500 and hasattr(response, "body_iterator"):
            try:
                raw = b""
                async for chunk in response.body_iterator:
                    raw += chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8", "replace")
                # 日志只取前 500 字；响应体必须原样还给客户端，不能截。
                detail = _redact_detail(raw[:500].decode("utf-8", "replace"))
                headers = dict(response.headers)
                response = Response(
                    content=raw,
                    status_code=response.status_code,
                    headers=headers,
                    media_type=response.media_type,
                    background=response.background,
                )
            except Exception:  # noqa: BLE001 — 日志绝不能把请求搞挂
                detail = "(读取响应体失败)"
        _access_logger.log(
            level,
            "%s %s -> %s (%.1fms)%s",
            request.method,
            request.url.path,
            response.status_code,
            cost_ms,
            f" detail={detail}" if detail else "",
        )
    return response


@app.exception_handler(QueueFull)
async def _queue_full_handler(_request: Request, exc: QueueFull) -> JSONResponse:
    """队列满 → 429，而不是 500。

    批次 4：上传/提交接口在 `enqueue` 时可能抛 `QueueFull`（待处理素材
    达到上限）。不接住的话前端看到的是 `Internal Server Error`，
    既不知道原因、也不知道该等多久 —— 用户只会觉得"软件坏了"。

    429 + 中文 detail + 结构化字段（depth/limit）让前端能直接弹提示，
    也能在批量导入时算出"还有几个没进去"。
    """
    return JSONResponse(
        status_code=429,
        content={
            "detail": str(exc),
            "queue_full": True,
            "depth": exc.depth,
            "limit": exc.limit,
        },
    )


@app.get("/api/health")
async def health() -> dict[str, Any]:
    """健康检查（设置页 / 启动自检 / 前端轮询用）。

    v39：`ok` 改成**真实反映状态**，不再恒为 true。
    以前数据库坏了、vault 目录被删了，它照样说"健康"。

    这里只跑**关键项**（轻量）：前端每 20 秒轮询一次，
    碰 ASR/磁盘/Provider 会拖慢每次轮询 —— 全套检查在
    `/api/workbench/diagnose`（用户手动触发）。
    两边共用 `app/services/diagnostics.py`，不会各说各话。
    """
    from app.core.network import lan_ip, lan_ips
    from app.services.diagnostics import collect_critical_checks, summarize

    cfg = get_config()
    db = get_db()
    ip = lan_ip()
    mode = search_mode()
    # v71b：**必须丢线程池**。
    #
    # `collect_critical_checks()` 里是 `Path.exists()`（文件系统）和
    # `SELECT COUNT(*)`（SQLite）。它俩都是**同步阻塞**调用，而这个路由
    # 是 `async def` —— 直接在事件循环里跑，一旦磁盘忙或库被别的进程
    # 锁住，**健康检查自己就会卡住**，于是前端看到"服务无响应"。
    #
    # 实测证据（2026-11-27 22:30:55，同一毫秒内三条）：
    #   GET /api/health -> 200 (4021.1ms)
    #   GET /api/health -> 200 (4022.3ms)
    #   GET /api/health -> 200 (   5.8ms)   ← 另一个实例抢到锁，瞬间返回
    # 两条 4 秒卡在 SQLite 的 busy_timeout(5000ms) 上，第三条没等锁。
    #
    # 这与上传端点里 `archive()` 是同一类错误（见 api/routes/items.py）。
    checks = await asyncio.to_thread(collect_critical_checks)
    state = summarize(checks)
    payload: dict[str, Any] = {
        "ok": state["ok"],
        "checks": checks,
        "app": "SecondBrain",
        "version": APP_VERSION,
        "port": effective_port(),
        "config_port": cfg.web.port,
        "host": get_runtime().get("host") or cfg.web.host,
        "allow_lan": cfg.web.allow_lan,
        "restart_required": restart_required(),
        "lan_ip": ip,
        "lan_ips": lan_ips(),
        "lan_url": f"http://{ip}:{effective_port()}" if ip else "",
        "vault": str(cfg.vault.path),
        "search_mode": mode,
        "search_mode_warning": (
            f"jieba 不可用，已降级为 bigram 分词：{jieba_error()}"
            if mode == "bigram"
            else None
        ),
        "db_items": db.scalar("SELECT COUNT(*) FROM items") or 0,
        "db_notes": db.scalar("SELECT COUNT(*) FROM notes") or 0,
        # v58 / T1.7：迁移失败后写操作被暂停 —— 前端顶栏要显示红色横幅，
        # 否则用户只会看到"什么操作都写不进去"却不知道原因。
        "write_blocked": str(getattr(db, "_migration_error", "") or ""),
    }
    return payload


def find_free_port(host: str, start_port: int, attempts: int = 20) -> int:
    """端口占用自动顺延（§3.1：7688 → 7689 → …）。"""
    for offset in range(attempts):
        port = start_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    return start_port


def mount_frontend(app_instance: FastAPI) -> None:
    """挂载前端静态资源（SPA fallback 到 index.html）。

    幂等：重复调用不会重复注册路由。
    """
    if getattr(app_instance.state, "_sb_frontend_mounted", False):
        return

    dist = find_frontend_dist()
    if dist is None:

        @app_instance.get("/")
        async def root_no_frontend() -> dict[str, Any]:
            return {
                "message": "SecondBrain 后端已启动，前端尚未构建",
                "hint": "cd frontend && npm install && npm run build",
                "api_docs": "/docs",
            }

        app_instance.state._sb_frontend_mounted = True
        return

    assets_dir = os.path.join(dist, "assets")
    if os.path.isdir(assets_dir):
        app_instance.mount(
            "/assets",
            _CachedStaticFiles(directory=assets_dir),
            name="assets",
        )

    @app_instance.get("/")
    async def root() -> FileResponse:
        # index.html 必须 no-store：资源文件名带 hash，浏览器若缓存了旧 index.html，
        # 会去请求已被 vite 清理掉的旧 JS → 404 → 整个前端起不来（表现为"按钮全废"）。
        return FileResponse(
            os.path.join(dist, "index.html"),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app_instance.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> FileResponse:
        """SPA fallback：非 API 路径一律返回 index.html。

        **路径必须锁在 dist 内**：原来的
        `os.path.join(dist, full_path)` 在 Windows 上遇到绝对路径
        （如 `D:/.../config/secrets.json`）会**直接丢弃 dist**，
        `..` 也没有校验 —— 任何未鉴权的静态请求都能读到任意文件
        （包括全部密钥）。现在一律 resolve() 后校验在 dist 内。
        """
        if _is_api(full_path):
            raise HTTPException(status_code=404, detail="Not Found")
        try:
            dist_root = Path(dist).resolve()
            rel = Path(full_path)
            # 绝对路径直接拒绝（Windows 下 "D:/x" 会被 is_absolute 识别）
            is_safe = not rel.is_absolute() and ".." not in rel.parts
            if is_safe:
                candidate = (dist_root / rel).resolve()
                is_safe = candidate.is_relative_to(dist_root)
            if is_safe and candidate.is_file():
                return FileResponse(candidate)
        except (OSError, ValueError):
            pass
        return FileResponse(
            os.path.join(dist, "index.html"),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    app_instance.state._sb_frontend_mounted = True


# 路由注册顺序很重要：
#   1. /api/* 具体路由
#   2. 前端 SPA catch-all（放最后，否则会吞掉 API 路由）
from app.api import register_routes  # noqa: E402

register_routes(app)
mount_frontend(app)


def run() -> None:
    """开发/生产启动入口。"""
    # LAN 模式必须有令牌：原来 token 为空时鉴权中间件整个被短路，
    # 等于全部 API 裸奔。缺就自动生成一个（设置页的分享链接会带上它）。
    try:
        from app.core.config import ensure_web_token

        if get_config().web.allow_lan and not get_config().web.token:
            ensure_web_token()
            store.reload()
            logging.getLogger("sb").info(
                "LAN 模式已开启但未配置 web_token，已自动生成并保存到 secrets.json"
            )
    except Exception:
        # v73：自动生成失败必须留痕。原来静默吞掉，手机端只看到 token_missing，
        # 服务端无日志，用户反复重启都不知道为什么 LAN 模式连不上。
        logging.getLogger("sb").exception("LAN 模式自动生成 web_token 失败")
    import uvicorn

    cfg = get_config()
    host = "0.0.0.0" if cfg.web.allow_lan else cfg.web.host
    port = find_free_port(host, cfg.web.port)
    from app.core.runtime_state import set_runtime

    set_runtime(
        port=port,
        config_port=cfg.web.port,
        host=host,
        mode="uvicorn",
        launch_argv=list(sys.argv),
    )
    if port != cfg.web.port:
        _boot_logger.warning("端口 %s 被占用，已顺延到 %s", cfg.web.port, port)
    # log_config=None：沿用 setup_logging() 装好的 root 文件 handler。
    # 否则 uvicorn 会把 access 日志挂到自己的 stderr StreamHandler 上，
    # 而桌面模式（console=False）根本没有控制台 —— 整段访问日志直接消失，
    # 出问题时只能看到启动和退出两行，排查全靠猜。
    # v73：uvicorn.access 记完整 URL（含 ?token=），口令会落盘 ——
    # 提到 WARNING 关掉；上面的 access_log 中间件仍记方法/路径/状态/耗时。
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    uvicorn.run(app, host=host, port=port, log_level="info", log_config=None)


if __name__ == "__main__":
    run()
