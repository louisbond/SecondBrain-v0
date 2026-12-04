"""HTTP 单文件下载：断点续传（Range）+ 重试 + Content-Length 完整性校验。

移植自 VideoToNo 1.4.8 的 download.py。为未来 ASR 模型下载准备：
模型动辄几百 MB，国内网络断流是常态，必须能从 .part 断点续传，
且绝不把不完整文件改名成正式文件（那是"模型加载失败"的头号根因）。

progress_callback(已下载, 总字节) 只在需要展示进度时传入；
总字节来自 Content-Length，服务端不返回时传 0（前端显示不确定进度）。
"""

from __future__ import annotations

import asyncio
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

ProgressCallback = Callable[[int, int], None]

# 进度回调最小间隔：256KB 块在多 MB/s 链路上每秒回几十次，
# 这些回调最终要跨线程更新任务状态，没必要这么密。
_PROGRESS_INTERVAL_SECONDS = 0.4
_CHUNK_SIZE = 256 * 1024


def download_to_file(
    url: str,
    target: Path,
    headers: dict[str, str],
    cancel_event: threading.Event | None = None,
    attempts: int = 4,
    timeout: int = 90,
    progress_callback: ProgressCallback | None = None,
) -> tuple[bool, Exception | None]:
    """下载 url 到 target。返回 (是否成功, 最后一次错误)；成功时错误为 None。"""
    part = target.with_suffix(target.suffix + ".part")
    last_error: Exception | None = None

    for _attempt in range(attempts):
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("任务已取消")
        try:
            resume = part.stat().st_size if part.is_file() else 0
            request_headers = dict(headers)
            if resume:
                request_headers["Range"] = f"bytes={resume}-"
            request = urllib.request.Request(url, headers=request_headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if response.status == 200 and resume:
                    # 服务端忽略 Range，从头重下 —— 丢弃旧 .part
                    part.unlink(missing_ok=True)
                    resume = 0
                expected_total: int | None = None
                content_length = response.headers.get("Content-Length")
                if content_length and content_length.isdigit():
                    expected_total = int(content_length) + resume
                mode = "ab" if resume else "wb"
                downloaded = resume
                last_report = 0.0
                with open(part, mode) as out:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise asyncio.CancelledError("任务已取消")
                        chunk = response.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback is not None:
                            now = time.monotonic()
                            if now - last_report >= _PROGRESS_INTERVAL_SECONDS or (
                                expected_total is not None and downloaded >= expected_total
                            ):
                                last_report = now
                                progress_callback(downloaded, expected_total or 0)

            actual_size = part.stat().st_size
            if expected_total is not None and actual_size < expected_total:
                # 连接中断但未抛异常 → 得到截断文件。
                # 保留 .part 供下次续传，绝不改名成正式文件。
                last_error = OSError(
                    f"下载不完整：期望 {expected_total} 字节，实际 {actual_size} 字节"
                )
                continue
            part.replace(target)
            return True, None

        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 网络异常种类太多，统一重试
            last_error = exc

    return False, last_error
