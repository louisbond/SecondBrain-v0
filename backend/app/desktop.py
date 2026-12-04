"""桌面模式：内嵌窗口 + 链式启动 + 关窗即退。

启动链：
    配置 → 数据库迁移 → 后端（后台线程）→ 前端挂载 → 内嵌窗口打开
关闭链：
    窗口关闭 → 前端关窗钩子 / 窗口 closed 事件 → 后端优雅退出 → 进程结束

无小黑窗（PyInstaller console=False）时，日志全部写到 `data/logs/app.log`，
崩溃会弹窗告知日志路径。缓存数据（数据库、索引、音频缓存）**保留**，下次启动沿用。
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

LOG_DIR_NAME = "logs"
LOG_FILE_NAME = "app.log"
CONSOLE_FILE_NAME = "console.log"
STARTUP_FILE_NAME = "startup.txt"

# 实际挂上的日志文件（`/api/settings/log-path` 读它，崩溃弹窗也读它）。
_LOG_PATHS: list[Path] = []


def d_layer_log_dir(cfg: Any = None) -> Path | None:
    """D 层（系统日志层）的日志目录：`<vault>/_reports/logs`（v59）。

    用户 2026-11-20 要求「日志存 d 层」：四层里 A 采集 / B 加工 / C 原创 /
    D 日志，所以运行日志也要在超脑库里能翻到，而不是只躺在 data/logs。
    vault 未配置或路径异常时返回 None（日志照旧写 data/logs，不影响启动）。
    """
    try:
        if cfg is None:
            from app.core.config import get_config

            cfg = get_config()
        vault = getattr(cfg, "vault", None)
        if vault is None:
            return None
        return Path(vault.dir("reports")) / LOG_DIR_NAME
    except Exception:  # noqa: BLE001
        return None


def log_targets(
    data_dir: Path | str | None = None,
    reports_log_dir: Path | str | None = None,
) -> list[Path]:
    """本进程实际在写的日志文件列表（按优先级）。

    三个位置（去重）：
      · `<data>/logs/app.log`
      · `<vault>/_reports/logs/app.log`（D 层，v59）
      · `<程序目录>/logs/app.log`

    不传参数时返回本进程已经挂上的文件（`/api/settings/log-path` 用）。
    """
    if data_dir is None and reports_log_dir is None and _LOG_PATHS:
        return list(_LOG_PATHS)
    dirs: list[Path] = []
    if data_dir:
        dirs.append(Path(data_dir) / LOG_DIR_NAME)
    if reports_log_dir:
        dirs.append(Path(reports_log_dir))
    try:
        from app.core.config import PROJECT_ROOT

        dirs.append(Path(PROJECT_ROOT) / LOG_DIR_NAME)
    except Exception:  # noqa: BLE001
        pass
    seen: list[Path] = []
    for d in dirs:
        f = d / LOG_FILE_NAME
        key = str(f).lower()
        if any(str(x).lower() == key for x in seen):
            continue
        seen.append(f)
    return seen


class _Tee:
    """把 print/stdout 同时写到控制台与日志文件。

    PyInstaller `console=False` 时 sys.stdout 是 None，uvicorn 的启动横幅、
    我们自己的 print 会全部丢掉 —— 用户"看不到任何日志"就是这个原因之一。
    """

    def __init__(self, stream, handle):
        self._stream = stream
        self._handle = handle

    def write(self, data):
        try:
            self._handle.write(data)
            self._handle.flush()
        except Exception:  # noqa: BLE001
            pass
        if self._stream is not None:
            try:
                self._stream.write(data)
            except Exception:  # noqa: BLE001
                pass
        return len(data) if data else 0

    def flush(self):
        for obj in (self._handle, self._stream):
            try:
                if obj is not None:
                    obj.flush()
            except Exception:  # noqa: BLE001
                pass


def _console_handlers(log_dir: Path) -> None:
    """把 stdout/stderr 也落 `logs/console.log`（幂等）。"""
    if getattr(sys, "_sb_console_captured", False):
        return
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = open(log_dir / CONSOLE_FILE_NAME, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = _Tee(sys.stdout, fh)
        sys.stderr = _Tee(sys.stderr, fh)
        sys._sb_console_captured = True  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


def setup_logging(data_dir: Path, reports_log_dir: Path | str | None = None) -> Path | None:
    """把日志写到 `data/logs/app.log`，并额外写程序目录与 vault D 层。

    用户 2026-11-20 反馈「软件运行竟然没产生日志」—— 根因是只有一份日志、
    而且路径随 `storage.data_dir` 变化（空值时会落到 `~/.secondbrain/data`），
    用户根本不知道去哪找。现在：
      · `data/logs/app.log`（主日志，滚动）
      · `<vault>/_reports/logs/app.log`（D 层，在超脑库里直接能翻到）
      · `<程序目录>/logs/app.log`（同一份副本，双击安装目录就能看到）
      · `logs/console.log`（吞掉 stdout/stderr，打包版也能看到启动横幅）
      · `logs/startup.txt`（每次启动一行环境快照，排查"哪次启动失败"最有用）
    """
    global _LOG_PATHS
    try:
        log_dir = Path(data_dir) / LOG_DIR_NAME
        log_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        try:
            fallback = Path.cwd() / LOG_DIR_NAME
            fallback.mkdir(parents=True, exist_ok=True)
            (fallback / CONSOLE_FILE_NAME).open("a", encoding="utf-8").write(
                f"!!! 日志目录创建失败：{exc}\n"
            )
            log_dir = fallback
        except Exception:  # noqa: BLE001
            return None

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore", "urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    targets = log_targets(data_dir, reports_log_dir)
    # 主日志与副本都挂（同一文件只挂一次）
    resolved = {str(x.resolve()).lower() for x in targets}
    main_path = log_dir / LOG_FILE_NAME
    if str(main_path.resolve()).lower() not in resolved:
        targets.insert(0, main_path)

    _LOG_PATHS = []
    existing = {}
    for h in list(root.handlers):
        if isinstance(h, logging.handlers.RotatingFileHandler):
            existing[str(Path(getattr(h, "baseFilename", "")).resolve()).lower()] = h

    for path in targets:
        key = str(path.resolve()).lower()
        if key in existing:
            _LOG_PATHS.append(path)
            continue
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(
                path, maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8"
            )
            handler.setFormatter(fmt)
            root.addHandler(handler)
            _LOG_PATHS.append(path)
        except Exception as exc:  # noqa: BLE001
            try:
                (log_dir / "setup-error.txt").open("a", encoding="utf-8").write(
                    f"{datetime.now().isoformat()} 无法写入 {path}: {exc}\n"
                )
            except Exception:  # noqa: BLE001
                pass

    # uvicorn 自己的日志也进文件
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.INFO)
    # v73：uvicorn.access 记完整 URL（含 ?token=xxx），而 main.py 自己的
    # access_log 中间件只记 path，不记 query。关掉前者避免口令落盘。
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    _console_handlers(log_dir)
    return main_path if _LOG_PATHS else None


def log_startup(cfg: Any = None) -> Path | None:
    """写一行启动环境快照到 `logs/startup.txt`（覆盖式：只看最近一次）。"""
    try:
        try:
            from app.core.config import APP_VERSION

            version = APP_VERSION
        except Exception:  # noqa: BLE001
            version = ""
        info = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "version": version,
            "frozen": bool(getattr(sys, "frozen", False)),
            "exe": sys.executable,
            "cwd": str(Path.cwd()),
            "python": sys.version.split()[0],
        }
        if cfg is not None:
            try:
                from app.core.config import active_config_path

                info["config"] = str(active_config_path())
            except Exception:  # noqa: BLE001
                info["config"] = str(getattr(cfg, "config_path", "") or "")
            info["data_dir"] = str(getattr(cfg, "data_dir", "") or "")
            info["vault"] = str(getattr(getattr(cfg, "vault", None), "path", "") or "")
            info["db"] = str(getattr(cfg, "db_path", "") or "")
            info["port"] = getattr(getattr(cfg, "web", None), "port", "")
        log_dir = Path(str(info.get("data_dir") or "") or Path.cwd()) / LOG_DIR_NAME
        log_dir.mkdir(parents=True, exist_ok=True)
        target = log_dir / STARTUP_FILE_NAME
        lines = [f"{k}={v}" for k, v in info.items()]
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # 程序目录也放一份，用户打开安装目录就能看到
        try:
            from app.core.config import PROJECT_ROOT

            alt = Path(PROJECT_ROOT) / LOG_DIR_NAME
            if alt.resolve() != log_dir.resolve():
                alt.mkdir(parents=True, exist_ok=True)
                (alt / STARTUP_FILE_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        # D 层（vault/_reports/logs）也放一份：用户要求「日志存 d 层」
        try:
            d_dir = d_layer_log_dir(cfg)
            if d_dir is not None and d_dir.resolve() != log_dir.resolve():
                d_dir.mkdir(parents=True, exist_ok=True)
                (d_dir / STARTUP_FILE_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        return target
    except Exception:  # noqa: BLE001
        return None


def install_crash_handler(log_path: Path | None) -> None:
    """未捕获异常 → 写日志 + 弹窗告知路径（无小黑窗时用户才有线索）。"""

    def _handler(exc_type, exc, tb) -> None:
        import traceback

        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            if log_path:
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write("\n=== 未捕获异常 ===\n" + text)
        except Exception:  # noqa: BLE001
            pass
        try:
            # 用 Windows 原生 MessageBox（比 tkinter 轻，打包时不用带 tkinter）。
            # ctypes.windll 只在 Windows 上存在：非 Windows（CI 的 Linux runner、
            # 未来的跨平台移植）没有它，所以用 getattr 取，取不到就直接跳过弹窗。
            import ctypes

            windll = getattr(ctypes, "windll", None)
            if windll is not None:
                windll.user32.MessageBoxW(
                    None,
                    f"程序遇到未处理的错误，已写入日志：\n\n{log_path}\n\n请把该文件内容反馈给我。",
                    "SecondBrain 出错了",
                    0x10,  # MB_ICONERROR
                )
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = _handler


# ---------------------------------------------------------------- 后端
@dataclass
class BackendHandle:
    """后端句柄：server 用来喊停，thread 用来**等它真收完**。

    为什么不再只返回 `uvicorn.Server`：退出流程要 `join` 那个跑 uvicorn
    的线程，而线程原本是 `start_backend` 的局部变量，外面拿不到 ——
    这正是「关窗口丢进度」的结构性原因（v71l，2026-11-30）。
    """

    server: Any
    thread: threading.Thread


def start_backend(app: Any, host: str, port: int) -> BackendHandle:
    """在后台线程里跑 uvicorn，主线程留给窗口事件循环。"""
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="info",
        access_log=False,
        # 不让 uvicorn 重置 logging 配置（否则 root 上的文件 handler 会被禁用）
        log_config=None,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="sb-backend", daemon=True)
    thread.start()
    # 等端口真正就绪。uvicorn 绑端口失败时线程会立刻退出（[Errno 10048]），
    # 此时别再干等 40 秒 —— 用户只会在很久之后看到一个误导性的崩溃弹窗。
    deadline = time.time() + 30
    while time.time() < deadline:
        if getattr(server, "started", False):
            return BackendHandle(server=server, thread=thread)
        if not thread.is_alive():
            break
        time.sleep(0.2)
    raise RuntimeError(
        f"后端未能就绪：{host}:{port} 可能被其他程序占用，或启动失败（详见 data/logs/app.log）"
    )


def stop_backend(handle: BackendHandle, timeout: float = 5.0) -> bool:
    """请 uvicorn 收尾，并**等它真的收完**。

    返回 True 表示 uvicorn 线程已经退出（lifespan 的 finally 跑完了，
    `queue.stop()` 里的「退回运行中任务」因此生效）；False 表示等到超时，
    调用方需要自己兜底退回。

    ## 为什么必须等（v71l，2026-11-30）

    原实现只有 `server.should_exit = True` 就返回，紧接着 `os._exit(0)`。
    uvicorn 收到 should_exit 后还要跑完 lifespan 的 finally，而 `os._exit`
    **立刻终止整个进程，不跑任何清理** —— 于是 `queue.stop()` →
    `_requeue_running_on_exit()` 永远没机会执行。

    实测证据：15:59:29 正常关窗口退出后，`jobs` 表里 id=44 的 asr 任务
    永久停在 `running`；全量日志里没有一条「退出时把 N 个运行中任务退回队列」。
    用户感受是「转写跑到一半关程序，重开又从零开始烧 CPU」。
    """
    try:
        handle.server.should_exit = True
    except Exception:  # noqa: BLE001
        return False
    handle.thread.join(timeout=timeout)
    return not handle.thread.is_alive()


def requeue_running_jobs(reason: str = "程序退出时中断") -> int | None:
    """直接调一次队列的「退回运行中任务」，不依赖 lifespan 是否跑到。

    幂等：`UPDATE ... WHERE state='running'`，跑两次无害（第二次 0 行）。
    返回退回条数；失败返回 None（关程序时任何异常都不该阻止退出）。
    """
    try:
        from app.core.vault import now_iso
        from app.workers.queue import get_queue

        queue = get_queue()

        def _run(conn: Any) -> int:
            cur = conn.execute(
                "UPDATE jobs SET state='pending', worker_token=NULL, "
                "attempt_started_at=NULL, "
                "attempts=MAX(COALESCE(attempts, 0) - 1, 0), "
                "message=?, updated_at=? "
                "WHERE state='running'",
                (f"{reason}，已退回队列", now_iso()),
            )
            return cur.rowcount

        return int(queue.db.write(_run))
    except Exception:  # noqa: BLE001 - 退出路径不能因它失败
        return None


# ---------------------------------------------------------------- 桌面
def run_desktop(app: Any, host: str, port: int, data_dir: Path, open_browser: bool = False) -> int:
    """启动内嵌窗口；窗口关闭即退出程序。"""
    # 日志已在 run.py 里配置过（所有模式通用），这里只取路径
    log_path = Path(data_dir) / LOG_DIR_NAME / LOG_FILE_NAME
    if not log_path.exists():
        log_path = setup_logging(data_dir, d_layer_log_dir()) or log_path
    install_crash_handler(log_path)
    logger = logging.getLogger("sb.desktop")
    logger.info("SecondBrain 桌面模式启动")

    handle = start_backend(app, host, port)
    server = handle.server
    # 窗口永远用 127.0.0.1：host=0.0.0.0 是**监听地址**（LAN 模式下让别的设备能连），
    # 不是可导航的地址。之前直接拼 http://0.0.0.0:7688 给 WebView2，
    # 开启 LAN 后重启就可能白屏/黑屏 —— 又会被误判成打包坏了。
    url = f"http://127.0.0.1:{port}"
    logger.info("后端就绪：%s（监听 %s）", url, host)

    def _shutdown(*_args) -> None:
        """关窗口 → 让后端收尾 → 退出进程。

        ## 顺序不能反（v71l，2026-11-30）

        老实现只有 `stop_backend(server)` + `os._exit(0)`。`os._exit` 是
        **立刻终止进程、不跑任何 finally/atexit**，而 uvicorn 收到
        `should_exit` 之后才轮到 lifespan 的 finally 去调 `queue.stop()`。
        两条线不等人 —— 于是「把运行中任务退回队列」一次都没执行过。

        现在：
          1. 请 uvicorn 收尾，并**最多等 5 秒**让它跑完 lifespan；
          2. 不管等没等到，都**自己再退回一次**运行中任务（幂等 SQL）；
          3. 才 `os._exit(0)`。
        第 2 步是关键兜底：转写可能正卡在 CPU 推理里，5 秒等不完，
        这时进程被收掉，任务得靠这一步从 `running` 退回 `pending`。
        """
        logger.info("收到退出信号，关闭后端…")
        finished = stop_backend(handle, timeout=5.0)
        if finished:
            logger.info("后端已正常收尾（lifespan 清理已执行）")
        else:
            logger.warning("后端 5 秒内未收尾，走兜底退回队列")

        n = requeue_running_jobs()
        if n is None:
            logger.warning("退出时退回运行中任务失败（不影响退出）")
        elif n:
            logger.info("退出时把 %s 个运行中任务退回队列（重启后会接着跑）", n)
        else:
            logger.info("退出时没有运行中的任务需要退回")

        # **必须显式 flush**（v71p，2026-11-30 上机实测发现）。
        #
        # `RotatingFileHandler` 默认不带 autoflush，缓冲区里的日志在
        # `os._exit(0)` 时会被直接丢掉 —— 上面那几条 logger.info 一条都不会落盘。
        # 实测证据：18:29 关窗口后 app.log 停在 18:29:14 的最后一条请求，
        # 退出相关的三行日志**全都不见了**，于是无法确认退出流程到底跑了没。
        #
        # 这类"代码是对的但日志丢了"最坑：你以为是逻辑没执行，
        # 实际执行了只是没留下任何痕迹，白查一轮。
        for _h in logging.getLogger().handlers + logger.handlers:
            try:
                _h.flush()
            except Exception:  # noqa: BLE001
                pass

        os._exit(0)

    try:
        import webview
    except Exception as exc:  # noqa: BLE001
        logger.error("pywebview 不可用，回退到系统浏览器：%s", exc)
        if open_browser:
            webbrowser.open(url)
        print(f"[SecondBrain] 未装内嵌窗口组件，已用浏览器打开 {url}")
        try:
            while not getattr(server, "should_exit", False):
                time.sleep(0.5)
        except KeyboardInterrupt:
            _shutdown()
        return 0

    # v47：消除「启动闪白」。
    #
    # 闪白有三个来源，各治一处：
    #   ① WebView2 容器在页面首帧渲染前是系统默认白底 —— 由
    #      `background_color` 决定（pywebview 会把它刷到容器上）；
    #   ② 页面 CSS 变量要等 JS 执行才生效 —— 由 index.html 的内联脚本治；
    #   ③ **窗体先 Show()、WebView2 后初始化**（v67）—— 前两条治的都是
    #      「已经渲染了但颜色不对」，而用户看到的「空白页闪一下」是
    #      「还没有东西可渲染」：`BrowserForm` 在自己 `Show()` 时
    #      `EnsureCoreWebView2Async()` 尚未完成，WinForms 控件先自己画一块底。
    #      `DefaultBackgroundColor` 也只在 CoreWebView2 初始化**完成之后**才生效。
    #
    # 所以 ③ 的修法是**先隐藏建窗，等首帧真的画出来了再显示**：
    #   hidden=True → 等 events.loaded（pywebview 在导航完成、注入 JS 后才置位）
    #   → window.show()。另留一个超时兜底，网络/资源异常时不会变成"启动没反应"。
    #
    # 背景色用**当前主题的底色**：主题存在浏览器 localStorage 里，Python 侧读不到；
    # 默认深色，先按深色兜底最常见的情况，浅色用户会看到深→浅的一次跳变
    # （远好于白闪）。
    # v70y（用户 2026-11-24）：「软件打开要以 80% 的尺寸居中」。
    #
    # ## 先修一个之前一直没生效的坑
    #
    # v70m 用 Python 自带的 Tk 图形库取屏幕尺寸做居中 —— 但**这个项目的
    # venv 没装那个模块**（实测导入即报 ModuleNotFoundError），打包后的
    # exe 里更没有。那段代码一直在走 `except: pos = {}` 的降级路径，
    # 等于"居中"从来没实现过，只是没人发现（因为降级是静默的）。
    #
    # 改用 pywebview 自带的屏幕信息接口，不依赖任何 GUI 库，打包后也能用。
    # 注意它给的是**全屏**尺寸（含任务栏区域），所以竖直方向要留余量。
    #
    # ## 80% 的算法
    #
    # 按屏幕工作区的 80% 算，但**不低于** 1024×700（那是 min_size，
    # 再小界面就挤成一团）。同时不超过工作区本身（否则会超出屏幕）。
    FALLBACK_W, FALLBACK_H = 1440, 920
    MIN_W, MIN_H = 1024, 700
    win_w, win_h = FALLBACK_W, FALLBACK_H
    pos: dict[str, int] = {}
    try:
        screens = list(getattr(webview, "screens", []) or [])
        if screens:
            # 主屏：pywebview 没给"primary"标记，取第一个（Windows 上是主屏）
            sc = screens[0]
            area_w = int(getattr(sc, "width", 0) or 0)
            area_h = int(getattr(sc, "height", 0) or 0)
            if area_w > 200 and area_h > 200:
                # `webview.screens` 给的是**全屏尺寸**（含任务栏区域，实测
                # 本机 1440x900）。直接按 80% 算，窗口底边可能被任务栏压住：
                # 1440x900 的 80% 是 720 高，而任务栏约占 40px，
                # 窗口居中的 y=(900-720)/2=90，底边 810 < 860 可用高度，
                # 这里留 48px 余量更保险（高 DPI 下任务栏可能更高）。
                avail_h = max(MIN_H, area_h - 48)
                win_w = max(MIN_W, min(area_w, int(area_w * 0.8)))
                win_h = max(MIN_H, min(avail_h, int(area_h * 0.8)))
                x = max(0, (area_w - win_w) // 2)
                # 竖直方向按"可用高度"居中，避免被任务栏挡住
                y = max(0, (avail_h - win_h) // 2)
                pos = {"x": x, "y": y}
    except Exception:  # noqa: BLE001 - 拿不到屏幕信息就用默认尺寸、交给系统摆位
        pos = {}

    window = webview.create_window(
        "SecondBrain",
        url,
        width=win_w,
        height=win_h,
        min_size=(1024, 700),
        confirm_close=False,
        background_color="#0d1117",
        hidden=True,  # ③：首帧就绪前不要显示，否则会露出空白容器
        # 居中坐标逐个传：create_window 的重载很多，字典展开过不了类型检查
        x=pos.get("x"),
        y=pos.get("y"),
    )

    # 首帧就绪 → 显示窗口。15s 兜底：宁可晚一点看到界面，也不要永久黑着。
    _REVEAL_TIMEOUT = 15.0
    _revealed = threading.Event()

    def _reveal(*_args: Any) -> None:
        """把窗口显示出来（幂等：只生效一次）。

        注意签名：pywebview 的 Event.set() 会看**参数名**决定怎么回调
        （叫 `window` 就把窗口对象传进来）。这里用 `*_args` 吃掉所有参数，
        不碰它的注入逻辑，直接用闭包里的 window。
        """
        if _revealed.is_set():
            return
        _revealed.set()
        try:
            if window is not None:
                window.show()
                logger.info("首帧就绪，窗口已显示")
        except Exception as exc:  # noqa: BLE001 - 显示失败不该让进程挂掉
            logger.warning("显示窗口失败：%s", exc)

    def _reveal_fallback() -> None:
        """兜底：等到超时还没 loaded 就先显示，避免"启动没反应"。"""
        if _revealed.wait(_REVEAL_TIMEOUT):
            return
        logger.warning("首帧 %.0fs 未就绪，先显示窗口（可能仍在加载）", _REVEAL_TIMEOUT)
        _reveal()

    if window is not None:
        try:
            window.events.loaded += _reveal
        except Exception as exc:  # noqa: BLE001 - 老版本无 loaded 事件时直接显示
            logger.warning("无法挂 loaded 事件，立即显示窗口：%s", exc)
            _reveal()

    threading.Thread(target=_reveal_fallback, daemon=True).start()

    def _on_closed() -> None:
        logger.info("窗口已关闭，退出程序")
        _shutdown()

    if window is not None:
        try:
            window.events.closed += _on_closed
        except Exception:  # noqa: BLE001
            pass

    try:
        webview.start()
    except Exception as exc:  # noqa: BLE001
        logger.error("窗口创建失败：%s", exc)
        if open_browser:
            webbrowser.open(url)
        print(f"[SecondBrain] 内嵌窗口启动失败，已用浏览器打开 {url}")
        try:
            while not getattr(server, "should_exit", False):
                time.sleep(0.5)
        except KeyboardInterrupt:
            _shutdown()
        return 1

    _shutdown()
    return 0
