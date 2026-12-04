"""外部组件的**可选路径**目录（v49）。

用户要求：「把 yt-dlp 和 ffmpeg 改成和转写模型一样的」——
也就是像转写模型那样，展开就是一列**可点选的档位**，点一下即切换；
而不是让用户对着「常见位置 + 手填框」自己判断。

并且用户要求「确定插件的各基础路径是否有效」——
所以这里每条候选都要**实际执行**一次版本探测：

  · 文件存在只是最低门槛；
  · 能跑起来、能吐出版本号，才算 valid；
  · 无效的不静默丢掉，而是带 `error` 返回，让用户知道
    「这个位置有文件但跑不起来」（比如缺执行权限、位数不对、DLL 缺失）。

返回结构刻意与 `/api/settings/asr-models` 对齐：
`{id, label, detail, valid, active, error}`，前端直接复用转写模型的网格样式。

来源只用官方 / 公认稳定位置：winget / choco / scoop /
官方安装器默认位置 / 程序自己的 bin 目录 / PATH。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def _home() -> Path:
    return Path.home()


def _which_all(names: list[str]) -> list[str]:
    import shutil

    out: list[str] = []
    for n in names:
        p = shutil.which(n)
        if p:
            out.append(str(Path(p).parent))
    return out


def _win_candidates(names: list[str]) -> list[str]:
    roots = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("LOCALAPPDATA", "")),
        Path(os.environ.get("APPDATA", "")),
        Path(os.environ.get("PROGRAMDATA", "")),
        _home() / "scoop" / "apps",
        _home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages",
    ]
    out: list[str] = []
    for root in roots:
        if not root or not root.exists():
            continue
        try:
            for child in root.iterdir():
                if child.is_dir() and any(n in child.name.lower() for n in names):
                    out.append(str(child))
        except Exception:  # noqa: BLE001
            continue
    return out


def _exe_in_dir(d: str, names: list[str]) -> str | None:
    try:
        for child in Path(d).iterdir():
            if not child.is_file():
                continue
            stem = child.name.lower().rsplit(".", 1)[0]
            if stem in names:
                return str(child)
    except Exception:  # noqa: BLE001
        return None
    return None


def _probe_version(path: str, kind: str) -> tuple[bool, str, str]:
    """实际跑一次版本命令，返回 (是否可用, 版本串, 错误串)。

    必须走 `app.core.proc.run`：Windows 上裸 subprocess.run 会闪黑窗。
    """
    from app.core import proc as proc_mod

    args = ["--version"] if kind == "yt-dlp" else ["-version"]
    try:
        r = proc_mod.run(
            [path, *args],
            capture_output=True,
            timeout=8,
            text=True,
            errors="replace",
        )
        first = (r.stdout or r.stderr or "").strip().splitlines()
        if not first:
            return False, "", "能执行但没输出版本号"
        return True, first[0].strip()[:80], ""
    except Exception as exc:  # noqa: BLE001
        return False, "", f"{type(exc).__name__}: {str(exc)[:80]}"


def _base_label(path: str) -> str:
    """给候选起个短名字，让人一眼看出是哪种安装方式。"""
    p = str(path).replace("\\", "/").lower()
    if "/scoop/" in p:
        return "scoop 安装"
    if "/winget/" in p:
        return "winget 安装"
    if "/program files" in p:
        return "系统安装"
    if "/bin/" in p and "/_internal/" in p:
        return "程序内置目录"
    if p.startswith(("/usr/", "/opt/")):
        return "系统路径"
    return "本机路径"


def _collect(kind: str) -> list[dict[str, Any]]:
    """收集某组件的候选路径并逐条校验。"""
    from app.core.config import get_config

    cfg = get_config()
    bin_dir = Path(str(cfg.bin_dir))
    names = ["yt-dlp", "yt_dlp"] if kind == "yt-dlp" else ["ffmpeg"]
    roots: list[tuple[str, str]] = [(str(bin_dir), "程序内置目录")]
    for d in (
        _which_all(names)
        + [
            str(_home() / "scoop" / "apps" / kind / "current"),
            str(_home() / ".local" / "bin"),
            str(_home() / "bin"),
            "/usr/local/bin",
            "/usr/bin",
            "/opt/homebrew/bin",
        ]
    ):
        if d:
            roots.append((d, ""))

    if os.name == "nt":
        for root in _win_candidates(names):
            roots.append((root, ""))
            roots.append((str(Path(root) / "bin"), ""))

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d, hint in roots:
        exe = _exe_in_dir(d, names)
        if not exe:
            continue
        norm = str(Path(exe).resolve()).lower()
        if norm in seen:
            continue
        seen.add(norm)
        valid, version, error = _probe_version(exe, kind)
        out.append(
            {
                "id": exe,  # 路径本身就是 id，点一下就写进配置
                "label": hint or _base_label(exe),
                "detail": version,
                "path": exe,
                "valid": valid,
                "error": error,
            }
        )
    # 可用的排前面，不可用的沉底（但仍显示，让用户知道问题在哪）
    out.sort(key=lambda x: (not x["valid"], x["label"]))
    return out


def candidate_paths() -> dict[str, list[dict[str, Any]]]:
    """每个组件的候选路径（结构与转写模型列表对齐）。"""
    return {k: _collect(k) for k in ("yt-dlp", "ffmpeg")}
