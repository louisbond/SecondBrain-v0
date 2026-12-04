"""数据库备份：VACUUM INTO + 完整性校验 + 保留策略（v58 / T1.8）。

从 `api/routes/workbench.py` 的 `_do_backup()` 抽出 —— 手动备份与自动备份
必须共用同一份实现，否则两份代码会分叉（项目里已经因为这种分叉踩过
`harness.py` 漏改 model_dir 的事故）。

## 为什么不用 shutil.copy2

库是 WAL 模式，最近事务在 `-wal` 文件里，主文件还没有。
直接复制主文件 → 能打开但最近事务全丢。2026-11-26 实测把库写坏成
`database disk image is malformed`。`VACUUM INTO` 在同一读事务里重写
出一份自洽副本，不需要停服务、不需要 checkpoint。

## 不做 vault 备份

md 是真相源（workbench.py:1067 的原注释）。当前 vault 只有 8 篇 md，
自动快照的复杂度收益低于成本。显式声明，不是遗漏。
"""
from __future__ import annotations

import logging
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: 自动备份保留份数（只清 `auto-` 前缀，手动备份一律不动）
AUTO_KEEP = 10


@dataclass
class BackupResult:
    ok: bool
    path: str = ""
    size: int = 0
    safe: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "path": self.path,
            "size": self.size,
            "safe": self.safe,
            "note": self.note,
        }


def verify_backup(path: Path) -> str:
    """对备份副本跑 `PRAGMA integrity_check`，返回状态字符串（ok = 正常）。

    提成独立函数便于单测 —— 直接 monkeypatch `sqlite3.Connection.execute`
    不可行（C 类型属性只读），只能测这个函数本身。
    """
    try:
        chk = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10.0)
        try:
            row = chk.execute("PRAGMA integrity_check").fetchone()
            return str(row[0]) if row else "empty result"
        finally:
            chk.close()
    except Exception as exc:  # noqa: BLE001
        return f"校验异常：{type(exc).__name__}: {exc}"


def backup_db(prefix: str = "secondbrain", *, verify: bool = True) -> BackupResult:
    """做一份数据库备份（同步调用，调用方负责丢线程池）。

    `verify=True` 时备份后立即对**副本**跑 `PRAGMA integrity_check`：
    全库此前 0 处校验，坏了都不知道。校验失败 → 删副本、如实报错。
    """
    # 函数内导入：测试用 monkeypatch 替换 app.core.config.get_config
    # 做隔离时，模块级 `from ... import get_config` 会绑住旧引用，
    # 导致备份读错库（T1.8 踩过，test_v70be_backup_safe 抓到）。
    from app.core.config import get_config

    cfg = get_config()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = Path(cfg.data_dir) / "backups"
    db_file = Path(cfg.db_path)

    if not db_file.exists():
        return BackupResult(ok=False, note="数据库文件不存在")

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        return BackupResult(ok=False, note=f"无法创建备份目录：{exc}")

    target = out_dir / f"{prefix}-{stamp}.db"
    safe = True
    note = ""

    try:
        # 独立只读连接：不碰连接池、不干扰 writer 线程
        src = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=10.0)
        try:
            src.execute("VACUUM INTO ?", (str(target),))
        finally:
            src.close()
    except Exception as exc:  # noqa: BLE001
        # 退回直接复制 —— 标记 safe=False，绝不冒充安全备份
        try:
            shutil.copy2(db_file, target)
            safe = False
            note = (
                "VACUUM INTO 失败，已退回直接复制；这份副本可能不含最近的事务，"
                f"仅作应急（原因：{type(exc).__name__}: {exc}）"
            )
        except Exception as exc2:  # noqa: BLE001
            return BackupResult(ok=False, note=f"备份失败：{type(exc2).__name__}: {exc2}")

    # 完整性校验：对副本做，不碰运行中的库
    if verify and target.exists():
        status = verify_backup(target)
        if status.lower() != "ok":
            target.unlink(missing_ok=True)
            return BackupResult(
                ok=False,
                note=f"备份完整性校验失败，副本已删除：{status[:200]}",
            )

    return BackupResult(
        ok=target.exists() and safe,
        path=target.as_posix(),
        size=target.stat().st_size if target.exists() else 0,
        safe=safe,
        note=note,
    )


def prune_auto_backups(keep: int = AUTO_KEEP) -> int:
    """只清理 `auto-` 前缀的备份，保留最近 N 份。

    手动备份（`secondbrain-*`）与迁移前备份（`pre-*`）一律不删。
    返回实际删除数量。
    """
    from app.core.config import get_config

    cfg = get_config()
    out_dir = Path(cfg.data_dir) / "backups"
    if not out_dir.is_dir():
        return 0
    try:
        autos = sorted(
            out_dir.glob("auto-*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError as exc:
        logger.warning("扫描自动备份失败：%s", exc)
        return 0

    removed = 0
    for old in autos[keep:]:
        try:
            # 一并删掉可能存在的 -wal / -shm 伴生文件
            for suffix in ("", "-wal", "-shm"):
                Path(str(old) + suffix).unlink(missing_ok=True)
            removed += 1
        except OSError as exc:
            logger.warning("删除旧自动备份失败 %s：%s", old, exc)
    return removed
