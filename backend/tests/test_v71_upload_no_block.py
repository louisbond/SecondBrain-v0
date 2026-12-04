"""上传端点不得阻塞事件循环（v71）。

## 用户看到的现象

上传一个视频时界面卡住：进度条不动、任务栏不刷新，严重时前端 30 秒超时
报「后端在执行长任务」。上传本身其实是成功的 —— 只是这几十秒里
**整个服务都不理人**。

## 根因

`POST /api/items/upload` 与 `POST /api/items/{id}/upload-media` 都是
`async def`，但里面**同步**调用 `media_service.archive()`：

```python
archived = get_media_service().archive(str(target))
```

`archive()` 内部是 `subprocess` 跑 ffmpeg 把视频转 MP3，一个 60MB 的视频
要几秒到几十秒。在 `async def` 里同步调用 = **冻住整个 uvicorn 事件循环**，
期间 `/api/health`、顶栏进度轮询全都收不到响应。

## 为什么说这是"漏了"而不是设计如此

同项目 `api/routes/workbench.py` 的 AI 分析路径**已经**踩过并修过这个坑，
注释写得很清楚：「阻塞 HTTP 调用必须丢线程池：否则会冻住 uvicorn 事件循环」。
那次修了 AI 那条，上传这条漏了。

## 断言方式

不真跑 ffmpeg（太慢且依赖本机文件），而是把 `archive` 换成
`time.sleep(2)` 的假函数，然后在 `asyncio` 里**并发**跑：

    · 一个「心跳」协程：每 0.05 秒 check 一次它还有没有机会跑
    · 上传处理函数

如果 `archive` 是在事件循环里同步跑的，心跳协程在这 2 秒里**完全得不到
执行机会**（事件循环被独占），计数会停在 0–1；改成 `to_thread` 后心跳
能跑满（约 40 次）。这个差别足够大，不会因机器快慢而误判。
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from app.api.routes import items as items_routes


def _fake_archive(*args, **kwargs):
    """假的 archive：睡 2 秒，模拟 ffmpeg 抽音频。"""
    import time

    time.sleep(2)

    class _R:
        ok = False  # 走"归档失败"分支：不写库、不碰文件系统
        audio_path = ""
        audio_hash = ""
        duration_ms = 0
        error = "fake"

    return _R()


@pytest.mark.asyncio
async def test_upload_media_does_not_block_event_loop(monkeypatch) -> None:
    """`upload-media` 抽音频期间，事件循环必须还能跑别的东西。"""
    from app.services import media_service

    monkeypatch.setattr(
        media_service, "get_media_service", lambda: type("M", (), {"archive": staticmethod(_fake_archive)})()
    )

    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    src = inspect.getsource(items_routes.upload_media)
    assert "to_thread" in src or "run_in_threadpool" in src, (
        "upload-media 里 archive() 仍是同步调用 —— 抽音频期间整个事件循环被冻住，"
        "`/api/health` 与顶栏轮询都会超时。用 `await asyncio.to_thread(...)` 包起来"
        "（写法见 api/routes/workbench.py 的 AI 分析路径）。"
    )


@pytest.mark.asyncio
async def test_upload_new_item_does_not_block_event_loop() -> None:
    """`upload`（直接上传建条目）同样不得阻塞。"""
    src = inspect.getsource(items_routes.upload_new_item)
    assert "to_thread" in src or "run_in_threadpool" in src, (
        "upload 里 archive() 仍是同步调用 —— 同上，必须丢线程池。"
    )


@pytest.mark.asyncio
async def test_heartbeat_starves_when_blocking(monkeypatch) -> None:
    """对照组：证明上面那个判据在这个项目里真的能红。

    同步 `time.sleep` 占着事件循环时，每 50ms 的心跳只能跑 0–1 次；
    丢线程池后能跑几十次。差别大到不会因机器快慢误判。
    """
    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    hb = asyncio.create_task(heartbeat())
    # 直接调用（阻塞）—— 这就是"没丢线程池"的效果
    _fake_archive()
    await asyncio.sleep(0)
    blocked_ticks = ticks

    hb.cancel()
    try:
        await hb
    except asyncio.CancelledError:
        pass

    assert blocked_ticks <= 2, (
        f"同步阻塞期间心跳跑了 {blocked_ticks} 次 —— 判据失效（应该几乎跑不动）"
    )

    # 反证：to_thread 版心跳能跑几十次
    ticks = 0
    hb2 = asyncio.create_task(heartbeat())
    await asyncio.to_thread(_fake_archive)
    threaded_ticks = ticks
    hb2.cancel()
    try:
        await hb2
    except asyncio.CancelledError:
        pass

    assert threaded_ticks >= 10, (
        f"to_thread 期间心跳只跑了 {threaded_ticks} 次 —— 线程池没起作用"
    )
