"""扫码登录：起一个独立浏览器窗口，用户扫码，程序取回 cookie。

参考实现：`video-to-note-1.4.8/backend/bili_login.py`（用户指定参考它的源码）。

## 为什么不用"自己画一张二维码"
用户说「最好方便点，例如扫个码就能配置好的」。一开始我做的是
"后端生成二维码 → 手机扫码 → 手机上粘 Cookie"，但那还是**要手工复制
Cookie**，一点也不"方便"，而且要求手机和电脑在同一局域网。

真正方便的做法是**借浏览器自己扫码登录**：
    1. 用独立 profile 启动 Edge/Chrome（不影响用户日常浏览器）
    2. 打开 B 站登录页，二维码就在窗口里
    3. 用户手机一扫，登录完成
    4. 程序通过 CDP 的 `Storage.getCookies` 直接取回明文 Cookie

## 为什么必须用独立 profile + CDP
浏览器日常使用的 cookie 库**读不出来**：
  · Windows 上文件被浏览器独占锁住；
  · Chrome 127+ 起 cookie 用 app-bound 加密，脱离浏览器进程解不开。
所以只能"自己起一个浏览器、自己去问它要"。

## 关键坑（从参考实现里搬过来的，都是实际踩过的）
1. **CDP 的 HTTP 请求必须绕开系统代理**：系统代理指向一个僵死的本地进程时，
   连 `127.0.0.1` 都被劫持 → "永远等不到 cookie"。用不带代理的 opener。
2. **websockets 14+ 默认跟随代理**：连本机 CDP 的 ws 必须 `proxy=None`。
3. **同一 profile 只能有一个浏览器实例**：残留进程会锁住 profile，
   新窗口起不来 → 用户看不到二维码。启动前先按命令行清理。
4. **不要因为读不到 cookie 就重开窗口**：用户还没扫码时没有 cookie 是**正常**的。
   只有"浏览器进程真的退出了"才重开。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOGIN_URLS = {
    "bilibili": "https://passport.bilibili.com/login",
    "douyin": "https://www.douyin.com/",
    "kuaishou": "https://www.kuaishou.com/",
    "xiaohongshu": "https://www.xiaohongshu.com/",
}

# 登录页有效期：5 分钟够掏出手机扫
SESSION_TTL_SECONDS = 300
CDP_PORT_START = 9343
CDP_PORT_COUNT = 10

# 各平台"必须拿到的" cookie 名（小写比较更省事，展示时用原名）
WANTED = {
    "bilibili": ("SESSDATA", "bili_jct", "buvid3", "buvid4", "b_nut", "b_lsid"),
    "douyin": ("sessionid", "sessionid_ss", "ttwid", "odin_tt", "msToken"),
    "kuaishou": ("kuaishou.web.cp.api_st", "kuaishou.web.cp.api_ph", "did"),
    "xiaohongshu": ("web_session", "a1", "webId", "gid"),
}
# 判定"登录成功"的必需字段
REQUIRED = {
    "bilibili": "SESSDATA",
    "douyin": "sessionid",
    "kuaishou": "kuaishou.web.cp.api_st",
    "xiaohongshu": "web_session",
}
# cookie 归属域名（避免把别的站同名 cookie 混进来）
DOMAIN = {
    "bilibili": "bilibili.com",
    "douyin": "douyin.com",
    "kuaishou": "kuaishou.com",
    "xiaohongshu": "xiaohongshu.com",
}

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

BROWSER_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    """不挂任何代理的 opener（CDP 是本机连接，绝不能被系统代理劫走）。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_CDP_OPENER = _no_proxy_opener()


def find_browser() -> str | None:
    for path in BROWSER_PATHS:
        if os.path.isfile(path):
            return path
    return None


def free_cdp_port() -> int | None:
    for port in range(CDP_PORT_START, CDP_PORT_START + CDP_PORT_COUNT):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))
                return port
        except OSError:
            continue
    return None


@dataclass
class LoginSession:
    platform: str
    browser_path: str
    profile_dir: Path
    cdp_port: int
    started_at: float
    process: Any = None
    state: str = "waiting"  # waiting | ready | failed | timeout
    message: str = ""
    cookies: dict[str, str] | None = None
    saved: bool = False
    save_error: str = ""


