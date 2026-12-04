"""单实例互斥锁（v70i，用户 2026-11-23）。

## 为什么必须加

用户原话：「多次点击 exe 时虽然会弹出提示窗，但还会在浏览器打开多个窗口」。

复现日志（`logs/app.log`）：17:51:33 / 17:52:19 / 17:53:06 / 17:53:48 —— 连点
四次，四次都真的启动了。根因是 `main.py` 里：

    port = find_free_port("127.0.0.1", cfg.web.port)   # 7688 被占 → 7689

端口顺延本身是对的（同机跑两个实例不该互相打），但它**默认了"可以开多个实例"**。
于是每点一次：新进程 → 新端口 → 新窗口 → 又 `webbrowser.open` 一个标签。

## 做法

Windows 用**命名互斥量**（`CreateMutexW`）：内核对象，进程退出（含被强杀）时
由系统自动释放，不会留"锁文件残留导致再也起不来"的坑 —— 这是文件锁方案
最难处理的地方，所以 Windows 上优先用互斥量。

非 Windows 退化到 `fcntl.flock` 的独占锁（macOS/Linux 也是进程退出即释放）。

## 拿到锁之后

第二次启动**不启动后端、不开窗口**，只做两件事：
  1. 把已在运行的那个窗口提到前台（Windows 下找窗口标题并 ShowWindow）
  2. 弹一句"程序已在运行"，然后退出

这样用户点十次也只有一个实例、一个窗口。
"""

from __future__ import annotations

import sys
from typing import Any

#: 互斥量名。带产品名，避免和其他程序撞。
MUTEX_NAME = "Global\\SecondBrain-SingleInstance-v1"


def db_mutex_name(db_path: str) -> str:
    """按**数据库路径**生成互斥量名 —— 库级独占锁（v71b）。

    ## 为什么需要它（2026-11-27 真实事故）

    `run.py` 的单实例守卫条件是：

        if frozen_early and not args.no_browser and not args.reload:

    也就是说 **`--no-browser`（命令行/测试模式）完全绕过守卫**。设计本意是
    "让自动化能并行开多个实例"，但它没有区分"用隔离的临时库"和
    "用用户的真实库"。结果今晚：

      · 用户双击的实例在读 `SecondBrain/data`
      · 我起的两个 `--no-browser` 测试实例，一个用隔离库、一个漏了环境变量
        落到了真实库
      · 三四个进程同时写同一个 SQLite → 实测出现 41 秒延迟、
        md 被别的进程改回去、已修好的条目反复复活

    SQLite 允许多进程写（WAL + busy_timeout 重试），所以**不报错**，
    只是行为变得不可预测 —— 这是最难查的一类故障。

    ## 判据选"库路径"而不是"进程总数"

    同时开两个实例读**不同**的库是合理需求（我在验收时就这么干）。
    真正必须独占的是**同一个库**：两个 writer 线程 + 两个调度器
    会互相抢 job、互相覆盖 items.status。

    所以按 `db_path` 的哈希生成互斥量名：同库互斥、异库互不干扰。
    """
    import hashlib

    digest = hashlib.blake2b(str(db_path).encode("utf-8"), digest_size=8).hexdigest()
    return f"Global\\SecondBrain-DbLock-{digest}"


class SingleInstance:
    """单实例守卫。用法：

        guard = SingleInstance()
        if not guard.acquire():
            guard.activate_existing()   # 把已运行的窗口提到前台
            raise SystemExit(0)         # 本次启动到此为止
        try:
            ...跑主程序...
        finally:
            guard.release()
    """

    def __init__(self, name: str = MUTEX_NAME) -> None:
        self._name = name
        self._handle: Any = None
        self._file: Any = None

    # -- 获取 ---------------------------------------------------------------
    def acquire(self) -> bool:
        """True = 本进程是唯一实例（继续启动）；False = 已有实例在跑。"""
        if sys.platform == "win32":
            return self._acquire_win()
        return self._acquire_posix()

    def _acquire_win(self) -> bool:
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [
                wintypes.LPCVOID,
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            kernel32.CreateMutexW.restype = wintypes.HANDLE

            handle = kernel32.CreateMutexW(None, True, self._name)
            err = ctypes.get_last_error()
            # ERROR_ALREADY_EXISTS = 183：互斥量已在，说明另一个实例活着
            if err == 183:
                # 这个 handle 仍然要关，否则泄漏
                kernel32.CloseHandle(handle)
                return False
            if not handle:
                # 创建失败（权限等）：**放行**。宁可多开一个，也不要完全启动不了。
                return True
            self._handle = handle
            return True
        except Exception:  # noqa: BLE001 - 守卫自身失败不该阻止启动
            return True

    def _acquire_posix(self) -> bool:
        # fcntl 是 POSIX 专有；在 Windows 上 mypy 会发现它没有 flock 属性。
        # 这里用 getattr 取值，既能在 POSIX 上正常工作，也不让静态检查报错。
        try:
            import os
            import tempfile

            fcntl = __import__("fcntl")
            flock = getattr(fcntl, "flock", None)
            lock_ex = getattr(fcntl, "LOCK_EX", 0)
            lock_nb = getattr(fcntl, "LOCK_NB", 0)
            if flock is None:
                return True  # 没有 flock（不该发生）：放行，别拦住启动

            path = os.path.join(tempfile.gettempdir(), "secondbrain.instance.lock")
            f: Any = open(path, "w", encoding="utf-8")  # noqa: SIM115 - 要长期持有
            try:
                flock(f, lock_ex | lock_nb)
            except OSError:
                f.close()
                return False
            self._file = f
            return True
        except Exception:  # noqa: BLE001
            return True

    # -- 激活已有窗口 -------------------------------------------------------
    def activate_existing(self) -> bool:
        """把已在运行的主窗口提到前台。找不到窗口就返回 False。

        为什么不用 IPC：为了这个需求专门开个本地 socket 服务，代价远大于收益。
        按窗口标题找 + ShowWindow 已足够（标题固定是 "SecondBrain"，
        见 desktop.py 的 `webview.create_window("SecondBrain", ...)`）。
        """
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]

            hwnd = user32.FindWindowW(None, "SecondBrain")
            if not hwnd:
                return False
            # SW_RESTORE = 9：最小化状态也能拉回来
            user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
            return True
        except Exception:  # noqa: BLE001
            return False

    # -- 释放 ---------------------------------------------------------------
    def release(self) -> None:
        """释放锁（进程退出时系统也会释放，这里显式做一次更干净）。"""
        try:
            if self._handle is not None:
                import ctypes

                ctypes.WinDLL("kernel32").CloseHandle(self._handle)
                self._handle = None
            if self._file is not None:
                self._file.close()
                self._file = None
        except Exception:  # noqa: BLE001
            pass
