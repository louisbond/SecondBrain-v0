"""数据库迁移（幂等）。

每个迁移在 `schema_migrations` 表留一行；已应用的不会重复执行。
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable

logger = logging.getLogger(__name__)

# 版本 → 迁移函数
MIGRATIONS: list[tuple[str, Callable[[sqlite3.Connection], None]]] = []


def register(version: str):
    def deco(fn: Callable[[sqlite3.Connection], None]):
        MIGRATIONS.append((version, fn))
        return fn

    return deco


@register("2026-11-03-partitions-tree")
def _partitions_tree(conn: sqlite3.Connection) -> None:
    """分区表树化：去掉 name 全局唯一，加 parent_id / level / path。

    旧表里 name 有 UNIQUE 约束（表级），要改成「父+名」唯一必须重建表。
    id 保持不变，note_partitions 的外键引用不会断。
    """
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(partitions)").fetchall()}
    if "parent_id" in cols:
        return  # 已是新结构

    conn.execute(
        "CREATE TABLE partitions_new ("
        " id INTEGER PRIMARY KEY,"
        " name TEXT NOT NULL,"
        " parent_id INTEGER REFERENCES partitions(id) ON DELETE CASCADE,"
        " level INTEGER NOT NULL DEFAULT 1,"
        " path TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "INSERT INTO partitions_new(id, name, parent_id, level, path) "
        "SELECT id, name, NULL, 1, name FROM partitions"
    )
    conn.execute("DROP TABLE partitions")
    conn.execute("ALTER TABLE partitions_new RENAME TO partitions")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_partitions_parent ON partitions(parent_id)"
    )


@register("2026-11-03-deleted-templates")
def _deleted_templates(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS deleted_templates ("
        " name TEXT PRIMARY KEY,"
        " deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )


@register("2026-11-06-items-media-url")
def _items_media_url(conn: sqlite3.Connection) -> None:
    """items 补 media_url：短视频解析出的直链 / 用户上传的本地视频路径。

    以前解析器拿到 video_url 只塞进 extra 就丢了，ASR 仍拿原始分享链接去跑
    yt-dlp（抖音要登录、快手短链常失效），于是口播台词永远转不出来。
    """
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    if "media_url" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN media_url TEXT")


@register("2026-11-07-media-audio-archive")
def _media_audio_archive(conn: sqlite3.Connection) -> None:
    """音频归档 + 文件来源 + 进度文字。

    **为什么要存音频**：文本是降维产物，语气/停顿/重音/情绪全丢了。
    MP3 是「人耳复核」的唯一载体，也是换模型重转写的原料。
    无论来源是视频直链还是用户上传的本地文件，最终都统一成
    `media_dir/audio/<audio_hash>.mp3`。

    **为什么要 source_kind**：以前 source_url 是唯一锚点，纯文件入库
    只能造假链接。分成 url / file / paste 三类之后，本地文件用
    sha256 做锚点（改名、移动、删原片都不影响溯源）。

    **jobs.message**：进度条只有百分比时，用户看到 45% 卡两分钟
    完全不知道在干什么。这一列放「识别语音 3/13 段 · 预计还需 1m40s」
    这类实时文字。
    """
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    for name, decl in (
        ("audio_path", "TEXT"),  # 归档 MP3 的绝对路径
        ("audio_hash", "TEXT"),  # MP3 的 sha256（内容寻址 + 去重）
        ("audio_ms", "INTEGER"),  # 时长毫秒（进度 ETA 靠它算）
        ("source_kind", "TEXT"),  # url / file / paste
        ("source_name", "TEXT"),  # 原始文件名（文件来源时）
        ("source_path", "TEXT"),  # 原始文件在用户机器上的位置（仅供参考）
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")

    job_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "message" not in job_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN message TEXT")

    # 音频哈希要去重：同一个视频从 URL 下载和用户上传，抽出的 MP3 相同。
    # 不建 UNIQUE —— 一条素材可能先失败后补，留空值也是常态。
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_items_audio_hash ON items(audio_hash)"
    )


@register("2026-11-03-items-processed-path")
def _items_processed_path(conn: sqlite3.Connection) -> None:
    """items 表补 processed_path（条目入库后能查到 B 层产物在哪）。"""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    if "processed_path" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN processed_path TEXT")


@register("2026-11-09-items-collect-audio")
def _items_collect_audio(conn: sqlite3.Connection) -> None:
    """items 补 collect_audio：采集时是否强制下载音频转写。

    默认只抓文本（标题/简介）；勾选「采集音频」后，即使文本够长也
    下载视频直链抽音频做 ASR，把口播台词和 MP3 一起归档。
    """
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    if "collect_audio" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN collect_audio INTEGER NOT NULL DEFAULT 0")


@register("2026-11-19-layout-prompts")
def _layout_prompts(conn: sqlite3.Connection) -> None:
    """排版提示词表 + items 补 layout_text（v48）。

    排版提示词是对**采集到的原始文字**做基础整理用的提示词，
    与「解析模板」（parse_templates，用于加工区的 AI 总结）不是一回事，
    所以单独一张表。

    items.layout_text：排版后的结果。与 ai_summary 分开 ——
    排版只整理格式，不做内容总结，两者在界面上也分开展示。
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS layout_prompts ("
        " id INTEGER PRIMARY KEY,"
        " name TEXT UNIQUE NOT NULL,"
        " body TEXT NOT NULL DEFAULT '',"
        " builtin INTEGER NOT NULL DEFAULT 0,"
        " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,"
        " updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    if "layout_text" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN layout_text TEXT")


