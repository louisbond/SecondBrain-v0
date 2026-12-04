"""孤儿缓存 md + 刷新广播 + 自愈重试（v71m）。

## 用户 2026-11-30 报的四条

1. 「库删干净了，怎么还有已存在，删除异常？」
2. 「审阅区的老毛病，为什么非得重启才能刷新，【刷新】按钮和没改一样」
3. 「空白区域减少一点，【AI 总结】不要换行」
4. 「切换失常」

## 各自根因（都查实了，不是猜的）

1. 采集阶段 md 落在 `<data>/cache/review/`，但删除条目时**只搬了 A 层 md
   和音频，从没碰缓存区那一份**。记录删了、文件还在，`vault_hit()` 判重
   只看磁盘 md 存在与否 → 孤儿把新采集全挡成「已存在，跳过」。
2. 顶栏「刷新」只调 `pollAll()`（刷自己），**从不发 `emitDataChanged`**，
   审阅区根本不知道。叠加 `syncEmptyDiag` 里的 `diagRetried` 是模块级
   一次性布尔——自愈机会用光后只有重启（重新执行模块顶层）才能恢复。
3. `.parse-row { flex-wrap: wrap }` + `.parse-run { margin-left: auto }`：
   宽度不够时按钮折到下一行，`margin-left:auto` 又把那行剩余空间全吃掉
   → 左侧整片空白。
4. `syncEmptyDiag` 重拉后**无条件** `selectedId = list[0]`，每 3 秒一次的
   轮询会把它反复执行 → 用户正看的条目被抢回第一篇。
"""

from __future__ import annotations

import importlib
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
FRONTEND = BACKEND_DIR.parent / "frontend" / "src"


def _strip_comments(src: str) -> str:
    """剥掉 CSS/JS 注释。

    ## 为什么每个断言都必须先剥注释

    这些测试查的是"代码里有没有某个写法"。但**说明注释里会引用旧写法**
    （比如写着「原来是 `.parse-run { margin-left: auto }`」），
    `find()` / `in` 会先命中注释 → 无论代码怎么写都能通过 → 假绿。

    这个坑本轮已经踩了两次：`diagRetried` 那条在注释里出现，
    `.parse-run` 那条也是。测试必须只看真实代码。
    """
    import re as _re

    out = _re.sub(r"/\*.*?\*/", "", src, flags=_re.S)
    out = _re.sub(r"\{#.*?#\}", "", out, flags=_re.S)
    out = _re.sub(r"//[^\n]*", "", out)
    return out

import pytest  # noqa: E402


@pytest.fixture()
def fresh_db():  # noqa: ANN201
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71m-"))
    for sub in ("data", "vault", "data/cache/review"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        # v71l（2026-11-30）：原来这一项写的是 `("app.services.ingest_service", None)`
        # —— attr 是 None，下面的 `if attr and hasattr(...)` 永远为假，
        # **单例从来没被重置过**。于是本文件第一个用例拿到的可能是别的临时库
        # 连接，表现是「单独跑绿、全量跑红」。
        for mod_name, attr in (
            ("app.core.db", "_db"),
            ("app.services.ingest_service", "_ingest"),
        ):
            try:
                mod = importlib.import_module(mod_name)
                if attr and hasattr(mod, attr):
                    setattr(mod, attr, None)
            except Exception:  # noqa: BLE001
                pass
        config_mod.store.reload()
        from app.core.db import get_db

        yield get_db()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ---------------------------------------------------------------- ① 孤儿缓存

def test_orphan_cache_detected(fresh_db) -> None:  # noqa: ANN001
    """缓存区里没有对应条目的 md 必须被识别成孤儿。

    这直接复现用户的现象：库里删干净了，缓存还在 → 报「已存在」。
    """
    db = fresh_db
    from app.services.ingest_service import get_ingest_service

    svc = get_ingest_service()
    staged = svc.staged_dir()

    # 造两条：一条有归属，一条是孤儿
    (staged / "orphan-a.md").write_text("# 孤儿\n正文", encoding="utf-8")
    (staged / "owned.md").write_text("# 有主\n正文", encoding="utf-8")

    def _run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at,inbox_path) "
            "VALUES('extracted','有主','u1','web','x','x','2026-11-30T00:00:00',?)",
            ((staged / "owned.md").as_posix(),),
        )

    db.write(_run)

    orphans = svc.find_orphan_cache()
    names = {str(o["name"]) for o in orphans}
    assert "orphan-a.md" in names, "孤儿 md 没被识别出来"
    assert "owned.md" not in names, "有归属的 md 被误判成孤儿"


def test_orphan_scan_is_readonly(fresh_db) -> None:  # noqa: ANN001
    """扫描不能删文件 —— 只是查看，删除由用户确认后另走接口。"""
    assert fresh_db is not None  # fixture 要用上，否则 B018
    from app.services.ingest_service import get_ingest_service

    svc = get_ingest_service()
    f = svc.staged_dir() / "keep-me.md"
    f.write_text("内容", encoding="utf-8")

    svc.find_orphan_cache()
    assert f.is_file(), "扫描把文件删了 —— 这必须是只读操作"


