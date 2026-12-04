"""v71b R7：`async def` 路由里不许裸调同步 `db.write`。

## 为什么单独写这份测试

`db.write()` 的实现是：

```python
def write(self, func):
    return self.execute_write(func).result(timeout=120)   # 同步阻塞最长 120 秒
```

它排在 SQLite **单 writer 队列**里串行执行，而每次等锁的上限是
`busy_timeout=5000`（5 秒）。一旦前面有积压（多实例争锁、大事务），
调用方就会一路阻塞。

在 `async def` 里直接调它 = **冻住整个 uvicorn 事件循环**。症状不是
"这一个请求慢"，而是所有接口一起无响应 —— 用户日志里那三条
`GET /api/health` 的 `4021ms / 4022ms / 5.8ms` 就是这个形态：
前两条排队等着，事件循环一解冻就一起放行。

## 这份测试用的两道断言（都不依赖机器快慢）

**第一道：AST 级接线检查。**
用 `ast` 解析路由文件，找出所有 `db.write(...)` / `svc.db.write(...)`
调用，逐个检查它是否出现在 `await asyncio.to_thread(...)` 的实参里。
只 grep `"to_thread"` 是不够的 —— 同一个函数里别处有 `to_thread`、
而 `db.write` 仍是裸的，grep 就会假绿。

**第二道：真实心跳对照（含对照组）。**
起一个每 50ms 跑一次的心跳协程，对比：
  · 同步 `time.sleep` 占着循环 → 心跳跑不动（0~1 次）
  · `await asyncio.to_thread(...)` → 心跳能跑几十次
**对照组是关键**：只断言"心跳 > 0"可能被别的路径偶然满足，
必须证明这个判据在阻塞时真的会失败。
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest

ROUTES_DIR = Path(__file__).resolve().parent.parent / "app" / "api" / "routes"

#: R7 那 5 处所在的文件。新增同类调用时加到这里。
ROUTE_FILES = ("items.py", "notes.py", "settings.py")


def _is_db_write_call(node: ast.AST) -> bool:
    """这个节点是不是 `db.write(...)` 或 `xxx.db.write(...)` 的调用。"""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr != "write":
        return False
    owner = func.value
    # db.write(...)
    if isinstance(owner, ast.Name) and owner.id == "db":
        return True
    # svc.db.write(...) / self.db.write(...)
    return isinstance(owner, ast.Attribute) and owner.attr == "db"


def _awaited_to_thread_calls(tree: ast.AST) -> list[ast.Call]:
    """收集所有 `await asyncio.to_thread(...)` 的 Call 节点。"""
    out: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Await):
            continue
        call = node.value
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        # asyncio.to_thread(...)
        if (
            isinstance(func, ast.Attribute)
            and func.attr in ("to_thread", "run_in_threadpool")
        ):
            out.append(call)
    return out


def _threaded_args(calls: list[ast.Call]) -> set[int]:
    """这些 to_thread 调用里，作为实参出现过的节点 id 集合。

    `await asyncio.to_thread(db.write, _run)` 里 `db.write` 是一个
    Attribute（不是 Call），所以按 `id()` 记它即可。
    """
    ids: set[int] = set()
    for call in calls:
        for arg in call.args:
            ids.add(id(arg))
    return ids


def _naked_db_writes(path: Path) -> list[tuple[int, str]]:
    """返回该文件里**位于 async 函数内、且没被 to_thread 包住**的 db.write。

    ## 为什么必须判断"在不在 async 函数里"

    同一个文件里有同步函数也调 `db.write`（例如 `items.py` 的
    `_rollback_new_upload`）。那是**正确的**：同步函数本来就跑在
    工作线程里（由路由 `await asyncio.to_thread(...)` 调进来），
    在里面同步写库完全没问题，再包一层反而是双重包裹。

    只有"**直接暴露在事件循环上的** `async def` 体内的同步调用"
    才会冻住整个服务。所以这里沿着函数作用域走一遍，
    只检查 `async def` 里面的调用。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    thread_calls = _awaited_to_thread_calls(tree)
    threaded = _threaded_args(thread_calls)

    naked: list[tuple[int, str]] = []

    def visit(node: ast.AST, in_async: bool) -> None:
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            # 进入新的函数作用域：以这个函数自己的类型为准
            for child in ast.iter_child_nodes(node):
                visit(child, isinstance(node, ast.AsyncFunctionDef))
            return

        if in_async and _is_db_write_call(node):
            # 形式一：await asyncio.to_thread(db.write, ...) —— 作为实参
            # 形式二：await asyncio.to_thread(lambda: db.write(...)) —— 内层调用
            wrapped = id(node.func) in threaded or any(
                _is_inside_lambda_arg(node, c) for c in thread_calls
            )
            if not wrapped:
                naked.append((node.lineno, ast.unparse(node.func)))

        for child in ast.iter_child_nodes(node):
            visit(child, in_async)

    visit(tree, False)
    return naked


