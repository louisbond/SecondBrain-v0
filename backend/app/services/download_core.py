"""统一的下载内核（v69k）。

## 为什么单独抽出来

v69j 给「可执行组件多版本」写了分块下载 + 进度 + 取消（`component_install`）。
v69k 要给「嵌入模型 / 转写模型」也加同样能力，而它们的下载对象是
**多个文件**（config.json / tokenizer.json / model.onnx ...）而不是单个 exe。

两份代码各写一遍必然发散（一边修了取消、另一边没修）。所以把
「进度状态 + 分块下载单文件 + 取消」抽到这里，两边共用：

  · `component_install` → 下单个 exe
  · `model_install`     → 下一组模型文件（逐个下，进度按总字节累加）

## 进度口径

`total` 是**所有文件大小之和**（先 HEAD/GET 拿 Content-Length），
`done` 是已落地字节。这样多文件下载的进度条也是连续的一条，
而不是"每下完一个文件跳一下"。

## 取消

每 256KB 检查一次 `Event`。取消时：
  · 删掉所有 `.part` 半成品（半截模型文件比重没有更危险 ——
    加载会静默给出垃圾结果）；
  · **不删已完成的文件**（下次可续：`skip_existing` 会跳过已存在的完整文件）。

## 与 huggingface_hub.snapshot_download 的关系

为什么不用 `snapshot_download`（转写模型原来用它）：
  ① 它**没有逐字节回调**，只能靠轮询目标目录体积猜进度 —— 粒度粗、还会
     把"正在写入的半截文件"算进去，进度会跳着涨；
  ② 它**不能取消**（interrupt 只能靠 signal）；
  ③ 它默认连 huggingface.co（大陆直连不通），要设 `HF_ENDPOINT` 环境变量。
自己按文件下反而更简单可控，且能统一进度与取消。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: 分块大小。256KB：够大跑满带宽，够小让"停止"响应够快。
CHUNK = 256 * 1024

#: 单次请求超时（秒）。
TIMEOUT = 30

#: 统一 UA。GitHub / PyPI / HF 都会拒空 UA。
UA = {"User-Agent": "SecondBrain/1.0 (+local knowledge base)"}

#: 大陆可用镜像。hf.co 直连不通（实测 2026-11-22），hf-mirror 全通且支持 Range。
HF_MIRROR = "https://hf-mirror.com"


def human(n: int) -> str:
    """字节数 → 人读的字符串。"""
    if n <= 0:
        return "0B"
    for unit, base in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= base:
            return f"{n / base:.1f}{unit}"
    return f"{n}B"


@dataclass
class DownloadState:
    """一次下载的可观测状态。UI 每 500ms 轮询 `snapshot()`。

    `key` 是"同一时刻只允许一个下载"的互斥键（组件名 / 模型 id），
    不是任务 id —— 这样"再点一次"能被识别成同一件事而不是并行两个。
    """

    key: str
    label: str = ""
    total: int = 0
    done: int = 0
    state: str = "running"  # running | done | failed | cancelled
    error: str = ""
    detail: str = ""
    started_at: float = field(default_factory=time.time)
    #: 累计完成的文件数 / 总文件数（多文件下载时给 UI 显示 "3/5 个文件"）
    files_done: int = 0
    files_total: int = 0
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def snapshot(self) -> dict[str, Any]:
        pct = (self.done / self.total * 100) if self.total else 0.0
        elapsed = max(0.001, time.time() - self.started_at)
        # 速度用累计平均：瞬时值跳得厉害，用户会以为卡住
        speed = self.done / elapsed
        eta = ((self.total - self.done) / speed) if speed > 0 and self.total else 0
        return {
            "key": self.key,
            "label": self.label,
            "state": self.state,
            "error": self.error,
            "detail": self.detail,
            "total": self.total,
            "done": self.done,
            "percent": round(pct, 1),
            "speed_bps": int(speed),
            "eta_s": int(eta),
            "size_text": human(self.done) + (" / " + human(self.total) if self.total else ""),
            "files_done": self.files_done,
            "files_total": self.files_total,
        }


class Cancelled(Exception):
    """用户点了停止。"""


# ---------------------------------------------------------------- 任务表

_LOCK = threading.Lock()
_TASKS: dict[str, DownloadState] = {}

#: 终态保留时长（秒）。留给前端最后一次轮询读到结果，之后自动清掉。
_KEEP_FINAL = 20


def register(key: str, st: DownloadState) -> None:
    with _LOCK:
        _TASKS[key] = st


def unregister(key: str) -> None:
    with _LOCK:
        _TASKS.pop(key, None)


def get(key: str = "") -> DownloadState | None:
    with _LOCK:
        if key:
            return _TASKS.get(key)
        for st in _TASKS.values():
            return st
    return None


def snapshot(key: str = "") -> dict[str, Any] | None:
    st = get(key)
    return st.snapshot() if st else None


def cancel(key: str) -> dict[str, Any]:
    st = get(key)
    if st is None:
        return {"ok": False, "error": "没有正在进行的下载"}
    st._cancel.set()
    return {"ok": True, "key": key}


def busy(key: str) -> bool:
    st = get(key)
    return bool(st and st.state == "running")


def schedule_cleanup(key: str, delay: int = _KEEP_FINAL) -> None:
    """终态保留一段时间后自动清掉，避免任务表越积越多。"""

    def _do() -> None:
        time.sleep(delay)
        st = get(key)
        if st is not None and st.state != "running":
            unregister(key)

    threading.Thread(target=_do, daemon=True).start()


# ---------------------------------------------------------------- 下载原语


def _open(url: str, extra_headers: dict[str, str] | None = None):
    h = dict(UA)
    if extra_headers:
        h.update(extra_headers)
    req = urllib.request.Request(url, headers=h)
    return urllib.request.urlopen(req, timeout=TIMEOUT)  # noqa: S310 - 调用方传固定 https


def head_size(url: str, timeout: int = 10) -> int:
    """拿单文件大小。拿不到就 0（进度退化成"已下多少"）。

    超时给 **10 秒而不是 30**：这是"探测"不是"下载"，
    hf-mirror 的 HEAD 偶尔要 10 秒以上（实测），但几十秒是异常。
    探测慢的代价是用户看着 0% 干等 —— 不如放弃这次探测、
    直接开始下载（下载过程中才知道真实大小，`download_file` 会补进 total）。
    """
    try:
        h = dict(UA)
        h["Range"] = "bytes=0-0"
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            cr = r.headers.get("Content-Range") or ""
            if "/" in cr:
                tail = cr.rsplit("/", 1)[-1].strip()
                if tail.isdigit():
                    return int(tail)
            cl = r.headers.get("Content-Length")
            if cl and cl.isdigit():
                return int(cl)
    except Exception:  # noqa: BLE001 - 拿不到大小不该阻断下载
        return 0
    return 0


def download_file(st: DownloadState, url: str, dest: Path) -> int:
    """把一个文件下到 dest，边下边往 st 累加 done。返回字节数。

    取消时抛 `Cancelled`（调用方负责决定要不要删半成品）。
    半成品写 `dest + '.part'`，只有完整下完才 rename ——
    中断留下的是 .part，不会被误认成"已下载"。
    """
    tmp = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    got = 0
    try:
        with _open(url) as r, tmp.open("wb") as f:
            while True:
                if st._cancel.is_set():
                    raise Cancelled
                chunk = r.read(CHUNK)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                st.done += len(chunk)
        if st._cancel.is_set():
            raise Cancelled
        tmp.replace(dest)
        return got
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def fetch_json(url: str) -> Any:
    with _open(url) as r:
        return json.loads(r.read())


def hf_files(repo: str) -> list[dict[str, Any]]:
    """列出 HF 仓库的文件（走镜像）。返回 `[{name, size}]`。

    为什么要列文件而不是用 `snapshot_download`：见模块 docstring。
    """
    d = fetch_json(f"{HF_MIRROR}/api/models/{repo}")
    out: list[dict[str, Any]] = []
    for s in d.get("siblings") or []:
        name = str(s.get("rfilename") or "")
        if not name:
            continue
        # 跳过纯文档：README / .gitattributes 对加载没用，省流量
        if name in ("README.md", ".gitattributes") or name.startswith(".git"):
            continue
        out.append({"name": name, "size": int(s.get("size") or 0)})
    return out


def hf_url(repo: str, filename: str) -> str:
    return f"{HF_MIRROR}/{repo}/resolve/main/{filename}"


__all__ = [
    "CHUNK",
    "Cancelled",
    "DownloadState",
    "HF_MIRROR",
    "busy",
    "cancel",
    "download_file",
    "fetch_json",
    "get",
    "head_size",
    "hf_files",
    "hf_url",
    "human",
    "register",
    "schedule_cleanup",
    "snapshot",
    "unregister",
]