@register("2026-11-28-jobs-worker-token")
def _jobs_worker_token(conn: sqlite3.Connection) -> None:
    """jobs 补 worker_token：让"回收后重入"能被识别，并给僵尸设一条命。

    ## 现象（真实现场）

    job 33（item 7，asr）从 16:34 卡到 20:06 共 3.5 小时，`attempts=11`，
    `progress` 永远 0.43，`state=running`，**没有任何 last_error**。
    而同一 URL 手动跑 `asr_service.transcribe()` 152 秒就出 3795 字 ——
    卡的不是引擎，是队列。

    ## 根因

    `reclaim_stale_running()` 只把 `jobs.state` 改回 pending，而 handler
    是通过 `ThreadPoolExecutor.submit` 跑的，**改数据库状态完全动不了那个
    线程**。于是三步无限循环：
      1) 回收 -> pending；2) `_claim_next` 又领走 -> `attempts+1`；
      3) 原线程还在跑，继续 `set_item_stage/set_item_progress` 刷
         `updated_at` -> 看起来"还在干活" -> 30 分钟后又被回收。
    `attempts` 全项目没有任何上限，所以这个环能转到天荒地老。

    ## 这一列怎么破这个环

    领取时生成一个随机 token 写进 job。handler 的所有写回都带上 token，
    SQL 里加 `AND worker_token=?`：老线程的 token 与新领取的不一致，
    它的进度更新和终态写回**自动失效**。这样：
      · 僵尸没法再把 updated_at 刷活（回收真的生效）；
      · 僵尸跑完后也无法把一条已经重跑成功的 job 改成 done/failed。
    """
    job_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "worker_token" not in job_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN worker_token TEXT")


@register("2026-11-28-jobs-attempt-started")
def _jobs_attempt_started(conn: sqlite3.Connection) -> None:
    """jobs 补 attempt_started_at：区分"本次尝试跑了多久"与"这个 job 存在多久"。

    ## 现象（前端实测反馈）

    用户看到任务栏写着 `⏱ 3:29:07`。那是 `created_at` 到现在的差 ——
    而这条 job 被 reclaim 重试了 11 次，3 个半小时是**累加**的。
    用户的理解必然是"跑一个转写跑了 3.5 小时"，于是以为程序烂了。

    ## 影响的不只是文案

    `workbench_service._stage_progress` 在任务没报进度时用时长估算百分比：
        `ratio = min(0.8, elapsed / 45.0)`
    卡住的 job 算出来恒等于 0.8 —— 进度条**假装快完成了**。
    这比"显示 0"更糟：用户会一直等下去，而不是去点重试。

    ## 为什么加列而不是重置 created_at

    `created_at` 回答的是"这个 job 什么时候诞生的"，对排查
    （以及"这条素材排队等了多久"）有用，不能丢。两个问题要两个字段。
    """
    job_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "attempt_started_at" not in job_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN attempt_started_at TIMESTAMP")
        # 老数据回填：running 的按 updated_at（最后一次写库，最接近真实开始），
        # 其余留空 —— 空的语义就是"没有正在进行的尝试"，`_elapsed_of` 会
        # 退回 created_at（历史 job 的"总存在时长"仍可显示）。
        conn.execute(
            "UPDATE jobs SET attempt_started_at = updated_at "
            "WHERE state='running' AND attempt_started_at IS NULL"
        )