def _is_inside_lambda_arg(node: ast.AST, thread_call: ast.Call) -> bool:
    """`node` 是否位于 `thread_call` 某个 lambda 实参的函数体里。"""
    for arg in thread_call.args:
        if not isinstance(arg, ast.Lambda):
            continue
        for inner in ast.walk(arg):
            if inner is node:
                return True
    return False


@pytest.mark.parametrize("fname", ROUTE_FILES)
def test_no_naked_db_write_in_async_route(fname: str) -> None:
    """路由文件里不许有裸调 `db.write`（必须包在 `to_thread` 里）。

    ## 判据为什么是 AST 而不是 grep

    这一轮已经出现过"断言在什么都没发生时也是绿的"：
    `grep "to_thread"` 会因为同函数里别处有 `to_thread` 而通过，
    哪怕 `db.write` 那行仍是裸的。AST 能精确判断**这个调用本身**
    有没有被 `await asyncio.to_thread(...)` 接住。

    破坏性验证：把 `await asyncio.to_thread(db.write, _run)` 改回
    `db.write(_run)` → 本用例红（并报出行号）。
    """
    path = ROUTES_DIR / fname
    assert path.is_file(), f"找不到路由文件：{path}"

    naked = _naked_db_writes(path)

    assert not naked, (
        f"{fname} 里有 {len(naked)} 处裸调 db.write：\n"
        + "\n".join(f"  第 {ln} 行: {src}(...)" for ln, src in naked)
        + "\n\ndb.write() 是同步阻塞（result(timeout=120) + 单 writer 队列 + "
        "busy_timeout=5000），在 async def 里直接调会冻住整个 uvicorn "
        "事件循环 —— 不是这一个请求慢，是 /api/health 之类全都无响应。\n"
        "改法：`await asyncio.to_thread(db.write, 闭包)`"
    )


def test_ast_checker_actually_finds_db_writes() -> None:
    """反向校验：AST 检查器**确实能认出** db.write 调用。

    ## 为什么需要这条

    上面那条 `test_no_naked_db_write_in_async_route` 断言的是"找不到裸调"。
    如果检查器本身写错了（比如 `_is_db_write_call` 永远返回 False），
    那它**永远绿**，等于没测。这条用例专门防这个：
    给一段已知含裸调的源码，检查器必须能报出来。

    这就把"断言恒真"的可能性堵住了。
    """
    sample = """
async def handler():
    db.write(lambda conn: conn.execute("DELETE FROM t"))
    await asyncio.to_thread(db.write, other)
"""
    tree = ast.parse(sample)
    naked = [
        node.lineno for node in ast.walk(tree) if _is_db_write_call(node)
    ]
    assert naked == [3], (
        f"检查器应该只在第 3 行发现裸调 db.write（第 4 行已包 to_thread），"
        f"实际找到 {naked}"
    )


def test_ast_checker_accepts_both_to_thread_forms() -> None:
    """两种合法写法都不能被误报：传函数 + 传 lambda。"""
    sample = """
async def handler():
    await asyncio.to_thread(db.write, _run)
    await asyncio.to_thread(lambda: db.write(_run2))
"""
    tree = ast.parse(sample)
    threaded = _threaded_args(_awaited_to_thread_calls(tree))
    naked = []
    for node in ast.walk(tree):
        if not _is_db_write_call(node):
            continue
        if id(node.func) in threaded:
            continue
        if any(_is_inside_lambda_arg(node, c) for c in _awaited_to_thread_calls(tree)):
            continue
        naked.append(node.lineno)
    assert naked == [], f"合法写法被误报成裸调：{naked}"


# ---------------------------------------------------------------------------
# 真实心跳对照：证明 to_thread 真的不阻塞、且判据在阻塞时真的会红
# ---------------------------------------------------------------------------


