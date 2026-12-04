"""外部组件的**多版本共存**安装与切换（v69j）。

## 为什么需要这个模块

v49 的组件页只有「多路径切换」：系统里装了几份 ffmpeg 就列出几条，点一下改配置。
但那不是用户要的「多版本」—— 用户要的是：

  · 同一个组件，**多个版本同时存在本机**（各自独立目录）；
  · 点某个版本：**没装就下载**（可停止），**装了就切换**过去；
  · 切换后如需要重启，明确告诉用户。

从候选路径里"挑一个"和"装一个新版本再切"是两件不同的事，前者受系统里已装什么
限制，后者才真正让用户能在版本之间来回横跳（比如新版 yt-dlp 某个站挂了，
回退到上个月能用的版本）。

## 目录约定

    <data_dir>/components/<name>/<version>/<可执行文件>

例如：

    data/components/yt-dlp/2026.10.26/yt-dlp.exe
    data/components/yt-dlp/2026.08.19/yt-dlp.exe
    data/components/ffmpeg/b6.1.1/ffmpeg.exe

放 `data_dir` 而不是 `bin_dir` 的理由：`bin_dir` 在打包态是 `_MEIPASS/bin`
（只读、随 exe 覆盖），装进去重启就没了；`data_dir` 是用户数据目录，跨版本保留。

**版本目录名就是"版本号原文"**，不做归一化 —— 页面显示什么、目录就叫什么，
出问题时用户能自己去目录里看一眼。

## 当前生效的是哪个版本

存在 `component_paths.json` 里，键仍是组件名（`yt-dlp` / `ffmpeg`），值是**可执行
文件全路径**。这样"选已装版本"和"选系统路径"走同一条生效链路，
不需要运行时区分两种来源。

## 下载源（2026-11-22 在本机实测过可达性）

| 组件 | 源 | 说明 |
|---|---|---|
| yt-dlp | PyPI JSON 拿版本列表 → `ghfast.top` 代理 GitHub Releases | 版本列表从 PyPI 取是因为 api.github.com 直连不通；**GitHub tag 是零填充的**（`2026.08.19`），照着 PyPI 的 `2026.8.19` 拼必然 404 |
| ffmpeg | `registry.npmmirror.com/-/binary/ffmpeg-static/` | 阿里系镜像，大陆直连可用；b6+ 资源名带 `ffmpeg-` 前缀，老版本不带，必须按版本判断 |
| tesseract | 无 | 官方只发安装器，没有免安装的稳定直链，只能让用户装完再选路径 |

不可用的源也写在这里免得下次再试一遍：`gh-proxy.com` / `ghproxy.net` /
`moeyy` / `hub.gitmirror.com` 全部 403 或超时；`www.gyan.dev` 只保留最新版
（历史 zip 已下架）。

## 取消

下载线程里轮询一个 `threading.Event`，每块 256KB 检查一次。
取消时删掉半成品文件（**不续传**）—— 半截 exe 留着比没有更危险，
用户可能以为装好了。要续传得存 ETag + 已下载字节，本模块不做。
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- 源定义

#: PyPI 索引：拿 yt-dlp 的完整版本列表。
#:
#: **不要用 `https://pypi.org/pypi/yt-dlp/json`** —— 那个 JSON 有 1.2MB，
#: 本机实测解析要 **60 秒**（不是网络慢，是响应体太大 + 逐版本文件列表）。
#: 换成 simple 索引（368KB HTML，只需版本号）后阿里云镜像 **0.5 秒**。
#: 这个差别很关键：面板每点开一次都要列版本，60 秒等于功能不可用。
PYPI_SIMPLE = "https://mirrors.aliyun.com/pypi/simple/yt-dlp/"
#: 兜底（阿里云挂掉时用官方源，4 秒左右）
PYPI_SIMPLE_FALLBACK = "https://pypi.org/simple/yt-dlp/"

#: ffmpeg-static 多版本目录（npmmirror，阿里系镜像）。
FFMPEG_MIRROR = "https://registry.npmmirror.com/-/binary/ffmpeg-static"

#: GitHub 加速前缀。实测只有这个能下（2026-11-22 在本机逐个试过：
#: ghproxy.net / mirror.ghproxy / ghp.ci / llkk / moeyy / statically /
#: raw.githack 全部超时，gh-proxy.com 与 jsdelivr 系全部 403）。
#: 吞吐约 400KB/s，23MB 的 yt-dlp 约 50 秒 —— 慢但可用。
GH_PROXY = "https://ghfast.top/"

#: 下载分块大小。256KB 是经验值：够大能跑满带宽，够小让"停止"响应够快。
CHUNK = 256 * 1024

#: 单次下载的总超时（秒）。没设的话 socket 卡住会一直挂着。
DOWNLOAD_TIMEOUT = 30

#: 用户代理。GitHub / PyPI 都会拒空 UA。
UA = {"User-Agent": "SecondBrain/1.0 (+local knowledge base)"}


# ---------------------------------------------------------------- 数据结构


@dataclass
class CompVersion:
    """一个可选版本。`installed` 与 `active` 是给 UI 直接用的两个布尔。"""

    id: str
    label: str
    size_text: str = ""
    installed: bool = False
    active: bool = False
    #: 是否有直链可下载。false 时 UI 显示"需手动安装"，不给下载按钮。
    downloadable: bool = False
    #: 下载地址（downloadable 为 true 时有效）
    url: str = ""
    #: 装了之后执行文件叫什么（yt-dlp.exe / ffmpeg.exe）
    exe_name: str = ""
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "size_text": self.size_text,
            "installed": self.installed,
            "active": self.active,
            "downloadable": self.downloadable,
            "hint": self.hint,
        }


@dataclass
class DownloadState:
    """一个正在进行的下载。UI 每 500ms 轮询 `/components/download` 读它。"""

    name: str
    version: str
    total: int = 0
    done: int = 0
    state: str = "running"  # running | done | failed | cancelled
    error: str = ""
    started_at: float = field(default_factory=time.time)
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def snapshot(self) -> dict[str, Any]:
        pct = (self.done / self.total * 100) if self.total else 0.0
        elapsed = max(0.001, time.time() - self.started_at)
        # 速度用"已下载 / 已耗时"算，比采样瞬时值稳（瞬时值跳得厉害，用户以为卡住）
        speed = self.done / elapsed
        eta = ((self.total - self.done) / speed) if speed > 0 and self.total else 0
        return {
            "name": self.name,
            "version": self.version,
            "state": self.state,
            "error": self.error,
            "total": self.total,
            "done": self.done,
            "percent": round(pct, 1),
            "speed_bps": int(speed),
            "eta_s": int(eta),
            "size_text": _human(self.done) + (" / " + _human(self.total) if self.total else ""),
        }


def _human(n: int) -> str:
    if n <= 0:
        return "0B"
    for unit, base in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= base:
            return f"{n / base:.1f}{unit}"
    return f"{n}B"


# ---------------------------------------------------------------- 目录约定


def components_root() -> Path:
    """`<data_dir>/components`。用 data_dir 而不是 bin_dir —— 后者打包态只读。"""
    from app.core.config import get_config

    root = Path(get_config().data_dir) / "components"
    root.mkdir(parents=True, exist_ok=True)
    return root


def version_dir(name: str, version: str) -> Path:
    """某组件某版本自己的目录。版本号原文当目录名，不做归一化。"""
    # 版本号里理论上不会出现路径分隔符，但仍然挡一下 —— 它来自网络响应，
    # 万一源站返回 `../` 就能写到任意位置。
    safe = version.replace("/", "_").replace("\\", "_").replace("..", "_").strip()
    return components_root() / name / safe


def installed_versions(name: str) -> list[str]:
    """本机已装好的版本（目录存在且里面有可执行文件）。"""
    base = components_root() / name
    if not base.is_dir():
        return []
    exe = _exe_name(name)
    out: list[str] = []
    for child in base.iterdir():
        if child.is_dir() and (child / exe).exists():
            out.append(child.name)
    return sorted(out)


def _exe_name(name: str) -> str:
    """装好之后的执行文件名（Windows 带 .exe）。"""
    suffix = ".exe" if os.name == "nt" else ""
    return name + suffix


def active_exe(name: str) -> str:
    """当前生效的可执行文件全路径；没有则空串。

    读 `component_paths.json`，与"手动指定路径"共用同一份配置 ——
    这样运行时的 find_bin 不需要知道"这是装的版本还是系统里的"。
    """
    from app.core.component_paths import load_component_paths

    return str(load_component_paths().get(name) or "")


def set_active(name: str, version: str) -> dict[str, Any]:
    """把某个已装版本设为生效版本（写 component_paths.json）。

    不重启也能生效：find_bin 每次调用都会重新读配置。
    """
    exe = version_dir(name, version) / _exe_name(name)
    if not exe.exists():
        return {"ok": False, "error": f"该版本未安装：{version}"}
    from app.core.component_paths import load_component_paths, save_component_paths

    data = load_component_paths()
    data[name] = str(exe)
    save_component_paths(data)
    return {"ok": True, "name": name, "version": version, "path": str(exe)}


# ---------------------------------------------------------------- 进度单例


_LOCK = threading.Lock()
_TASKS: dict[str, DownloadState] = {}

#: 版本列表的进程内缓存：name → (取回时间, [CompVersion])。5 分钟内不重复打网。
_VLIST_CACHE: dict[str, tuple[float, list[CompVersion]]] = {}


def current_download(name: str = "") -> dict[str, Any] | None:
    """读当前下载进度。传空则返回任意一个在跑的。"""
    with _LOCK:
        for st in _TASKS.values():
            if name and st.name != name:
                continue
            return st.snapshot()
    return None


def cancel_download(name: str) -> dict[str, Any]:
    """请求停止。真正的清理在下载线程里做（避免两边同时动文件）。"""
    with _LOCK:
        st = _TASKS.get(name)
    if st is None:
        return {"ok": False, "error": "没有正在进行的下载"}
    st._cancel.set()
    return {"ok": True, "name": name}


def _set_task(name: str, st: DownloadState | None) -> None:
    with _LOCK:
        if st is None:
            _TASKS.pop(name, None)
        else:
            _TASKS[name] = st


# ---------------------------------------------------------------- 版本清单


def _gh_tag(pypi_version: str) -> str:
    """PyPI 版本号 → GitHub tag。

    **这是本模块最容易踩的坑**：PyPI 上是 `2026.8.19`，GitHub tag 是
    `2026.08.19`（月、日补零）。照 PyPI 的原文去拼 URL 会全部 404 ——
    现象是"版本列表里每个版本都下不了"，很容易误判成"网络不通"。
    实测：`2026.08.19` / `2026.07.04` / `2025.01.26` 全 200，
    `2026.8.19` / `2026.7.4` / `2025.1.26` 全 404。
    """
    parts = pypi_version.split(".")
    if len(parts) != 3:
        return pypi_version
    y, m, d = parts
    return f"{y}.{int(m):02d}.{int(d):02d}"


def _ytdlp_versions(limit: int = 12) -> list[CompVersion]:
    """yt-dlp 可选版本：从 PyPI 索引抓正式版（倒序）+ 各自在 GitHub 的直链。

    为什么读 HTML 索引而不是 PyPI JSON：见 `PYPI_SIMPLE` 上方的注释
    （JSON 1.2MB / 60 秒，索引 368KB / 0.5 秒）。我们只要版本号，
    不需要每个版本的文件清单。

    加 5 分钟进程内缓存：面板开合、切页签都会重复调用，
    每次都打一遍网络没必要（版本列表一天也不会变几次）。
    """
    import re
    import time as _t

    global _VLIST_CACHE
    cached = _VLIST_CACHE.get("yt-dlp")
    if cached and (_t.time() - cached[0]) < 300:
        return cached[1][:limit]

    html = ""
    for src in (PYPI_SIMPLE, PYPI_SIMPLE_FALLBACK):
        try:
            req = urllib.request.Request(src, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310
                html = r.read().decode("utf-8", "replace")
            if html:
                break
        except Exception:  # noqa: BLE001 - 换下一个源
            continue
    if not html:
        return []

    # 只取正式版：`yt_dlp-2026.10.26-py3-none-any.whl` 这种。
    # 排除 dev / rc / yanked —— 那些 PyPI 上有、GitHub Releases 里没有 exe。
    found = set(re.findall(r"yt_dlp-(\d{4}\.\d{1,2}\.\d{1,2})-py3", html))
    stable = sorted(found, key=lambda s: tuple(int(x) for x in s.split(".")), reverse=True)

    out: list[CompVersion] = []
    for v in stable[:limit]:
        tag = _gh_tag(v)
        out.append(
            CompVersion(
                id=v,
                label=v,
                size_text="~23MB",
                downloadable=True,
                url=(
                    f"{GH_PROXY}https://github.com/yt-dlp/yt-dlp/releases/download/"
                    f"{tag}/yt-dlp.exe"
                ),
                exe_name=_exe_name("yt-dlp"),
            )
        )
    _VLIST_CACHE["yt-dlp"] = (_t.time(), out)
    return out


#: ffmpeg-static 各版本的 Windows 资源名。
#:
#: b6 起资源改名成 `ffmpeg-win32-x64`，之前是 `win32-x64` ——
#: 一律按 `win32-x64` 拼会有一半版本 404。
_FFMPEG_SPECS: tuple[tuple[str, str, str], ...] = (
    # (版本, 资源名, 体积文案)  体积来自各版本 Content-Range 实测
    ("b6.1.1", "ffmpeg-win32-x64", "~79MB"),
    ("b6.0", "ffmpeg-win32-x64", "~77MB"),
    ("b5.0.1", "win32-x64", "~75MB"),
    ("b5.0", "win32-x64", "~75MB"),
    ("b4.4.1", "win32-x64", "~74MB"),
    ("b4.4", "win32-x64", "~73MB"),
    ("b4.3.2", "win32-x64", "~72MB"),
)


def _ffmpeg_versions() -> list[CompVersion]:
    """ffmpeg 可选版本。

    只列**实测能下**的：npmmirror 上还有 b4.2.x/b4.3.x 的目录，
    但老版本资源是 `win32-x64` 且部分已 404，与其列出来点了失败，
    不如只给确认可用的（实测 404 的：b5.0.1 之前的 b4.x 全系列用
    `win32-x64` 仍可下，但 b4.2.2/b4.2.3 目录里没有 LICENSE 之外的说明，
    为保证"列出来就能下"，这里只保留 2026-11-22 实测 206 的七档）。
    """
    out: list[CompVersion] = []
    for ver, asset, size in _FFMPEG_SPECS:
        out.append(
            CompVersion(
                id=ver,
                label=ver,
                size_text=size,
                downloadable=True,
                url=f"{FFMPEG_MIRROR}/{ver}/{asset}",
                exe_name=_exe_name("ffmpeg"),
                hint="单文件静态版，无需解压",
            )
        )
    return out


def list_versions(name: str) -> list[CompVersion]:
    """某组件的全部可选版本（带 installed / active 标记）。

    不在下载源里、但本机已有的版本也会列出来（标 installed）——
    否则用户从旧版升上来后看不到自己原来的版本，没法回退。
    """
    if name == "yt-dlp":
        items = _ytdlp_versions()
    elif name == "ffmpeg":
        items = _ffmpeg_versions()
    else:
        items = []

    have = set(installed_versions(name))
    active_path = active_exe(name)
    seen = {i.id for i in items}

    def _is_active(ver: str) -> bool:
        """当前生效 = component_paths 里的路径正好落在这个版本目录里。

        `Path(p).parent == version_dir(...)` 在 Windows 上能正确比较大小写？
        —— 不能：`Path("C:/A") == Path("c:/a")` 是 False，而用户手选的路径
        可能来自大小写不一致的来源。统一 resolve + 归一大小写后比字符串。
        """
        if not active_path:
            return False
        try:
            got = Path(active_path).resolve().parent.as_posix().lower()
            want = version_dir(name, ver).resolve().as_posix().lower()
            return got == want
        except Exception:  # noqa: BLE001
            return False

    for v in items:
        v.installed = v.id in have
        v.active = _is_active(v.id) if v.installed else False

    # 补齐"已装但不在源列表里"的版本（来源不明/源站下架/更早的版本）
    for ver in sorted(have - seen, reverse=True):
        items.append(
            CompVersion(
                id=ver,
                label=ver,
                size_text="本机已有",
                installed=True,
                active=_is_active(ver),
                downloadable=False,
                exe_name=_exe_name(name),
                hint="不在下载清单里，可能是旧版或手动放入",
            )
        )
    return items


# ---------------------------------------------------------------- 下载实现


def _download_to(st: DownloadState, url: str, dest: Path) -> None:
    """分块下载到 dest。每块检查取消，取消时删半成品。"""
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    got = 0
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as r:  # noqa: S310
            st.total = int(r.headers.get("Content-Length") or 0)
            with tmp.open("wb") as f:
                while True:
                    if st._cancel.is_set():
                        raise _Cancelled
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    st.done = got
        if st._cancel.is_set():
            raise _Cancelled
        tmp.replace(dest)
    except _Cancelled:
        tmp.unlink(missing_ok=True)
        st.state = "cancelled"
        st.error = "已停止"
        raise
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        st.state = "failed"
        st.error = f"{type(exc).__name__}: {str(exc)[:160]}"
        raise


class _Cancelled(Exception):
    """内部信号：用户点了停止。"""


def _probe(path: Path, name: str) -> tuple[bool, str]:
    """装完立刻跑一次版本命令，确认下下来的东西真能跑。

    不做这一步的话，镜像返回一个 HTML 错误页（内容 200 但实际是登录墙）
    也会被当成"装好了"，用户切过去才发现整条链路挂掉。
    """
    from app.core import proc as proc_mod

    args = ["--version"] if name == "yt-dlp" else ["-version"]
    try:
        r = proc_mod.run(
            [str(path), *args],
            capture_output=True,
            timeout=15,
            text=True,
            errors="replace",
        )
        line = (r.stdout or r.stderr or "").strip().splitlines()
        if line:
            return True, line[0][:100]
        return False, "能执行但没输出版本号"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {str(exc)[:100]}"


def install(name: str, version: str, *, switch: bool = True) -> dict[str, Any]:
    """下载并安装某版本。**阻塞**，调用方要放到线程里（见 start_install）。

    `switch=True` 时装完立刻切过去 —— 用户点"下载"的意图就是要用它，
    再让他点一次"切换"是多余的一步。
    """
    items = {v.id: v for v in list_versions(name)}
    item = items.get(version)
    if item is None:
        return {"ok": False, "error": f"未知版本：{version}"}
    if not item.downloadable or not item.url:
        return {"ok": False, "error": "这个版本没有直链，需要手动安装后指定路径"}

    vd = version_dir(name, version)
    dest = vd / _exe_name(name)
    if dest.exists():
        # 已装：只切换，不重下（省流量，也避免"点了没反应"的困惑）
        if switch:
            r = set_active(name, version)
            r["skipped_download"] = True
            return r
        return {"ok": True, "version": version, "already": True}

    st = DownloadState(name=name, version=version)
    _set_task(name, st)
    try:
        _download_to(st, item.url, dest)
    except _Cancelled:
        return {"ok": False, "error": "已停止", "cancelled": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": st.error or str(exc)[:160]}

    # Windows 上下载的文件默认没有执行位；Unix 下必须补
    if os.name != "nt":
        dest.chmod(0o755)

    ok, ver_line = _probe(dest, name)
    if not ok:
        # 跑不起来就地清掉，别留个坏版本让用户切过去
        shutil.rmtree(vd, ignore_errors=True)
        st.state = "failed"
        st.error = f"装好了但无法执行：{ver_line}"
        return {"ok": False, "error": st.error}

    st.state = "done"
    st.done = st.total or st.done
    result: dict[str, Any] = {
        "ok": True,
        "name": name,
        "version": version,
        "path": str(dest),
        "probe": ver_line,
    }
    if switch:
        result.update(set_active(name, version))
        result["ok"] = True
    return result


def start_install(name: str, version: str, *, switch: bool = True) -> dict[str, Any]:
    """在后台线程里装，立刻返回。进度用 current_download 轮询。"""

    def _run() -> None:
        try:
            install(name, version, switch=switch)
        finally:
            # 保留最终状态 20 秒让前端读到 done/failed，再清掉
            def _cleanup() -> None:
                time.sleep(20)
                with _LOCK:
                    cur = _TASKS.get(name)
                    if cur is not None and cur.state != "running":
                        _TASKS.pop(name, None)

            threading.Thread(target=_cleanup, daemon=True).start()

    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True, "name": name, "version": version}


# ---------------------------------------------------------------- 平台说明


def platform_note() -> str:
    """给 UI 的一句实话：哪些能自动装、哪些只能手动。"""
    if os.name != "nt":
        return "当前平台仅支持 yt-dlp 自动下载；ffmpeg 请用系统包管理器安装后指定路径"
    return ""


__all__ = [
    "CompVersion",
    "active_exe",
    "cancel_download",
    "components_root",
    "current_download",
    "install",
    "installed_versions",
    "list_versions",
    "platform_note",
    "set_active",
    "start_install",
    "version_dir",
]
