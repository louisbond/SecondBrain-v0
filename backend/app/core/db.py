"""SQLite 存储层。

设计要点（对齐 v0.5.0 §4.5 与 §3.2）：
- WAL 模式 + busy_timeout=5000，避免写冲突；
- **单 writer 队列**：所有写操作通过 `execute_write` 提交到单一后台线程串行执行，
  杜绝 "database is locked"；
- md 文件是唯一真相源，本库所有表均可由 `reindex` 重建；
- FTS5 双列写入：`fts_payload(...)` 存 jieba + bigram_cjk 分词结果，查询对称。
"""

from __future__ import annotations

import logging
import os
import queue
import sqlite3
import threading
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Any, TypeVar

from app.core.config import get_config

logger = logging.getLogger(__name__)

T = TypeVar("T")

SCHEMA_VERSION = 1

SCHEMA_SQL = """
-- A 层条目（队列与状态机）
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    source_url TEXT UNIQUE,
    platform TEXT,
    raw_text TEXT,
    title TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
      -- queued/extracting/extracted/extract_failed/ai_processing/ai_failed/pending_review/reviewed
    extractor TEXT,
    asr INTEGER DEFAULT 0,
    error_reason TEXT,
    error_detail TEXT,
    inbox_path TEXT,
    processed_path TEXT,
    media_url TEXT,             -- 视频/音频直链或本地文件路径，供 ASR 转写口播台词
    ai_summary TEXT,
    ai_summary_type TEXT,
    ai_model TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    processed_at TIMESTAMP
);

-- 处理队列任务
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    item_id INTEGER REFERENCES items(id),
    kind TEXT,                  -- extract / asr / ai / embed / reindex
    state TEXT DEFAULT 'pending',  -- pending/running/done/failed/cancelled
    progress REAL,
    priority INTEGER DEFAULT 5,
    last_error TEXT,
    attempts INTEGER DEFAULT 0,
    -- 领取凭据：每次 `_claim_next` 生成一个随机串写进来。
    -- handler 结束时的写回（终态 / 进度 / 阶段文字）都必须带同一个串，
    -- 不匹配就丢弃。为什么需要：reclaim 把卡死的任务放回队列后，
    -- 那条 job 会被重新领取，而**原来那个线程还活着**（Python 无法从
    -- 外部杀线程），它会继续写 progress / updated_at，把僵尸刷成"活着"，
    -- 于是回收永不生效 —— job 33 的 attempts 涨到 11 就是这么来的。
    worker_token TEXT,
    -- 本次尝试的开始时间（每次 `_claim_next` 刷新）。
    --
    -- 为什么不能复用 `created_at`：那是"这个 job 生下来多久"，reclaim 重试
    -- **不归零**。于是前端显示的 `⏱ 3:29:07` 是 11 次尝试累加的总时长，
    -- 用户看到的是"一个跑了 3 个半小时还没完的任务"—— 而真相是"重试了 11 次"。
    -- 更糟的是 `_stage_progress` 用它估算进度（elapsed/45s 线性推进），
    -- 卡住的 job 会被算成"已经推进到区间的 80%"，进度条**假装快完成了**。
    attempt_started_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP
);

-- B/C 层笔记元数据镜像（md 为真相源，此表可重建）
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    note_path TEXT UNIQUE,
    level TEXT,                 -- processed / note
    title TEXT,
    form TEXT,
    personal_summary_empty INTEGER DEFAULT 1,
    digested INTEGER DEFAULT 0,
    archived INTEGER DEFAULT 0,
    created_at TIMESTAMP,
    reviewed_at TIMESTAMP
);

-- 图谱手动关系边（v71w，用户 2026-11-30）
--
-- 「三棵树上的节点可以各自有自己的关系，就像【全知识】app 中
-- 人物/事件关系图一样」—— 正文双链只能表达"文中提到了谁"，
-- 表达不了"我认定这两个是因果关系/对立关系"。
--
-- 与自动边分开存：自动边随 md 内容变，这张表是用户的显式声明，
-- 内容改了它也不该消失。查询时两者合并，手动边带 manual 标记。
CREATE TABLE IF NOT EXISTS graph_edges (
    source_path TEXT NOT NULL,
    target_path TEXT NOT NULL,
    label TEXT DEFAULT '',      -- 关系名（如"导致""反驳""同主题"）
    created_at TIMESTAMP,
    PRIMARY KEY (source_path, target_path)
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE,
    source TEXT                 -- seed/ai/manual/merged
);
-- 分区是**树**（最多 3 层）：parent_id 自引用，path 是物化路径 "成长树/思维逻辑"
CREATE TABLE IF NOT EXISTS partitions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    parent_id INTEGER REFERENCES partitions(id) ON DELETE CASCADE,
    level INTEGER NOT NULL DEFAULT 1,
    path TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS note_tags (
    note_id INTEGER,
    tag_id INTEGER
);
CREATE TABLE IF NOT EXISTS note_partitions (
    note_id INTEGER,
    partition_id INTEGER
);

-- 链接边（仅 confirmed_related 与 C 层 citations 解析为边）
CREATE TABLE IF NOT EXISTS links (
    src_note_id INTEGER,
    dst_note_id INTEGER,
    kind TEXT,                  -- confirmed / citation
    PRIMARY KEY (src_note_id, dst_note_id, kind)
);

-- AI 建议（追溯用）
CREATE TABLE IF NOT EXISTS ai_suggestions (
    id INTEGER PRIMARY KEY,
    note_path TEXT,
    suggestion_type TEXT,       -- tag/new_tag/partition/related_keyword
    suggestion_value TEXT,
    suggestion_reason TEXT,
    status TEXT DEFAULT 'pending',  -- pending/accepted/rejected
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 向量（bge-m3, 1024 维）
CREATE TABLE IF NOT EXISTS embeddings (
    note_path TEXT PRIMARY KEY,
    vector BLOB,
    model TEXT,
    updated_at TIMESTAMP
);

-- 标签合并历史（A→B 改写审计）
CREATE TABLE IF NOT EXISTS tag_merges (
    id INTEGER PRIMARY KEY,
    src_name TEXT,
    dst_name TEXT,
    affected INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 用户删掉过的内置模板（避免被重新播种回来）
CREATE TABLE IF NOT EXISTS deleted_templates (
    name TEXT PRIMARY KEY,
    deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 解析模板：工作区"按模板生成解析结果"的模板库（可手动增删改）
CREATE TABLE IF NOT EXISTS parse_templates (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    description TEXT DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    source TEXT DEFAULT 'manual',   -- manual / ai
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 创作模板：原创区"空模板"的骨架（v37：从硬编码搬到库里，管理区可增删改）
-- 与 parse_templates 的区别：这个是给**人**看的 Markdown 骨架，
-- 那个是给**AI**看的提示词。别加错表。
CREATE TABLE IF NOT EXISTS note_templates (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    description TEXT DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    suggest_tags TEXT DEFAULT '',        -- 逗号分隔
    suggest_partition TEXT DEFAULT '',
    sort_order INTEGER DEFAULT 0,
    source TEXT DEFAULT 'manual',        -- manual / builtin
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 用户删掉的创作模板（防"删了又被播种回来"）
CREATE TABLE IF NOT EXISTS deleted_note_templates (
    name TEXT PRIMARY KEY,
    deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    title, summary, manuscript, body, tags,
    level UNINDEXED, note_path UNINDEXED, snippet_src UNINDEXED,
    tokenize='unicode61'
);

CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_platform ON items(platform);
CREATE INDEX IF NOT EXISTS idx_items_created ON items(created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state);
CREATE INDEX IF NOT EXISTS idx_jobs_kind ON jobs(kind);
CREATE INDEX IF NOT EXISTS idx_jobs_item ON jobs(item_id);
CREATE INDEX IF NOT EXISTS idx_notes_level ON notes(level);
CREATE INDEX IF NOT EXISTS idx_notes_path ON notes(note_path);
CREATE INDEX IF NOT EXISTS idx_links_src ON links(src_note_id);
CREATE INDEX IF NOT EXISTS idx_links_dst ON links(dst_note_id);
CREATE INDEX IF NOT EXISTS idx_sugg_status ON ai_suggestions(status);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- 迁移版本（幂等迁移用）
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


def _safe_text_factory(raw: bytes) -> str:
    """TEXT 列的宽容解码器：坏字节变 U+FFFD，不抛异常。

    ## 为什么需要（v71n，2026-11-30）

    默认 `text_factory = str` 遇到非 UTF-8 的 TEXT 值会抛
    `sqlite3.OperationalError: Could not decode to UTF-8 column 'raw_text'`。
    2026-11-27 实际发生两次，一次脏数据让整个 `/api/workbench/review-queue`
    返回 500 —— 待审列表整页打不开。

    ## 为什么不写 `except` 包住每个查询

    那样要在几十个 `query()` / `query_one()` 调用点各写一遍，而且谁新加一个
    查询就漏一个。在**连接层**统一设置是一处定义、全局生效。

    ## 为什么 `replace` 而不是 `ignore`

    `ignore` 会把坏字节直接删掉 —— 用户看到的是"少了几个字"，看不出这条
    数据有问题。`replace` 留下 U+FFFD（显示为 ），一眼能看出"这里坏了"，
    才谈得上修复。
    """
    return raw.decode("utf-8", "replace")


class NestedWriteError(RuntimeError):
    """写函数内部又提交了一次写操作（v58）。

    单 writer 线程执行 func 时若再调 `db.write()`，新任务会排进同一个队列，
    而唯一能消费它的线程正卡在等自己完成 → 必然死锁。立刻抛错比挂住好排查。
    """


class MigrationPendingError(RuntimeError):
    """数据库迁移失败，写操作已暂停（v58 / T1.7）。

    结构不一致时继续写可能损坏数据。读操作仍放行 —— 用户能查看已有内容、
    导出数据；采集/审阅等写操作会明确拒绝并提示根因。

    逃生阀：`SECOND_BRAIN_ALLOW_UNMIGRATED_WRITE=1`（紧急修复时用）。
    """


class Database:
    """SQLite 单例封装：读连接多线程共享，写操作串行化。"""

    def __init__(self, db_path: Path | None = None) -> None:
        cfg = get_config()
        self.db_path = Path(db_path) if db_path else cfg.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_queue: queue.Queue[tuple[Callable[[sqlite3.Connection], Any], Future]] = (
            queue.Queue()
        )
        self._writer_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        #: v58：writer 线程是否正在执行写函数（用于嵌套写检测）。
        #: **必须用线程局部** —— 全局标志会把"别的线程在 writer 忙时提交写"
        #: 误判成嵌套写（正常排队，不是死锁）。
        self._writer_local = threading.local()
        #: 迁移失败的原因（空串 = 本次启动迁移正常）。
        #: 诊断页读它 —— 只写进日志的话，用户在界面里仍然看不到。
        self._migration_error: str = ""
        self._init_schema()

    # -- 连接管理 ---------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=30.0,
            check_same_thread=False,
            isolation_level=None,  # autocommit，手动控制事务
        )
        conn.row_factory = sqlite3.Row
        # ----------------------------------------------------------------
        # 坏字节不许把整个接口打挂（v71n，2026-11-30）
        #
        # ## 事故现场
        #
        # 2026-11-27 两次：
        #
        #     GET /api/workbench/review-queue → 500
        #     sqlite3.OperationalError: Could not decode to UTF-8
        #         column 'raw_text' with text '...'
        #
        # 一条脏数据（某个平台返回了 GBK 编码的正文），整个待审列表打不开。
        # 一条数据毁一个页面 —— 用户只会觉得"软件坏了"，且毫无线索。
        #
        # ## 为什么用 replace 而不是 ignore/strict
        #
        # `lambda b: b.decode("utf-8", "replace")` 把解不开的字节变成
        # U+FFFD（替换符）。代价是那一行文字里有几个"乱码点"，收益是
        # 页面能打开、能看到"这条有问题"、能动手处理。
        # 用 `ignore` 会静默吃掉字节（用户看到残缺却不是乱码，更迷惑）；
        # 保持 strict 就是现在的故障。
        #
        # ## 影响面（已实测确认，不是推测）
        #
        # `text_factory` 只作用于 **TEXT 类型**的列：
        #   · `embeddings.vector` 是 **BLOB** → 仍然返回 bytes，向量排查无影响
        #   · INTEGER / REAL → 不经过它
        #   · 正常 UTF-8 文本 → decode 成功，内容一字不变
        # 实测：同一份库设/不设它，正常数据读出来完全一致，BLOB 列类型不变。
        conn.text_factory = _safe_text_factory
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        """当前线程的读连接（懒创建）。"""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        conn = self.conn
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self._migrate_fts(conn)
        # 幂等迁移（分区树化等）——必须在 schema 之后
        #
        # ## v71o（2026-11-30）：失败不能再只 print 了
        #
        # 原来只有 `print(f"[db] 迁移失败（不影响启动）：{exc}")`。两个问题：
        #
        # ① 打包版是 `console=False`，**print 根本没地方去** —— 用户遇到
        #    迁移失败时日志里一个字都没有，只看到"某个功能莫名坏了"。
        # ② "不影响启动"这句话是错的。迁移半途失败会留下结构不一致：
        #    后续的 `no such column` / 索引缺失会报在**别的模块**，
        #    完全指不到"迁移失败"这个真正的原因。
        #
        # 现在：写 logger.error（带 traceback）→ 落进 app.log 与 D 层日志，
        # 并记进 `self._migration_error` 供诊断页读取。
        try:
            from app.core.migrations import run_migrations

            done = run_migrations(conn)
            if done:
                logger.info("已应用数据库迁移：%s", ", ".join(done))
                print(f"[db] 已应用迁移：{', '.join(done)}")
            self._migration_error = ""
        except BaseException as exc:  # noqa: BLE001 - 迁移失败必须拦住所有异常
            # v58：删掉原来那句"迁移失败（不影响启动）"。
            # 那句话是错的：结构不一致的库继续写 = 数据损坏。
            # 现在应用仍启动（单人本地软件打不开更糟），但**写操作暂停**。
            self._migration_error = f"{type(exc).__name__}: {exc}"
            logger.error(
                "数据库迁移失败，表结构可能与代码不匹配。"
                "应用继续启动但**写操作已暂停**（读正常）。根因：%s",
                exc,
                exc_info=True,
            )

    @staticmethod
    def _migrate_fts(conn: sqlite3.Connection) -> None:
        """FTS 表结构迁移。

        v0.5.0 初版把全部字段塞进 summary 列，且缺 snippet_src 列；
        现改为每字段各占一列（配合 bm25 列权重），并加 UNINDEXED 的
        snippet_src 用于生成摘要片段。检测到旧结构就重建 FTS 表
        （索引可从 md 重建，见 §10「重建索引」）。
        """
        try:
            rows = conn.execute("PRAGMA table_info(notes_fts)").fetchall()
        except sqlite3.OperationalError:
            return
        if not rows:
            return

        columns = [str(r["name"]) for r in rows]
        expected = [
            "title",
            "summary",
            "manuscript",
            "body",
            "tags",
            "level",
            "note_path",
            "snippet_src",
        ]
        if columns == expected:
            return

        conn.execute("DROP TABLE IF EXISTS notes_fts")
        conn.execute(
            "CREATE VIRTUAL TABLE notes_fts USING fts5("
            "title, summary, manuscript, body, tags, "
            "level UNINDEXED, note_path UNINDEXED, snippet_src UNINDEXED, "
            "tokenize='unicode61')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('fts_layout', 'v2')"
        )

    # -- 单 writer 队列 ---------------------------------------------------
    def _writer_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._write_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            func, future = item
            try:
                conn = self.conn
                # v58：标记"本线程（writer）正在执行写函数"。期间若**同一线程**
                # 再进 execute_write 就是嵌套写 —— 会死锁（等自己完成）。
                self._writer_local.in_func = True
                result = func(conn)
                if future is not None and not future.cancelled():
                    future.set_result(result)
            except Exception as exc:  # noqa: BLE001 - 写线程必须吞掉异常并回传
                if future is not None and not future.cancelled():
                    future.set_exception(exc)
            finally:
                self._writer_local.in_func = False
                self._write_queue.task_done()

    def ensure_writer(self) -> None:
        with self._lock:
            if self._writer_thread is None or not self._writer_thread.is_alive():
                self._stop_event.clear()
                self._writer_thread = threading.Thread(
                    target=self._writer_loop,
                    name="sb-sqlite-writer",
                    daemon=True,
                )
                self._writer_thread.start()

    def _check_write_allowed(self) -> None:
        """迁移失败后禁止写入（v58 / T1.7）。

        结构不一致时继续写 = 数据损坏。读操作（`query`/`query_one`/`scalar`）
        不经过这里，仍可正常查看与导出。

        逃生阀仅供紧急修复：`SECOND_BRAIN_ALLOW_UNMIGRATED_WRITE=1`。
        """
        if not self._migration_error:
            return
        if os.environ.get("SECOND_BRAIN_ALLOW_UNMIGRATED_WRITE") == "1":
            return
        raise MigrationPendingError(
            "数据库结构迁移失败，写操作已暂停以保护数据。\n"
            f"原因：{self._migration_error}\n"
            "你仍可查看已有内容。请先修复数据库结构（通常需更新应用到兼容版本）；"
            "若确认要在当前结构下强制写入，设环境变量 "
            "SECOND_BRAIN_ALLOW_UNMIGRATED_WRITE=1 重启（风险自负）。"
        )

    def execute_write(self, func: Callable[[sqlite3.Connection], T]) -> Future:
        """提交一个写操作到单 writer 队列，返回 Future。

        写函数接收一个连接，需自行管理事务（默认 autocommit，多语句用 write_tx）。

        v58：writer 线程执行 func 期间**同一线程**再次进入这里 = 嵌套写。
        单 writer 线程在等自己完成 → 必然死锁，所以立刻抛错而不是挂住。
        别的线程此时提交写是正常排队，不算嵌套。
        """
        if getattr(self._writer_local, "in_func", False):
            raise NestedWriteError(
                "写函数内部又调用了 db.write()/write_tx() —— "
                "单 writer 线程会等自己完成，必然死锁。\n"
                "改法：把内层的写语句并进外层的 _run(conn) 里（同一个连接）。"
            )
        self._check_write_allowed()
        self.ensure_writer()
        future: Future = Future()
        self._write_queue.put((func, future))
        return future

    def write(self, func: Callable[[sqlite3.Connection], T], timeout: float | None = None) -> T:
        """同步执行写操作（阻塞直到完成）。

        v58：`timeout` 默认 **None（等到底）**。原来是 `timeout=120`，而超时
        抛 `TimeoutError` 时**写函数仍在 writer 线程里继续跑并会 COMMIT** ——
        调用方看到失败 → 上层重试 / 回滚 md / 告诉用户"保存失败" →
        但数据实际已落库 → md 与 DB 不一致。

        单 writer 串行 + 单人本地使用，排队不会无限长：
        **多等几秒远优于"假失败后双写"**。确需超时的调用点显式传 timeout。
        """
        return self.execute_write(func).result(timeout=timeout)

    def write_tx(self, func: Callable[[sqlite3.Connection], T]) -> T:
        """同步执行写操作，并把整个函数包在一个显式事务里。

        连接使用 autocommit（isolation_level=None），批量 executemany 若不显式
        BEGIN，会变成"每行一次提交"——5000 条索引重建会产生 5000 次 WAL 提交，
        这是重建超时的根因。批量写必须走这个方法。

        v58：`BEGIN` → `BEGIN IMMEDIATE`。deferred 事务在第一次写时才拿锁，
        锁升级失败会**立刻** SQLITE_BUSY，连接上的 `busy_timeout`（db.py:325
        设的 5000ms）对升级无效。writer 场景本来就要写，一开始就拿写锁。
        """
        def _run(conn: sqlite3.Connection) -> T:
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = func(conn)
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            conn.execute("COMMIT")
            return result

        return self.write(_run)

    # -- 读操作 -----------------------------------------------------------
    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = self.query_one(sql, params)
        return row[0] if row is not None else None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        """同步执行写 SQL（走 writer 队列，保证与其它写串行）。"""
        def _run(conn: sqlite3.Connection) -> sqlite3.Cursor:
            return conn.execute(sql, params)

        return self.write(_run)

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> None:
        rows = list(seq)

        def _run(conn: sqlite3.Connection) -> None:
            conn.executemany(sql, rows)

        self.write(_run)

    # -- 生命周期 ---------------------------------------------------------
    def close(self) -> None:
        self._stop_event.set()
        try:
            self._write_queue.put_nowait((None, None))  # type: ignore[arg-type]
        except Exception:
            pass
        if self._writer_thread is not None:
            self._writer_thread.join(timeout=5)
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None
        # WAL 落盘必须用**独立连接**：self._local 是 threading.local，
        # close() 只看得见当前线程的连接；writer 线程 join 之后锁已释放，
        # 此时 TRUNCATE 才拿得到排他锁。不做这步 -wal 会一路涨
        # （实测关闭后仍有 2.4MB），下次启动要整段重放。
        try:
            tmp = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
            try:
                tmp.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                tmp.close()
        except Exception:
            pass


_db: Database | None = None
_db_lock = threading.Lock()


def get_db() -> Database:
    global _db
    if _db is None:
        with _db_lock:
            if _db is None:
                _db = Database()
    return _db


def reset_db() -> None:
    """测试用：重置单例。"""
    global _db
    with _db_lock:
        if _db is not None:
            _db.close()
        _db = None
