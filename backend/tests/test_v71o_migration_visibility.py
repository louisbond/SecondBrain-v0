"""数据库迁移失败必须**看得见**（v71o，2026-11-30）。

## 原来的问题

```python
except Exception as exc:
    print(f"[db] 迁移失败（不影响启动）：{exc}")
```

两个毛病：

1. **打包版 `console=False`，print 没有去处。** 用户遇到迁移失败时，
   `app.log` 里一个字都没有 —— 他只能看到"某个功能莫名坏了"。
2. **"不影响启动"是错的。** 迁移半途失败会留下结构不一致，
   后续的 `no such column` 会报在别的模块，完全指不到真正的原因。

## 现在的行为

- `logger.error(..., exc_info=True)` → 落进 app.log 与 D 层日志
- `db._migration_error` 记下原因 → 诊断页 `/api/workbench/diagnose`
  会出现一项「数据库结构」，失败时 `ok=False` 且带人话说明

## 本文件钉住什么

1. 迁移失败时 `_migration_error` 有值、成功时为空
2. 诊断页真的会把它读出来并标记为不健康
3. 迁移失败**不影响启动**（数据库仍然可用）—— 这是原来就有的正确行为，
   不要为了"看得见"反而把它变成崩溃
"""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402


@pytest.fixture()
def fresh_db():  # noqa: ANN201
    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71o-mig-"))
    for sub in ("data", "vault", "data/cache/review"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        for mod_name, attr in (
            ("app.core.db", "_db"),
            ("app.workers.queue", "_queue"),
            ("app.services.ingest_service", "_ingest"),
        ):
            try:
                mod = importlib.import_module(mod_name)
                if hasattr(mod, attr):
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


def test_migration_error_empty_when_ok(fresh_db) -> None:  # noqa: ANN001
    """正常启动时 `_migration_error` 必须是空串。"""
    assert hasattr(fresh_db, "_migration_error"), (
        "Database 没有 _migration_error 属性 —— 诊断页读不到迁移状态"
    )
    assert fresh_db._migration_error == "", (
        f"正常迁移却记了错误：{fresh_db._migration_error}"
    )


def test_migration_failure_is_recorded(fresh_db, monkeypatch) -> None:  # noqa: ANN001
    """迁移抛异常时，必须被记进 `_migration_error`（而不是只 print 掉）。

    做法：把 `run_migrations` 换成必抛的假函数，重新建一个 Database
    （`_init_schema` 会在构造时跑迁移）。
    """
    import app.core.migrations as mig_mod

    def _boom(conn):  # noqa: ANN001
        raise RuntimeError("模拟：ALTER TABLE 被拒")

    monkeypatch.setattr(mig_mod, "run_migrations", _boom)

    from app.core.db import Database

    db2 = Database(fresh_db.db_path)
    assert db2._migration_error != "", "迁移失败了却没记下来 —— 又回到静默"
    assert "ALTER TABLE 被拒" in db2._migration_error, (
        f"记录里没有原始错误：{db2._migration_error}"
    )


def test_migration_failure_keeps_reads_but_blocks_writes(fresh_db, monkeypatch) -> None:  # noqa: ANN001
    """v58 / T1.7：迁移失败 → **仍启动，但写操作暂停**。

    原来的断言是"迁移失败也能写"，理由是"数据库基本可用比结构完整更重要"。
    这个理由在有了 per-migration 事务 + 迁移前快照后不再成立：
    结构不一致的库继续写 = 数据损坏；而软件打不开更糟 ——
    所以取中间路线：启动 + 只读 + 明确报错。

    逃生阀 `SECOND_BRAIN_ALLOW_UNMIGRATED_WRITE=1` 供紧急修复。
    """
    import app.core.migrations as mig_mod

    monkeypatch.setattr(
        mig_mod, "run_migrations", lambda conn: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    monkeypatch.delenv("SECOND_BRAIN_ALLOW_UNMIGRATED_WRITE", raising=False)

    from app.core.db import Database, MigrationPendingError

    db2 = Database(fresh_db.db_path)
    # ① 应用仍能启动，读操作放行（用户能查看已有内容）
    assert db2.query_one("SELECT 1") is not None
    assert db2._migration_error, "迁移失败原因必须记下来供诊断页显示"

    # ② 写操作被明确拒绝
    with pytest.raises(MigrationPendingError, match="写操作已暂停"):
        db2.write(
            lambda conn: conn.execute(
                "INSERT INTO items(status,title,source_url,platform,raw_text,"
                "extractor,created_at) VALUES('extracted','迁移失败也能用','u','web','x','v',"
                "'2026-11-30T15:00:00')"
            )
        )

    # ③ 逃生阀可恢复写入（紧急修复用）
    monkeypatch.setenv("SECOND_BRAIN_ALLOW_UNMIGRATED_WRITE", "1")
    db2.write(
        lambda conn: conn.execute(
            "INSERT INTO items(status,title,source_url,platform,raw_text,"
            "extractor,created_at) VALUES('extracted','迁移失败也能用','u','web','x','v',"
            "'2026-11-30T15:00:00')"
        )
    )
    assert db2.query_one("SELECT title FROM items WHERE title='迁移失败也能用'") is not None


def test_diagnose_reports_migration_failure(fresh_db, monkeypatch) -> None:  # noqa: ANN001
    """**核心断言**：诊断页必须能看到迁移失败。

    只写日志是不够的 —— 用户不会去翻 app.log。诊断页是他在界面里
    唯一能看到"哪里不对"的地方。
    """
    import app.core.migrations as mig_mod

    monkeypatch.setattr(
        mig_mod, "run_migrations", lambda conn: (_ for _ in ()).throw(RuntimeError("表被锁"))
    )

    from app.core import db as db_mod
    from app.core.db import Database, reset_db

    # 换成失败的那个实例，让 get_db() 返回它
    bad_db = Database(fresh_db.db_path)
    monkeypatch.setattr(db_mod, "_db", bad_db)

    from app.services.diagnostics import collect_checks

    checks = collect_checks()
    names = [c["name"] for c in checks]
    assert "数据库结构" in names, f"诊断页没有「数据库结构」这一项：{names}"

    item = next(c for c in checks if c["name"] == "数据库结构")
    assert item["ok"] is False, "迁移失败了，诊断页却说正常"
    assert "表被锁" in str(item["detail"]), (
        f"诊断项没带上真实原因：{item['detail']}"
    )


def test_diagnose_migration_ok_when_fine(fresh_db) -> None:  # noqa: ANN001
    """迁移正常时诊断项应为通过，且带上已应用数量（不误报）。"""
    from app.core import db as db_mod

    assert db_mod.get_db() is not None
    from app.services.diagnostics import collect_checks

    checks = collect_checks()
    item = next((c for c in checks if c["name"] == "数据库结构"), None)
    assert item is not None, "诊断页没有「数据库结构」这一项"
    assert item["ok"] is True, f"迁移正常却被判失败：{item['detail']}"
    assert "/" in str(item["detail"]), "没带上「已应用/总数」"