def test_delete_moves_cache_md_not_just_unlink() -> None:
    """删除条目时要把缓存区那份 md 也搬进回收站（源码断言）。

    为什么查源码而不是跑接口：删除链路牵扯回收站快照、级联删除、
    音频共享判定，单测里跑一遍成本高且容易假绿。这里锁住**关键事实**：
    `moved` 列表里必须出现 `staged_dir()` 的路径。
    """
    src = (BACKEND_DIR / "app/api/routes/items.py").read_text(encoding="utf-8")
    start = src.find("moved: list[Path] = []")
    assert start > 0, "找不到 moved 初始化"
    end = src.find("meta = trash_mod.create", start)
    block = src[start:end]
    assert "staged_dir()" in block, (
        "删除条目时没把缓存区 md 加进 moved —— 会留下孤儿把新采集挡成「已存在」"
    )


# ---------------------------------------------------------------- ② 刷新广播

def test_refresh_broadcasts_data_changed() -> None:
    """「刷新」必须广播 `emitDataChanged`，否则审阅区纹丝不动。"""
    src = (FRONTEND / "composables/useGlobalTasks.js").read_text(encoding="utf-8")
    start = src.find("refresh: async ()")
    assert start > 0
    end = src.find("\n    }", start)
    block = src[start:end]
    assert "emitDataChanged" in block, (
        "刷新没广播 —— 审阅区（订阅方）收不到，表现就是「按钮没用」"
    )


def test_empty_diag_retry_is_not_one_shot() -> None:
    """自愈不能"试一次就永久放弃"。

    原来 `diagRetried` 是模块级布尔：自愈机会用光后只有重启才能恢复，
    正是用户说的「非得重启才能刷新」。
    """
    src = _strip_comments(
        (FRONTEND / "composables/review/useWorkbenchReview.js").read_text(encoding="utf-8")
    )
    assert "diagRetried" not in src, (
        "还残留一次性标志 `diagRetried` —— 自愈只会发生一次，之后必须重启"
    )
    # 应该改成可重复的重试计数
    assert "emptyRetries" in src, "没有改成可重复的重试计数"


def test_retry_backoff_is_bounded() -> None:
    """重试间隔要有上限，空库时别空转狂打接口。"""
    src = _strip_comments(
        (FRONTEND / "composables/review/useWorkbenchReview.js").read_text(encoding="utf-8")
    )
    assert "Math.min(" in src and "30000" in src, "重试间隔没有封顶（应有 30s 上限）"


# ---------------------------------------------------------------- ④ 不抢选中

def test_empty_diag_does_not_steal_selection() -> None:
    """重拉后不能无条件把选中项改成第一篇。

    这是「切换失常」的直接原因：3 秒一次的轮询反复把用户正在看的
    条目抢回第一篇。
    """
    src = (FRONTEND / "composables/review/useWorkbenchReview.js").read_text(encoding="utf-8")
    src = _strip_comments(
        (FRONTEND / "composables/review/useWorkbenchReview.js").read_text(encoding="utf-8")
    )
    start = src.find("async function syncEmptyDiag()")
    assert start > 0
    end = src.find("\n  }\n", start)
    assert end > start
    block = src[start:end]
    # 赋值必须**被 if 包裹**。只查"有没有这行赋值"太粗：
    # 正确的实现里这行本来就在（只是加了条件），要查的是它前面有没有判空。
    import re

    m = re.search(
        r"if\s*\(\s*selectedId\.value\s*===?\s*(null|undefined)[^)]*\)\s*\{[^}]*"
        r"selectedId\.value\s*=\s*list\[0\]",
        block,
        re.S,
    )
    assert m, (
        "syncEmptyDiag 里的 `selectedId = list[0]` 没有被"
        "「先判当前是否真的没选中」的 if 包裹 —— 会抢走用户选中的条目"
    )


# ---------------------------------------------------------------- ③ 布局

def test_parse_row_does_not_wrap() -> None:
    """解析行必须 nowrap，否则 AI 总结折行 + 左侧留大片空白。"""
    src = (FRONTEND / "views/process/ParseSection.vue").read_text(encoding="utf-8")
    start = src.find(".parse-row {")
    assert start > 0
    end = src.find("\n}", start)
    block = src[start:end]
    decls = [
        ln.strip() for ln in block.splitlines() if ln.strip().startswith("flex-wrap")
    ]
    assert decls and all("nowrap" in d for d in decls), f"parse-row 还在换行：{decls}"


def test_parse_run_button_cannot_shrink() -> None:
    """AI 总结按钮不能被压成换行（`flex: none` + nowrap）。"""
    # **必须剥注释**：`.parse-run` 在说明注释里也被引用过（写着
    # "原来是 `.parse-run { margin-left: auto }`"），find() 会先命中注释
    src = _strip_comments((FRONTEND / "views/process/ParseSection.vue").read_text(encoding="utf-8"))
    start = src.find(".parse-run {")
    assert start > 0
    end = src.find("\n}\n", start)
    assert end > start
    block = src[start:end]
    assert "flex: none" in block, "AI 总结按钮没有 flex:none —— 窄屏会被压变形"
    assert "white-space: nowrap" in block, "AI 总结没有 nowrap —— 文字会折行"