def _sync_slow_write(seconds: float = 1.0) -> None:
    """模拟一次慢的同步写库（真实 db.write 最长会阻塞 120 秒）。"""
    import time

    time.sleep(seconds)


async def _heartbeat(counter: list[int]) -> None:
    """每 50ms 记一次心跳。"""
    while True:
        await asyncio.sleep(0.05)
        counter[0] += 1


@pytest.mark.asyncio
async def test_heartbeat_starves_when_sync_write_blocks_loop() -> None:
    """**对照组**：同步写库占着事件循环时，心跳必须跑不动。

    这条不测产品代码，而是证明"心跳计数"这个判据本身有效。
    没有这条，下面那条 `assert ticks > 5` 可能因为别的原因偶然通过。

    预期：1 秒阻塞期间，每 50ms 一次的心跳只能跑 0~1 次。
    """
    counter = [0]
    hb = asyncio.create_task(_heartbeat(counter))
    await asyncio.sleep(0.15)  # 先让它正常跑起来

    _sync_slow_write(1.0)  # 同步阻塞 1 秒

    blocked_ticks = counter[0]
    hb.cancel()
    try:
        await hb
    except asyncio.CancelledError:
        pass

    assert blocked_ticks <= 4, (
        f"同步阻塞 1 秒期间心跳跑了 {blocked_ticks} 次 —— "
        "判据失效了（本应几乎跑不动）。先修测试再谈产品代码。"
    )


@pytest.mark.asyncio
async def test_heartbeat_keeps_running_with_to_thread() -> None:
    """**实验组**：同样的慢写丢进线程池后，心跳必须继续跑。

    与上面那条用同一个 `_sync_slow_write(1.0)`，唯一差别是
    `await asyncio.to_thread(...)`。两次心跳计数的差距（≤4 vs ≥10）
    就是这个修复的全部价值。
    """
    counter = [0]
    hb = asyncio.create_task(_heartbeat(counter))
    await asyncio.sleep(0.15)

    await asyncio.to_thread(_sync_slow_write, 1.0)

    threaded_ticks = counter[0]
    hb.cancel()
    try:
        await hb
    except asyncio.CancelledError:
        pass

    assert threaded_ticks >= 10, (
        f"丢线程池后心跳只跑了 {threaded_ticks} 次 —— "
        "事件循环仍被占用（1 秒 / 50ms 应该能跑约 20 次）"
    )


@pytest.mark.asyncio
async def test_both_groups_differ_clearly() -> None:
    """把两组跑在同一进程里直接对比，确保判据的区分度足够大。

    只断言各自阈值仍然可能被机器快慢影响；这条要求
    `threaded_ticks > blocked_ticks * 3`，把"差别够大"本身钉住。
    """
    async def measure(use_thread: bool) -> int:
        counter = [0]
        hb = asyncio.create_task(_heartbeat(counter))
        await asyncio.sleep(0.1)
        if use_thread:
            await asyncio.to_thread(_sync_slow_write, 0.6)
        else:
            _sync_slow_write(0.6)
        n = counter[0]
        hb.cancel()
        try:
            await hb
        except asyncio.CancelledError:
            pass
        return n

    blocked = await measure(use_thread=False)
    threaded = await measure(use_thread=True)

    assert threaded > blocked * 3, (
        f"区分度不足：阻塞 {blocked} 次 vs 线程池 {threaded} 次。"
        "如果两者接近，说明测量方式有问题，不能用来判断产品代码。"
    )


# ---------------------------------------------------------------------------
# v58 / T2.4：把守卫扩到"间接阻塞"
#
# 原来的守卫只认 `db.write(...)` 字面，看不见 `svc.snapshot()` /
# `get_index_service().reindex_all()` 这些**内部会写库或做重 IO** 的调用。
# 结果测试绿 ≠ 事件循环安全（T2.2 修之前就是假绿）。
# ---------------------------------------------------------------------------

#: 这些方法内部有同步写库 / 全库磁盘 IO，async 路由里必须包 to_thread。
BLOCKING_ATTRS = {
    "snapshot",            # workbench_service：500 条 × (查询 + stat)
    "build",               # graph_service：读最多 400 个 md
    "build_three_trees",
    "reindex_all",
    "scan_vault",
    "rebuild_all",
    "refresh_links",
    # 注意：`transition` / `update_item` 不在此列 —— 它们内部是**单条**
    # db.write（毫秒级），包 to_thread 反而增加线程切换开销。
    # 真正要拦的是"内部有全库 IO 或多表写"的方法。
    "create_note",         # 写 md + 全库 links 重建
    "update_note",
    "delete_note",
    "confirm",             # review_service：写 B 层 md + 索引 + 入队
}

