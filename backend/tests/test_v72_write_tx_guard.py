"""守卫：多语句写必须走 write_tx，否则中途失败会留下半成品（v58 / T1.5）。

## 由来

`db.write()` 在 autocommit 连接上执行函数，**没有事务**。一个 `_run(conn)`
里若有多条 `conn.execute()`，中途抛异常时前面的语句已经提交，后面的没执行 ——
留下"notes 表删了但 notes_fts 还在"这类半成品。

2026-12-04 实测：全项目有 31 处多语句写走 `write()`，其中 26 处有原子性
意义（已切 `write_tx`）。这条守卫防止以后新增代码再漏。

## 判据

`X.write(_run)` 且 `_run` 里 ≥2 条 `execute`/`executemany` → 红。
`X.write_tx(_run)` 合法。

## 白名单

白名单用 `(文件, 外层函数, 嵌套写函数)` 三元组定位，**不用行号** ——
加几行注释就会让行号漂移，白名单立刻失效（T1.7 踩过：db.py 加了个
异常类，write_tx 实现从 525 行移到 558 行，守卫假红）。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "app"

#: 明确豁免的位置：(相对 app/ 路径, 外层函数名, 嵌套写函数名) -> 理由
WHITELIST: dict[tuple[str, str, str], str] = {
    # write_tx 自身的实现：BEGIN/COMMIT/ROLLBACK 3 条 execute，不能调自己。
    ("core/db.py", "write_tx", "_run"): "write_tx 实现本身",
    # enqueue：SELECT 判重 + 单条 INSERT，无原子性意义。
    ("workers/queue.py", "enqueue", "_run"): "enqueue 判重+单条INSERT",
    # requeue_stalled：SELECT + 循环内按 job 独立判死/重排。
    # 刻意不用写事务 —— 某条 UPDATE 失败会回滚已处理的其它 job，状态反复横跳。
    ("workers/queue.py", "requeue_stalled", "_run"): "按 job 独立提交，不包成一个事务",
}

#: 只把这些方法名当"写入口"。避免误伤业务对象的 .write（如文件写）。
WRITE_METHODS = {"write"}
TX_METHODS = {"write_tx"}


def _is_write_call(node: ast.AST) -> bool:
    """这条 execute 是不是写语句（SELECT/EXPLAIN/PRAGMA 算读）。"""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    if node.func.attr not in {"execute", "executemany", "executescript"}:
        return False
    if not node.args or not isinstance(node.args[0], ast.Constant):
        # SQL 是变量（动态拼接）→ 保守当写语句
        return True
    sql = str(node.args[0].value or "").lstrip().upper()
    return not (
        sql.startswith("SELECT") or sql.startswith("EXPLAIN") or sql.startswith("PRAGMA")
    )


def _branch_count(node: ast.AST | list[ast.AST]) -> int:
    """一个语句块里**实际会执行**的写语句数。

    关键：`if/else` 两个分支互斥，只执行其中一个 → 取最大值而非求和。
    否则 `queue.py` 里那种 `if progress is None: UPDATE ... else: UPDATE ...`
    会被误报成"2 条写"（实际每次只跑一条），根本不存在原子性问题。
    """
    if isinstance(node, list):
        return sum(_branch_count(x) for x in node)

    writes = 0
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.If):
            writes += max(_branch_count(child.body), _branch_count(child.orelse))
        elif isinstance(child, (ast.Try, ast.For, ast.While, ast.With)):
            writes += _branch_count(child)
        elif _is_write_call(child):
            writes += 1
        else:
            writes += _branch_count(child)
    return writes


def _count_write_stmts(fn: ast.AST) -> tuple[int, int]:
    """返回 (实际写语句数, 读语句数)。if/else 互斥分支只算最大一支。"""
    writes = _branch_count(fn)
    reads = 0
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and not _is_write_call(node)
            and node.func.attr in {"execute", "executemany"}
        ):
            reads += 1
    return writes, reads


def _find_nested_fn(owner: ast.AST, name: str) -> ast.FunctionDef | None:
    for node in ast.walk(owner):
        if node is owner:
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node  # type: ignore[return-value]
    return None


def check_source(source: str, rel: str) -> list[str]:
    """返回违规描述列表。rel 用于白名单匹配。"""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"{rel}: 语法解析失败 {exc}"]

    # 建立 parent 链：从 write 调用点向上找所属函数，
    # 再在该函数体内找同名的嵌套 `_run`（不能用全文件第一次匹配 —— 同名函数很多）。
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            child._parent = parent  # type: ignore[attr-defined]

    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        attr = node.func.attr
        if attr not in WRITE_METHODS and attr not in TX_METHODS:
            continue
        if not node.args or not isinstance(node.args[0], ast.Name):
            continue

        fn_name = node.args[0].id
        cur = node
        owner = None
        while hasattr(cur, "_parent"):
            cur = cur._parent  # type: ignore[attr-defined]
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = cur
                break
        if owner is None:
            continue
        target = _find_nested_fn(owner, fn_name)
        if target is None:
            continue

        writes, _reads = _count_write_stmts(target)
        if writes < 2:
            continue  # 单语句写用 write() 没问题

        if attr in TX_METHODS:
            continue  # 已用事务

        line = node.lineno
        if (rel, owner.name, fn_name) in WHITELIST:
            continue
        violations.append(
            f"{rel}:{line}  {owner.name}/{fn_name}() 里有 {writes} 条写语句却用 write() "
            "（应改 write_tx，否则中途失败会留下半成品）"
        )
    return violations


def test_no_multistatement_write_without_tx() -> None:
    """全量扫描 app/，多语句写必须走 write_tx。"""
    all_violations: list[str] = []
    for path in sorted(APP_DIR.rglob("*.py")):
        rel = path.relative_to(APP_DIR).as_posix()
        all_violations.extend(check_source(path.read_text(encoding="utf-8"), rel))
    assert not all_violations, "\n".join(all_violations)


def test_guard_catches_known_violation() -> None:
    """反向校验：守卫必须能抓出已知违规样例（否则它是摆设）。"""
    bad = '''
class C:
    def go(self):
        def _run(conn):
            conn.execute("DELETE FROM a WHERE id = ?", (1,))
            conn.execute("INSERT INTO b(id) VALUES(?)", (1,))
        self.db.write(_run)
'''
    hits = check_source(bad, "fake.py")
    assert any("write()" in h and "2 条写语句" in h for h in hits), hits

    # 同一段代码改成 write_tx → 必须不报
    good = bad.replace("self.db.write(_run)", "self.db.write_tx(_run)")
    assert not check_source(good, "fake.py")


def test_guard_ignores_read_only_multi_select() -> None:
    """只有 SELECT 的多次调用不算写，不应误报。"""
    code = '''
class C:
    def go(self):
        def _run(conn):
            conn.execute("SELECT id FROM a")
            conn.execute("SELECT id FROM b")
        self.db.write(_run)
'''
    assert not check_source(code, "fake.py")


@pytest.mark.parametrize("key,reason", list(WHITELIST.items()))
def test_whitelist_entries_still_exist(
    key: tuple[str, str, str], reason: str
) -> None:
    """白名单指向的外层函数必须还存在 —— 防止代码重构后留下僵尸豁免。"""
    rel, outer, inner = key
    path = APP_DIR / rel
    assert path.is_file(), f"白名单指向的文件不存在：{path}"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {
        n.name for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert outer in names, (
        f"{rel} 里的外层函数 {outer}() 不存在了（理由：{reason}）—— 请更新白名单"
    )
    assert inner in names, f"{rel} 里的嵌套函数 {inner}() 不存在了"
