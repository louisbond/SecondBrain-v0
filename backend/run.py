"""打包与开发启动入口。

开发态：
    python run.py                     # 启动服务（自动挂载前端 dist）
    python run.py --port 7690         # 指定端口
    python run.py --no-frontend       # 只启动 API（开发时用）

打包后（PyInstaller）：
    SecondBrain.exe                  # 单目录，内含前端与 bin
    SecondBrain.exe --port 7690
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

# 保证 app 包可导入
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import (  # noqa: E402 — 必须先补 sys.path 才能 import app
    APP_NAME,
    APP_VERSION,
    ensure_web_token,
    get_config,
    store,
)
from app.core.runtime_state import set_runtime  # noqa: E402


def _running_instance(port: int) -> bool:
    """端口上是不是已经有本程序在跑了（防止双击两次 / 开机自启 + 手动启动）。

    之前没有这道检查：第二个实例照样起 uvicorn，绑 0.0.0.0:7688 报
    [Errno 10048]，等 40 秒后抛「后端未能在 40 秒内就绪」→ 弹崩溃窗。
    而且 find_free_port 探的是 127.0.0.1，和 LAN 模式实际监听的 0.0.0.0
    在 Windows 上可以同时 bind，根本探不出冲突，所以必须主动问一次健康检查。

    LAN 模式下本机回环免 token；万一策略变了返回 401/403，那也说明是我们自己的服务。

    为什么 403 也要算：FastAPI 的 `HTTPBearer` 在**缺少凭证**时返回的是
    403 `Not authenticated`（不是 401）。只认 401 的话，LAN 模式一开鉴权，
    第二次双击就会认不出自己，又去抢端口 → 10048 → 崩溃弹窗。
    """
    import json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.8) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
        return payload.get("app") == APP_NAME
    except urllib.error.HTTPError as exc:
        return exc.code in (401, 403)
    except Exception:  # noqa: BLE001
        return False


def _notify_already_running(url: str, activated: bool = False) -> None:
    """已有实例在跑时的反馈。

    v70i：**不弹 MessageBox 了**。

    以前的弹窗是模态的，会一直等用户点"确定"——第二个进程因此迟迟不退出，
    用户看到的是"点了 exe 没反应，过一会又冒一个窗口"。
    而且既然已经把已有窗口提到前台了，再弹一个框纯属打扰。

    现在只写日志；窗口激活失败时才弹一句提示（那是用户真的需要知道的情况）。
    也**绝不** `webbrowser.open` —— 那正是用户抱怨的"多开浏览器窗口"。
    """
    _p(f"[SecondBrain] 已在运行（窗口激活={'成功' if activated else '需手动'}）：{url}")
    if activated:
        return
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                0,
                f"SecondBrain 已经在运行了。\n\n{url}\n\n"
                "没能自动切到前台，请在任务栏找一下它的窗口。",
                "SecondBrain",
                0x40,
            )
        except Exception:  # noqa: BLE001
            pass


def _frontend_dist() -> Path | None:
    """定位前端构建产物（打包后位于 _MEIPASS/frontend/dist）。"""
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys._MEIPASS) / "frontend" / "dist")
    root = BACKEND_DIR.parent
    candidates.append(root / "frontend" / "dist")
    for path in candidates:
        if path.exists() and (path / "index.html").exists():
            return path
    return None


def _fix_windows_console_encoding() -> None:
    """让 exe 的中文输出在控制台正常显示。

    Windows 控制台默认代码页是 936(GBK)，而 Python 的 stdout 在打包后可能用 UTF-8，
    结果中文全是乱码。这里把控制台输出代码页切到 65001(UTF-8)，
    并把 stdout/stderr 也设成 UTF-8（errors=replace 防止个别字符直接崩）。
    """
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except Exception:  # noqa: BLE001
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass



_log = logging.getLogger("sb.app")


def _p(*args: Any) -> None:
    """安全打印 + 写日志。

    console=False（无小黑窗）时 sys.stdout 是 None，直接 print 会崩；
    而且没有终端时日志文件是唯一线索，所以两条路都走。
    """
    try:
        print(*args)
    except Exception:  # noqa: BLE001
        pass
    try:
        msg = " ".join(str(a) for a in args)
        _log.info(msg)
    except Exception:  # noqa: BLE001
        pass


def _relaunch_after(old_pid: int) -> None:
    """v72：等旧进程释放单实例/库锁，再原地替换成新进程。"""
    deadline = time.time() + 60
    while time.time() < deadline:
        alive = False
        if os.name == "nt":
            try:
                import ctypes

                h = ctypes.windll.kernel32.OpenProcess(0x1000, False, old_pid)
                if h:
                    ctypes.windll.kernel32.CloseHandle(h)
                    alive = True
            except Exception:  # noqa: BLE001
                alive = False
        else:
            try:
                os.kill(old_pid, 0)
                alive = True
            except OSError:
                pass
        if not alive:
            break
        time.sleep(0.3)
    argv = [sys.executable, *sys.argv[1:]]
    os.execv(sys.executable, argv)


def main() -> None:
    _fix_windows_console_encoding()
    _relaunch = os.environ.pop("SB_RELAUNCH_AFTER", "")
    if _relaunch.isdigit():
        _relaunch_after(int(_relaunch))
        return

    parser = argparse.ArgumentParser(description=f"SecondBrain v{APP_VERSION}")
    parser.add_argument("--host", default=None, help="监听地址")
    parser.add_argument("--port", type=int, default=None, help="监听端口")
    parser.add_argument("--no-frontend", action="store_true", help="只启动 API")
    parser.add_argument("--vault", default=None, help="vault 根目录")
    parser.add_argument("--reload", action="store_true", help="开发热重载")
    parser.add_argument(
        "--open-browser", action="store_true", help="启动后自动打开浏览器（打包版默认开启）"
    )
    parser.add_argument("--no-browser", action="store_true", help="启动后不打开浏览器")
    args = parser.parse_args()

    if args.vault:
        os.environ["SECOND_BRAIN_VAULT"] = args.vault

    # 日志与崩溃处理：所有模式都配（无小黑窗时这是唯一的线索）。
    try:
        cfg = get_config()
        # v72：打包入口以前漏了这一步，手工写 allow_lan=true 时 token 为空，
        # 门禁被整体跳过 → LAN API 裸奔。开 LAN 必须确保有 token。
        if cfg.web.allow_lan:
            ensure_web_token()
            store.reload()
            cfg = get_config()
    except Exception as exc:  # noqa: BLE001
        # 配置读不出来时连日志目录都不知道在哪 —— 这里按「程序目录/data」
        # 挂一份兜底日志，保证用户至少能看到一条原因（v58 用户反馈：
        # 「软件运行竟然没产生日志」）。正常路径不建这份兜底，避免在
        # 程序目录旁边多出一个 data/。
        import logging as _logging

        try:
            from app.core.config import PROJECT_ROOT
            from app.desktop import setup_logging as _early_logging

            _early_logging(PROJECT_ROOT / "data")
        except Exception:  # noqa: BLE001
            pass
        _logging.getLogger("sb.app").exception("读取配置失败，启动中止")
        _p(f"[SecondBrain] 读取配置失败：{exc}")
        raise

    try:
        from app.desktop import d_layer_log_dir, install_crash_handler, log_startup, setup_logging

        # D 层日志目录（<vault>/_reports/logs）：用户要求「日志存 d 层」
        _log_path = setup_logging(cfg.data_dir, d_layer_log_dir(cfg))
        install_crash_handler(_log_path)
        log_startup(cfg)
        if _log_path:
            _p(f"[SecondBrain] 日志：{_log_path}")
        # 立刻落一条，保证文件非空（哪怕后面启动失败也有线索）
        _log.info(
            "SecondBrain 启动中… 版本 %s（冻结=%s，exe=%s，data=%s，vault=%s）",
            APP_VERSION,
            bool(getattr(sys, "frozen", False)),
            sys.executable,
            cfg.data_dir,
            cfg.vault.path,
        )
    except Exception as _exc:  # noqa: BLE001
        _p(f"[SecondBrain] 日志初始化失败：{_exc}")
    if args.port:
        cfg.web.port = args.port
    if args.host:
        cfg.web.host = args.host

    import uvicorn

    from app.main import app, find_free_port, mount_frontend

    if not args.no_frontend:
        dist = _frontend_dist()
        if dist is None:
            _p("[SecondBrain] 未找到前端构建产物，仅启动 API")
            _p("               构建前端：cd frontend && npm install && npm run build")
        else:
            mount_frontend(app)
            _p(f"[SecondBrain] 前端已挂载：{dist}")

    host = "0.0.0.0" if cfg.web.allow_lan else cfg.web.host

    # ---------------------------------------------------------------
    # 单实例（v70i，用户 2026-11-23）：**必须在算端口之前**。
    #
    # 原话：「多次点击 exe 时虽然会弹出提示窗，但还会在浏览器打开多个窗口」。
    #
    # 三个毛病：
    #   ① 只用 HTTP 健康检查判断"有没有实例"，时序上不可靠
    #      （上一个实例还在起后端时探测失败 → 又起第二个）；
    #   ② 判到已运行后调 **webbrowser.open(url)** → 每点一次多一个浏览器标签，
    #      这正是用户抱怨的"浏览器打开多个窗口"；
    #   ③ 检查放在 find_free_port **之后** → 第二个实例已经把端口顺延成 7689，
    #      提示里给的还是错 URL（实测日志里出现过 `:7689`）。
    #
    # 现在：内核级互斥量（进程活着就持有，被强杀也由系统释放，没有锁文件残留），
    # 且放在端口计算之前。拿不到锁就把已有窗口提到前台，**不开浏览器**。
    # ---------------------------------------------------------------
    guard = None
    frozen_early = bool(getattr(sys, "frozen", False))
    if frozen_early and not args.no_browser and not args.reload:
        from app.core.single_instance import SingleInstance

        guard = SingleInstance()
        locked = guard.acquire()
        # 互斥量之外的二次校验：极端情况（手工删了内核对象等）锁已拿到，
        # 但配置端口上确实已有服务 —— 也当作"已在运行"，避免两个实例抢同一个库。
        if not locked or _running_instance(cfg.web.port):
            _p("[SecondBrain] 已有实例在运行，正在把它的窗口切到前台")
            raised = guard.activate_existing()
            _notify_already_running(f"http://127.0.0.1:{cfg.web.port}", activated=raised)
            if locked:
                guard.release()
            raise SystemExit(0)

    # ---------------------------------------------------------------
    # 库级独占锁（v71b，2026-11-27 事故后加）
    #
    # 上面那个单实例守卫的条件是 `not args.no_browser` —— **命令行/测试模式
    # 完全绕过它**。设计本意是"让自动化能并行开多个实例"，但没区分
    # "用隔离临时库"和"用用户的真实库"。
    #
    # 今晚的后果：用户双击的实例 + 我起的两个 --no-browser 实例（其中
    # 一个漏了环境变量落到真实库）同时写同一个 SQLite。SQLite 允许多进程写
    # （WAL + busy_timeout 重试），所以**不报错**，但表现为：
    #   · 41 秒的操作延迟
    #   · md 被别的进程改回去
    #   · 已修好的条目反复复活
    # 这是最难查的一类故障 —— 没有异常，只有"改了又变回去"。
    #
    # 判据是**库路径**而不是"进程总数"：同时开两个实例读不同的库是合理的
    # （验收时就这么干），必须独占的只是同一个库。
    # ---------------------------------------------------------------
    from app.core.single_instance import SingleInstance, db_mutex_name

    db_guard = SingleInstance(db_mutex_name(str(cfg.db_path)))
    if not db_guard.acquire():
        _p(
            f"[SecondBrain] 数据库已被另一个实例占用：{cfg.db_path}\n"
            f"  同一个库不能同时被两个实例写入（会出现状态互相覆盖）。\n"
            f"  如果你要并行跑多个实例（例如验收），请给每个实例设置不同的\n"
            f"  SECOND_BRAIN_HOME，让它们各用一份独立的库。"
        )
        raise SystemExit(2)

    # 探测地址必须和实际监听地址一致：LAN 模式下 uvicorn 绑的是 0.0.0.0，
    # 拿 127.0.0.1 去试在 Windows 上仍能 bind 成功，会误判「端口空闲」。
    port = find_free_port(host, cfg.web.port)
    set_runtime(
        port=port,
        config_port=cfg.web.port,
        host=host,
        mode="frozen" if getattr(sys, "frozen", False) else "uvicorn",
        launch_argv=list(sys.argv),
    )
    if port != cfg.web.port:
        _p(f"[SecondBrain] 端口 {cfg.web.port} 被占用，已顺延到 {port}")

    _p(f"[SecondBrain] v{APP_VERSION} → http://{host}:{port}")
    _p(f"[SecondBrain] vault: {cfg.vault.path}")
    # v70az：**把配置/密钥的来源也打出来**。
    #
    # 排查用户报的三个问题（库是空的 / B站字幕永远取不到 / 通知前台也弹）
    # 时，我在"到底读的哪份配置文件"上绕了好几轮 —— 因为启动日志只写
    # vault 路径，不写配置来源。表现出来就是"我改了配置却没生效，而且
    # 毫无线索"。这一行就是为了省掉那种排查。
    try:
        from app.core.config import active_config_path, active_secret_path

        _cp = active_config_path()
        _sp = active_secret_path()
        _p(
            f"[SecondBrain] config: {_cp}（存在={_cp.is_file()}）"
            f" secrets: {_sp}（存在={_sp.is_file()}）"
        )
    except Exception:  # noqa: BLE001 - 诊断信息打印失败不能影响启动
        pass

    # 打包后双击即用：内嵌窗口（桌面模式），关窗即退
    frozen = bool(getattr(sys, "frozen", False))
    if frozen and not args.no_browser and not args.reload:
        from app.desktop import run_desktop

        try:
            raise SystemExit(
                run_desktop(
                    app,
                    host,
                    port,
                    cfg.data_dir,
                    open_browser=args.open_browser,
                )
            )
        finally:
            if guard is not None:
                guard.release()
            db_guard.release()

    if args.open_browser or (frozen and not args.no_browser):
        # 0.0.0.0 是监听地址，不能拿去导航（浏览器/WebView 打不开）
        browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
        _open_browser_later(f"http://{browser_host}:{port}")

    # v71b：命令行/`--no-browser` 这条路径也要显式释放库锁。
    #
    # 上面桌面模式（`run_desktop`）有 `finally` 释放，这里原来没有 ——
    # 结构不对称。功能上不算漏（`SingleInstance` 持的是内核互斥量，
    # 进程退出时系统自动回收，所以第二个实例在第一个活着时仍然会被拒），
    # 但如果将来有人在 `uvicorn.run()` 之后加代码，就会拿到一把"以为还持有"
    # 的锁。显式写出来，两种启动方式行为一致。
    try:
        uvicorn.run(
            "app.main:app" if args.reload else app,
            host=host,
            port=port,
            reload=args.reload,
            log_level="info",
            # 不让 uvicorn 重置 logging 配置（否则会禁用 root handler，日志写不进文件）
            log_config=None,
        )
    finally:
        db_guard.release()


def _open_browser_later(url: str, delay: float = 1.5) -> None:
    """延迟打开浏览器（等服务起来再开，否则会看到连接失败页）。"""

    def _worker() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_worker, daemon=True).start()


if __name__ == "__main__":
    main()