#: 白名单：按 (文件名, 方法名) 豁免同名但轻量的调用。
#: 格式：(路由文件名, 方法名) -> 理由
ALLOWED_CALLS: dict[tuple[str, str], str] = {
    ("settings.py", "snapshot"): (
        "download_core.snapshot() 只读内存字典，不是 workbench_service 的全库快照"
    ),
}

#: T2.2 之后所有路由文件都要过这道闸（不再只 3 个）
ALL_ROUTE_FILES = sorted(p.name for p in ROUTES_DIR.glob("*.py"))


def _naked_blocking_calls(path: Path) -> list[tuple[int, str]]:
    """找出 async 函数体内裸调的阻塞方法（不含 to_thread 包裹）。"""
    allowed = {name for fname, name in ALLOWED_CALLS if fname == path.name}
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    thread_calls = _awaited_to_thread_calls(tree)
    threaded = _threaded_args(thread_calls)
    out: list[tuple[int, str]] = []

    def visit(node: ast.AST, in_async: bool) -> None:
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            for child in ast.iter_child_nodes(node):
                visit(child, isinstance(node, ast.AsyncFunctionDef))
            return
        if in_async and isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in BLOCKING_ATTRS
                and func.attr not in allowed
            ):
                wrapped = id(func) in threaded or any(
                    _is_inside_lambda_arg(node, c) for c in thread_calls
                )
                if not wrapped:
                    out.append((node.lineno, func.attr))
        for child in ast.iter_child_nodes(node):
            visit(child, in_async)

    visit(tree, False)
    return out


@pytest.mark.parametrize("fname", ALL_ROUTE_FILES)
def test_no_naked_blocking_service_call_in_async_route(fname: str) -> None:
    """所有路由的 async 函数里，阻塞 service 方法必须包在 to_thread 里。"""
    path = ROUTES_DIR / fname
    naked = _naked_blocking_calls(path)
    assert not naked, (
        f"{fname} 里有 {len(naked)} 处裸调阻塞方法：\n"
        + "\n".join(f"  第 {ln} 行: {name}(...)" for ln, name in naked)
        + "\n\n这些方法内部有同步写库或全库磁盘 IO，会冻住事件循环 —— "
        "不是单请求慢，是 /api/health 等所有接口一起无响应。"
        "改法：`await asyncio.to_thread(svc.method, ...)`"
    )


def test_blocking_guard_catches_indirect_calls(tmp_path: Path) -> None:
    """反向校验：守卫必须能抓出间接阻塞（否则它和旧守卫一样是摆设）。"""
    bad = tmp_path / "bad.py"
    bad.write_text(
        "async def bad():\n"
        "    get_workbench_service().snapshot(limit=50)\n"
        "    svc.confirm(1)\n",
        encoding="utf-8",
    )
    hits = _naked_blocking_calls(bad)
    assert {name for _, name in hits} == {"snapshot", "confirm"}, hits

    good = tmp_path / "good.py"
    good.write_text(
        "async def good():\n"
        "    await asyncio.to_thread(get_workbench_service().snapshot, 50)\n"
        "    await asyncio.to_thread(svc.confirm, 1)\n",
        encoding="utf-8",
    )
    assert not _naked_blocking_calls(good), "已包 to_thread 的写法不该被报"


def test_blocking_guard_has_no_stale_names() -> None:
    """BLOCKING_ATTRS 里的每个方法名都要能在源码里找到，防止列表腐化。"""
    import re

    src = "\n".join(
        p.read_text(encoding="utf-8") for p in ROUTES_DIR.glob("*.py")
    ) + "\n" + "\n".join(
        p.read_text(encoding="utf-8")
        for p in (Path(__file__).parent.parent / "app" / "services").glob("*.py")
    )
    stale = [name for name in BLOCKING_ATTRS if not re.search(rf"\b{name}\s*\(", src)]
    assert not stale, f"BLOCKING_ATTRS 里有源码已不存在的方法：{stale}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