class LoginManager:
    """一次只允许一个扫码会话（同一个浏览器窗口）。"""

    def __init__(self, profile_root: Path, save_cookies: Callable[[str, str], None]) -> None:
        self.profile_root = Path(profile_root)
        self.save_cookies = save_cookies
        self.session: LoginSession | None = None

    # -- 状态 -------------------------------------------------------------
    def _describe(self) -> dict[str, Any]:
        s = self.session
        if s is None:
            return {
                "ok": True,
                "state": "idle",
                "message": "无进行中的登录会话",
                "platform": "",
                "saved": False,
                "save_error": "",
            }
        return {
            "ok": s.state != "failed",
            "state": s.state,
            "message": s.message,
            "platform": s.platform,
            "browser": os.path.basename(s.browser_path),
            "saved": s.saved,
            "save_error": s.save_error,
            "expires_in": max(
                0, int(SESSION_TTL_SECONDS - (time.time() - s.started_at))
            ),
        }

    def _alive(self) -> bool:
        s = self.session
        return bool(s and s.process and s.process.poll() is None)

    # -- 启动 -------------------------------------------------------------
    async def start(self, platform: str, force: bool = False) -> dict[str, Any]:
        if platform not in LOGIN_URLS:
            return {"ok": False, "error": f"不支持扫码登录 {platform}"}

        profile_dir = self.profile_root / f"_{platform}_profile"

        if force:
            # 用户要换账号：连 profile 一起清掉，否则下次启动又把旧 cookie 读回来，
            # 窗口里根本不会出现二维码。
            await self.cancel()
            await asyncio.to_thread(self._kill_profile_browsers, profile_dir)
            await asyncio.to_thread(shutil.rmtree, profile_dir, ignore_errors=True)

        # 已有存活会话 → 直接复用（用户可能只是关掉了面板再打开）
        if (
            not force
            and self.session
            and self.session.platform == platform
            and self._alive()
            and self.session.state != "timeout"
        ):
            return self._describe()

        await self.cancel()

        browser = await asyncio.to_thread(find_browser)
        if not browser:
            return {
                "ok": False,
                "error": "没找到 Edge 或 Chrome，无法扫码登录。可以改用「粘贴 Cookie」方式。",
            }
        port = free_cdp_port()
        if port is None:
            return {"ok": False, "error": "没有可用的调试端口，请稍后重试"}

        profile_dir.mkdir(parents=True, exist_ok=True)
        # 同一 profile 只能由一个实例持有，先清理残留
        await asyncio.to_thread(self._kill_profile_browsers, profile_dir)

        args = [
            browser,
            f"--user-data-dir={profile_dir}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            # 独立 profile 会被当成新安装，关掉同步/扩展/后台活动免得卡
            "--disable-sync",
            "--disable-extensions",
            "--disable-component-update",
            "--disable-background-networking",
            # 窗口做成竖屏手机的比例：登录二维码在窄窗口里才好扫
            "--window-size=430,720",
            LOGIN_URLS[platform],
        ]

        cookies: dict[str, str] = {}
        process = None
        for retry in range(2):
            try:
                # 必须走 proc.popen：Windows 下裸 Popen 会闪黑窗口
                from app.core import proc

                process = proc.popen(args)
            except OSError as exc:
                return {"ok": False, "error": f"启动浏览器失败：{exc}"}

            self.session = LoginSession(
                platform=platform,
                browser_path=browser,
                profile_dir=profile_dir,
                cdp_port=port,
                started_at=time.time(),
                process=process,
                state="waiting",
                message="请在弹出的浏览器窗口里扫码登录",
            )

            # v70：**只短暂确认浏览器进程起来了就返回**，不要在这里等 CDP。
            #
            # 实测：浏览器冷启动到 CDP 可用要 ~11 秒。而前端是"点一下就等 HTTP
            # 返回"的，11 秒的空白期里界面既没浮层也没提示（用户以为没反应），
            # 我们的 UI 自动化也因此等不到结果（4 秒就超时 → 假红）。
            #
            # 所以这里只等 2 秒确认进程没立刻退出（起不来会马上退），
            # 然后把"等 CDP + 读 cookie"交给 status() 轮询 —— 前端每 1.5 秒
            # 问一次，一旦读到就关窗保存。用户看到的是"窗口已打开"的即时反馈。
            for _ in range(8):
                if process.poll() is not None:
                    break
                cookies = await self._fetch_cookies(platform)
                if cookies:
                    break
                await asyncio.sleep(0.25)
            if cookies:
                break
            if process.poll() is None:
                # 窗口还活着 —— 用户还没扫码，没有 cookie 是正常的，绝不能重开
                break
            if retry == 0:
                # 浏览器进程真的退出了（多半是残留进程锁住 profile）：清理后重试
                await asyncio.to_thread(self._kill_profile_browsers, profile_dir)
                await asyncio.sleep(1)

        if cookies:
            # 这个 profile 之前登录过：cookie 可能早已失效，先在线校验
            valid = await asyncio.to_thread(self._still_logged_in, platform, cookies)
            if valid is False:
                # 失效 → 清 profile 重开一个干净窗口，让二维码重新出现
                await self.cancel()
                await asyncio.to_thread(self._kill_profile_browsers, profile_dir)
                await asyncio.to_thread(shutil.rmtree, profile_dir, ignore_errors=True)
                return await self.start(platform, force=True)
            msg = "已从上次登录恢复"
            if valid is None:
                msg += "（未能在线校验登录态，若采集失败请点「重新登录」）"
            self._mark_ready(cookies, msg)
            asyncio.create_task(self.cancel())

        return self._describe()

    # -- 轮询状态 ---------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        s = self.session
        if s is None or s.cookies:
            return self._describe()
        if not self._alive():
            s.state = "failed"
            s.message = "登录窗口已被关闭（请重新点「扫码登录」）"
            return self._describe()
        # v70：刚启动时 CDP 还没就绪（浏览器要 10 秒左右），这**不是失败**。
        # 直接返回 waiting，前端继续轮询即可。
        if time.time() - s.started_at < 12:
            return self._describe()
        if time.time() - s.started_at > SESSION_TTL_SECONDS:
            s.state = "timeout"
            s.message = f"登录超时（{SESSION_TTL_SECONDS} 秒），请重试"
            await self.cancel()
            return self._describe()

        try:
            cookies = await asyncio.wait_for(self._fetch_cookies(s.platform), timeout=5)
        except TimeoutError:
            return self._describe()
        except Exception as exc:  # noqa: BLE001
            s.state = "failed"
            s.message = f"读取登录状态失败：{exc}"
            return self._describe()

        if cookies:
            self._mark_ready(cookies, "登录成功，已保存")
            asyncio.create_task(self.cancel())
        return self._describe()

    def _mark_ready(self, cookies: dict[str, str], message: str) -> None:
        s = self.session
        if s is None:
            return
        s.cookies = cookies
        s.state = "ready"
        try:
            # 拼成浏览器请求头格式（采集端直接用这一整行）
            header = "; ".join(f"{k}={v}" for k, v in cookies.items() if v)
            self.save_cookies(s.platform, header)
            s.saved = True
            s.message = message
        except Exception as exc:  # noqa: BLE001 - 存失败不能把这次登录判成失败
            # cookie 已经在手里，这一趟至少得能立刻用上
            s.save_error = str(exc)
            s.message = f"登录成功，但保存失败：{exc}"

    # -- 取 cookie -------------------------------------------------------
    async def _fetch_cookies(self, platform: str) -> dict[str, str]:
        s = self.session
        if s is None:
            return {}
        try:
            with _CDP_OPENER.open(
                f"http://127.0.0.1:{s.cdp_port}/json/version", timeout=2
            ) as response:
                version = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}

        raw: list[dict[str, Any]] = []
        try:
            import websockets

            # proxy=None：websockets 14+ 默认跟随系统代理，本机 CDP 不能被劫走
            async with websockets.connect(
                version["webSocketDebuggerUrl"], proxy=None
            ) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Storage.getCookies"}))
                while True:
                    message = json.loads(await asyncio.wait_for(ws.recv(), timeout=4))
                    if message.get("id") == 1:
                        raw = (message.get("result") or {}).get("cookies", [])
                        break
        except Exception:  # noqa: BLE001
            return {}

        wanted = WANTED.get(platform, ())
        domain = DOMAIN.get(platform, "")
        found: dict[str, str] = {}
        for c in raw:
            name = str(c.get("name") or "")
            if domain and domain not in str(c.get("domain") or ""):
                continue
            for w in wanted:
                if name.lower() == w.lower() and c.get("value"):
                    found[w] = str(c.get("value"))

        need = REQUIRED.get(platform, "")
        if need and not found.get(need):
            # 还没登录（或只登录了别站），返回空让调用方继续等
            return {}
        return found

    # -- 校验 -------------------------------------------------------------
    @staticmethod
    def _still_logged_in(platform: str, cookies: dict[str, str]) -> bool | None:
        """在线校验 cookie 是否还有效。

        只有 B 站有稳定可用的校验接口，其它平台返回 None（无法判断）。
        三态的意义：**只有 False 才值得清 profile 让用户重扫** ——
        把"网断了"误判成"登录失效"会白白逼用户重扫一遍。
        """
        if platform != "bilibili":
            return None
        header = "; ".join(f"{k}={v}" for k, v in cookies.items() if v)
        if not header:
            return False
        req = urllib.request.Request(
            "https://api.bilibili.com/x/web-interface/nav",
            headers={
                "User-Agent": UA,
                "Referer": "https://www.bilibili.com/",
                "Cookie": header,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            return None
        code = payload.get("code")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if code == 0:
            return bool(data.get("isLogin"))
        if code == -101:  # 未登录
            return False
        return None

    # -- 结束 -------------------------------------------------------------
    async def cancel(self) -> dict[str, Any]:
        s = self.session
        if s is None:
            return {"ok": True, "message": "无进行中的登录会话"}
        before_cookies = s.cookies
        if s.process is not None and s.process.poll() is None:
            try:
                import websockets

                with _CDP_OPENER.open(
                    f"http://127.0.0.1:{s.cdp_port}/json/version", timeout=2
                ) as response:
                    version = json.loads(response.read().decode("utf-8"))
                async with websockets.connect(
                    version["webSocketDebuggerUrl"], proxy=None
                ) as ws:
                    await ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
                    await asyncio.sleep(0.3)
            except Exception:  # noqa: BLE001
                pass
            if s.process.poll() is None:
                try:
                    s.process.terminate()
                except OSError:
                    pass
        await asyncio.to_thread(self._kill_profile_browsers, s.profile_dir)
        # 已经拿到 cookie 的会话保留（前端要读 saved/message），否则清掉
        if not before_cookies:
            self.session = None
        return {"ok": True, "message": "登录会话已结束"}

    @staticmethod
    def _kill_profile_browsers(profile_dir: Path) -> None:
        """杀掉占用指定 profile 的浏览器进程（同 profile 单例，残留会阻塞启动）。"""
        if os.name != "nt":
            return
        path_filter = f"$_.CommandLine -like '*{profile_dir}*'"
        script = (
            "Get-CimInstance Win32_Process | "
            "Where-Object { ($_.Name -eq 'msedge.exe' -or $_.Name -eq 'chrome.exe') -and "
            + path_filter
            + " } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        try:
            # 走 proc.run：不弹黑窗（Windows 下裸 subprocess 会闪一下）
            from app.core import proc

            proc.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                timeout=15,
            )
        except Exception:  # noqa: BLE001
            pass


_manager: LoginManager | None = None


def get_login_manager() -> LoginManager:
    """单例。profile 放在 data 下（不进 vault，不算笔记）。"""
    global _manager
    if _manager is None:
        from app.core.config import get_config, save_secret

        cfg = get_config()
        root = Path(cfg.data_dir) / "browser-profiles"
        root.mkdir(parents=True, exist_ok=True)

        def _save(platform: str, header: str) -> None:
            save_secret(f"{platform}_cookie", header)

        _manager = LoginManager(root, _save)
    return _manager