def _snapshot_before_migration(conn: sqlite3.Connection) -> None:
    """迁移前给数据库拍一份快照（v58 / T1.6）。

    仅在有待应用迁移时调用 —— 正常启动零开销。
    失败只 warning 不阻止迁移：快照是兜底，不是迁移的前提。
    """
    from datetime import datetime
    from pathlib import Path

    try:
        db_path = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        backup_dir = db_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = backup_dir / f"pre-migration-{stamp}.db"
        # VACUUM INTO 在事务外执行；这里还没 BEGIN（调用点在循环之前）
        conn.execute(f"VACUUM INTO '{dst.as_posix()}'")
        logger.warning("迁移前已备份数据库 → %s", dst)
    except Exception as exc:  # noqa: BLE001 - 备份失败不该阻止迁移
        logger.warning("迁移前快照失败（继续迁移，但没有回滚兜底）：%s", exc)


def run_migrations(conn: sqlite3.Connection) -> list[str]:
    """执行未应用的迁移，返回本次应用的版本列表（v58：per-migration 事务）。

    ## 为什么要事务

    原来在 autocommit 连接上逐条执行，`_partitions_tree` 的
    `CREATE → INSERT → DROP TABLE partitions → RENAME` 若在中途失败，
    `DROP TABLE` 已经提交 —— partitions 表永久丢失，且版本没记上，
    下次启动重跑再失败。**SQLite 的 DDL（DROP/RENAME/ALTER）完全在事务内，
    没有 MySQL 那种隐式提交**，所以包事务能真正回滚。

    ## 为什么 per-migration 而不是整体一个事务

    后面的迁移依赖前面的结果（如 `_note_relations_unique` 先去重再建唯一
    索引）。若整体一个事务，某一步失败后回滚到起点，但因为版本表也没记，
    下次启动会**重复执行**那些已经成功过的破坏性 DELETE —— 顺序就乱了。
    per-migration + 失败即停：成功的已提交并记录，失败的那条整体回滚。

    ## BEGIN IMMEDIATE 而非 BEGIN

    deferred 事务在第一次写时才拿锁，锁升级失败会**立刻** SQLITE_BUSY，
    `busy_timeout` 对升级无效。迁移本来就要写，一开始就拿写锁。
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version TEXT PRIMARY KEY,"
        " applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    applied = {
        str(r[0])
        for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    pending = [(v, fn) for v, fn in MIGRATIONS if v not in applied]
    if not pending:
        return []  # 正常启动零开销

    _snapshot_before_migration(conn)

    done: list[str] = []
    for version, fn in pending:
        conn.execute("BEGIN IMMEDIATE")
        try:
            fn(conn)
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version) VALUES(?)", (version,)
            )
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - ROLLBACK 失败也要保留原始异常
                pass
            logger.error("迁移 %s 失败，已回滚该步；后续迁移不再执行", version, exc_info=True)
            raise  # 失败即停 —— 后续迁移可能依赖这一步的结构
        done.append(version)
    return done


@register("2026-11-28-items-content-warning")
def _items_content_warning(conn: sqlite3.Connection) -> None:
    """items 补 `content_warning`：内容提取不完整时的提示文案。

    ## 为什么需要（用户 2026-11-28）

    原话：「内容提取不完整的要有记号作为提示」。

    真实场景：B 站字幕接口对同一视频返回 0 / 377 / 2592 字三种结果。
    377 字那次**不是空**——`is_placeholder_text` 判不出来（它只挡纯占位），
    但相对 13 分钟视频只有 29 字/分钟，实际漏了 85%。用户拿到这样一条
    笔记，界面没有任何提示，只能自己点开发现"怎么这么短"。

    ## 为什么存库而不是每次现算

    `incomplete_reason()` 需要音频时长（`audio_ms`），而时长可能在
    「保留音频」关闭后被清掉（`_drop_audio_if_not_requested`）。
    现算会得到"拿不到时长 → 不判"的假阴性。存下来才稳定。

    存的是**给人看的文案**，不是布尔值：界面直接显示，不用再拼一遍。
    空串 / NULL 表示正常。
    """
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    if "content_warning" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN content_warning TEXT")


@register("2026-11-29-note-relations-unique")
def _note_relations_unique(conn: sqlite3.Connection) -> None:
    """`note_partitions` / `note_tags` 补唯一约束，并清掉历史重复行。

    ## 现象（用户 2026-11-29 实测）

    分区落地迁移后，真实库里出现：

        note_partitions 总行数: 10
        去重后:                1        ← 同一篇笔记挂了同一个分区 10 次

    ## 根因不是写入点写错了

    所有写入点**早就都是 `INSERT OR IGNORE` 了**
    （`index_service` / `notes_service` / `review_service` / `tag_service`）。
    但这两张表**从来没有唯一约束** ——

        sqlite> PRAGMA table_info(note_partitions);
        note_id INTEGER
        partition_id INTEGER          ← 没有 PK、没有 UNIQUE

    在**没有唯一约束**的表上，`INSERT OR IGNORE` 等价于普通 `INSERT`
    （没有约束可违反，自然没什么可忽略）。所以那个"幂等"写法一直是
    **假保护**：代码看着安全，实际每插一次就多一行。

    ## 后果不只是脏数据

      · 按分区搜索会命中同一篇 N 次（用户看到重复条目）
      · 图谱里该分区节点的 `cnt` 被放大 N 倍
        （`graph_service` 用 `SELECT COUNT(*) FROM note_partitions`）
      · 分区笔记数统计虚高

    ## 修法顺序不能反

    1. **先删重复**（保留最小 rowid）—— 表上有重复时建唯一索引会直接失败
    2. **再建 UNIQUE INDEX** —— 之后 `INSERT OR IGNORE` 才真的幂等

    两张表同样处理。`PRAGMA table_info` 看不出唯一索引，用
    `sqlite_master` 查（这个迁移要能重复执行而不报错）。

    保留最小 rowid 而不是"随便留一条"：rowid 小的是先插入的，
    语义上更接近"这条关系第一次被建立"。
    """
    # ---- note_partitions ----
    dup = conn.execute(
        "SELECT COUNT(*) FROM note_partitions"
    ).fetchone()[0]
    conn.execute(
        "DELETE FROM note_partitions WHERE rowid NOT IN "
        "(SELECT MIN(rowid) FROM note_partitions GROUP BY note_id, partition_id)"
    )
    kept = conn.execute("SELECT COUNT(*) FROM note_partitions").fetchone()[0]
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_note_partitions_uniq "
        "ON note_partitions(note_id, partition_id)"
    )
    if dup != kept:
        logger.info("note_partitions 去重：%s → %s 行", dup, kept)

    # ---- note_tags（同一处代码模式，同样没有约束）----
    dup_t = conn.execute("SELECT COUNT(*) FROM note_tags").fetchone()[0]
    conn.execute(
        "DELETE FROM note_tags WHERE rowid NOT IN "
        "(SELECT MIN(rowid) FROM note_tags GROUP BY note_id, tag_id)"
    )
    kept_t = conn.execute("SELECT COUNT(*) FROM note_tags").fetchone()[0]
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_note_tags_uniq "
        "ON note_tags(note_id, tag_id)"
    )
    if dup_t != kept_t:
        logger.info("note_tags 去重：%s → %s 行", dup_t, kept_t)


@register("2026-12-04-query-indexes")
def _query_indexes(conn: sqlite3.Connection) -> None:
    """v58 / T2.5：补三个高频查询缺失的索引。

    · ai_suggestions.note_path —— review_service / pipeline / items 里
      全部按 note_path 查，之前每次全表扫。
    · items.inbox_path / processed_path —— 去重与按路径反查用。
      ingest_service 里的 REPLACE(inbox_path,'\\','/') 仍非 sargable，
      但「精确等值」那些查询能走索引。
    """
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sugg_note_path "
        "ON ai_suggestions(note_path)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_items_inbox_path "
        "ON items(inbox_path)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_items_processed_path "
        "ON items(processed_path)"
    )
