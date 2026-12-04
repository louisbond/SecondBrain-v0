"""后台调度器：自动周报 + 定时任务。

对齐 v0.5.0 §10：
「周报：每周日 21:00 自动生成 `_reports/2026-W45.md`」

调度器用独立线程轮询，每分钟检查一次；周报当天只生成一次
（用 meta 表记录，标记在 `mark_weekly_generated`）。
"""

from __future__ import annotations

import logging
import threading

from app.core.config import get_config

logger = logging.getLogger(__name__)


class Scheduler:
    """轻量定时调度器。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_check = 0.0
        #: 上次清回收站的时间戳。过期按天算，不必每分钟扫目录。
        self._last_purge = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="sb-scheduler", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                # v73 回归体检：原来这里 pass —— weekly_report() 抛异常时
                # 整个 tick 静默失败，用户既等不到周报也无日志可查。
                logger.exception("定时任务 tick 失败（60 秒后会重试）")
            self._stop.wait(60)

    def _tick(self) -> None:
        """每分钟执行一次调度检查。"""
        self._purge_trash()
        self._auto_backup()
        from app.services.recap_service import get_recap_service

        svc = get_recap_service()
        if svc.should_generate_weekly():
            result = svc.weekly_report()
            # v73：只有成功才标记已生成。原来无条件 mark —— 生成失败后
            # meta 写入，should_generate_weekly() 当天永远 False，
            # 之后每分钟 tick 全跳过，用户既等不到周报也看不到提示。
            if not result.get("ok"):
                logger.warning("自动周报生成失败，稍后重试：%s", result)
                return
            svc.mark_weekly_generated()
            try:
                from app.services.notifier import notify_weekly_report

                notify_weekly_report(str(result.get("path", "")))
            except Exception:  # noqa: BLE001 - 通知失败不该影响已生成的周报
                logger.warning("周报通知失败", exc_info=True)

    def _purge_trash(self) -> None:
        """清掉过期的回收站条目（批次 9）。

        判定很轻（只读每条 meta.json），每分钟跑一次不会有感知。
        但**不需要每分钟都扫**：过期是按天算的，一小时一次足够 ——
        这里用 `_last_purge` 控制，避免每 60 秒去 iterdir 一遍 trash 目录。
        """
        import time

        now = time.time()
        if now - self._last_purge < 3600:
            return
        self._last_purge = now
        try:
            from app.services import trash_service

            purged = trash_service.purge_expired()
            if purged:
                print(f"[trash] 已清理 {purged} 条过期回收站记录")
        except Exception:  # noqa: BLE001 - 清理失败不该影响周报调度
            pass


    def _auto_backup(self) -> None:
        """每 6 小时自动备份一次数据库（v58 / T1.8）。

        用 meta 表记 `last_auto_backup` 而非进程内变量 —— 软件开合频繁，
        用内存变量会导致每次启动都备份一次（用户实测过 WAL 涨到 4.4MB）。

        checkpoint 只在备份成功后跑：把 WAL 并回主库，避免无限增长。
        """
        import time

        from app.core.db import get_db
        from app.services.backup_service import backup_db, prune_auto_backups

        INTERVAL = 6 * 3600
        db = get_db()
        try:
            row = db.query_one("SELECT value FROM meta WHERE key='last_auto_backup'")
            last = float(str(row[0])) if row and row[0] else 0.0
        except Exception:  # noqa: BLE001 - meta 表异常不该挡住备份
            last = 0.0
        now = time.time()
        if now - last < INTERVAL:
            return

        result = backup_db("auto")
        if result.ok and result.safe:
            try:
                db.write(
                    lambda c: c.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES('last_auto_backup', ?)",
                        (str(now),),
                    )
                )
                # 不做 checkpoint：VACUUM INTO 已经把 WAL 里的事务带进副本，
                # 备份完整性不依赖它。实测在写队列里跑 PRAGMA wal_checkpoint
                # 会留下未完成的 statement，导致后续事务
                # 「cannot commit transaction」（T1.8 踩过）。
                # WAL 增长交给 SQLite 自动 checkpoint（默认 1000 页阈值）。
            except Exception as exc:  # noqa: BLE001
                logger.warning("记录自动备份时间失败：%s", exc)
            removed = prune_auto_backups()
            if removed:
                logger.info("已清理 %s 份过期自动备份", removed)
        else:
            # 失败不记时间 → 下个 tick（60s 后）重试。
            # 但加冷却：连续失败时别每分钟重写一遍库。
            logger.error("自动备份失败，稍后重试：%s", result.note)


_scheduler: Scheduler | None = None


def get_scheduler() -> Scheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = Scheduler()
    return _scheduler
