"""对比 unicode61 / trigram / bigram 三种分词方案的中文检索效果。

**只读真实库，不改原数据**：先复制 db 到 %TEMP%，在副本上重建 FTS 表再对比。

用法：
    python tests/_compare_tokenizers.py
    python tests/_compare_tokenizers.py --keep   # 保留临时副本便于排查
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
SRC_DB = REAL_HOME / "data" / "secondbrain.db"

#: 测试查询：覆盖「中文子串 / 中文词 / 英文 / 虚构词 / 短词」
QUERIES = [
    ("这是", "中文常见子串（unicode61 的致命短板）"),
    ("洁癖", "正文里的实词"),
    ("赵长鹏", "标题里的专名"),
    ("老板翻台", "多词组合"),
    ("翻台", "单词"),
    ("Orange", "英文 / 文件名片段"),
    ("zzz不存在的词qqq", "虚构词（应返回极少结果）"),
    ("鹏", "单字"),
    ("我的3位", "数字混排"),
    ("神经", "正文片段"),
]

#: 与生产代码一致的 BM25 列权重（title/summary/manuscript/body/tags）
BM25_WEIGHTS = (10.0, 4.0, 3.0, 1.0, 6.0, 0.0, 0.0, 0.0)


def copy_db(dst_dir: Path) -> Path:
    """把真实库（含 WAL）完整复制到临时目录。"""
    dst = dst_dir / "secondbrain.db"
    shutil.copy2(SRC_DB, dst)
    for suffix in ("-wal", "-shm"):
        p = Path(str(SRC_DB) + suffix)
        if p.exists():
            shutil.copy2(p, str(dst) + suffix)
    return dst


def make_fts(con: sqlite3.Connection, tokenizer: str) -> int:
    """按指定分词器重建 notes_fts 并灌入数据。"""
    con.execute("DROP TABLE IF EXISTS notes_fts_cmp")
    con.execute(
        "CREATE VIRTUAL TABLE notes_fts_cmp USING fts5("
        "title, summary, manuscript, body, tags, "
        f"level UNINDEXED, note_path UNINDEXED, snippet_src UNINDEXED, "
        f"tokenize='{tokenizer}')"
    )
    # 从现有 notes_fts 读内容。
    #
    # **关键区别**：现有 notes_fts 里存的是**预切分的 token**（空格连接），
    # 这是生产代码的做法（`fts_payload` = " ".join(tokenize(text))）。
    #   · unicode61 组：原样灌入预切分 token —— 与生产一致
    #   · trigram  组：需要**还原成连续文本**再灌，否则 trigram 会二次切分
    #     把已经断开的 token 边界打乱，效果必错（我第一版就这么错了）
    src = con.execute(
        "SELECT title, summary, manuscript, body, tags, level, note_path, snippet_src "
        "FROM notes_fts"
    ).fetchall()

    def restore(t: str) -> str:
        """把空格连接的 token 还原成连续文本（供 trigram 用）。"""
        if not t:
            return ""
        # 去掉 token 之间的空格，恢复连续中文
        return t.replace(" ", "")

    if tokenizer == "trigram":
        rows = [
            (restore(r[0]), restore(r[1]), restore(r[2]), restore(r[3]),
             restore(r[4]), r[5], r[6], restore(r[7]))
            for r in src
        ]
    else:
        rows = src

    con.executemany(
        "INSERT INTO notes_fts_cmp(title, summary, manuscript, body, tags, "
        "level, note_path, snippet_src) VALUES(?,?,?,?,?,?,?,?)",
        rows,
    )
    con.commit()
    return len(rows)


def build_match(query: str, mode: str) -> str:
    """构造 MATCH 表达式。

    mode:
      raw      —— 直接把整串当一个 token（模拟 unicode61 的整词匹配）
      bigram   —— 生产代码的做法：jieba/bigram 切分后 OR
      trigram  —— trigram 分词器自己会切，这里只做转义
    """
    q = query.replace('"', " ")
    if mode == "raw":
        return f'"{q}"'
    if mode == "trigram":
        # trigram 分词器自己切，查询直接给原串
        return f'"{q}"'
    # bigram：2 字滑窗
    if len(q) <= 1:
        return f'"{q}"'
    toks = [q[i : i + 2] for i in range(len(q) - 1)]
    joiner = " AND " if mode == "bigram_and" else " OR "
    return joiner.join(f'"{t}"' for t in toks)


def run_query(con: sqlite3.Connection, match: str, limit: int = 20):
    sql = (
        "SELECT note_path, "
        "bm25(notes_fts_cmp, ?,?,?,?,?,?,?,?) AS score "
        "FROM notes_fts_cmp WHERE notes_fts_cmp MATCH ? "
        "ORDER BY score LIMIT ?"
    )
    try:
        return con.execute(sql, (*BM25_WEIGHTS, match, limit)).fetchall()
    except sqlite3.Error as e:
        return [("__ERR__", str(e))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="保留临时副本")
    args = ap.parse_args()

    if not SRC_DB.exists():
        print(f"找不到数据库：{SRC_DB}")
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="sb-tokcmp-"))
    db = copy_db(tmp)
    print(f"已复制数据库 -> {db}")
    print("（操作的是副本，原库不受影响）\n")

    con = sqlite3.connect(str(db))
    n_notes = con.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    print(f"notes 表 {n_notes} 条\n")

    # 三组对比：
    #   unicode61 + 整词匹配  —— 现状（生产代码靠 tokenizer.py 手工切才勉强能用）
    #   trigram   + trigram   —— 候选方案
    #   trigram   + bigram    —— 隔离变量：同样分词器，只改查询构造
    # 四组对比：
    #   unicode61 + raw       —— 现状（整串一个 token，靠预切分才勉强工作）
    #   unicode61 + bigram OR —— 生产代码的做法（OR 连接，会单字污染）
    #   unicode61 + bigram AND—— 候选：AND 优先，结果不足再降级 OR
    #   trigram   + trigram   —— 候选：换分词器（2 字查询是硬伤）
    configs = [
        ("unicode61", "raw"),
        ("unicode61", "bigram_or"),
        ("unicode61", "bigram_and"),
        ("trigram", "trigram"),
    ]

    results: dict[str, list] = {}
    for tokenizer, mode in configs:
        label = {
            "raw": "整词(raw)",
            "bigram_or": "bigram OR(现状)",
            "bigram_and": "bigram AND(候选)",
            "trigram": "trigram(候选)",
        }.get(mode, mode)
        t0 = time.monotonic()
        try:
            make_fts(con, tokenizer)
        except sqlite3.Error as e:
            print(f"[{label}] 建表失败: {e}\n")
            results[label] = [(-1, f"建表失败:{e}")] * len(QUERIES)
            continue
        build_ms = (time.monotonic() - t0) * 1000
        size = con.execute(
            "SELECT SUM(pgsize) FROM dbstat WHERE name LIKE 'notes_fts_cmp%'"
        ).fetchone()[0] if _has_dbstat(con) else None
        row = []
        for q, _desc in QUERIES:
            m = build_match(q, mode)
            t1 = time.monotonic()
            r = run_query(con, m)
            qms = (time.monotonic() - t1) * 1000
            row.append((len(r), qms, r[:3]))
        results[label] = row
        sz = f"，索引 {size/1024:.0f} KB" if size else ""
        print(f"[{label}] 建表+灌入 {build_ms:.0f} ms{sz}")

    print("\n" + "=" * 78)
    print("命中条数对比")
    print("=" * 88)
    header = f"{'查询':<18}{'说明':<26}"
    for label in results:
        header += f"{label[:14]:>15}"
    print(header)
    print("-" * 88)
    for i, (q, desc) in enumerate(QUERIES):
        line = f"{q[:16]:<18}{desc[:24]:<26}"
        for label in results:
            row = results[label]
            cnt = row[i][0] if i < len(row) else -1
            line += f"{cnt:>15}"
        print(line)

    print("\n" + "=" * 78)
    print("查询耗时对比 (ms)")
    print("=" * 88)
    print(header)
    print("-" * 88)
    for i, (q, desc) in enumerate(QUERIES):
        line = f"{q[:16]:<18}{desc[:24]:<26}"
        for label in results:
            row = results[label]
            ms = row[i][1] if i < len(row) else -1
            line += f"{float(ms):>15.1f}"
        print(line)

    print("\n" + "=" * 78)
    print("命中详情（前 3 条路径）")
    print("=" * 88)
    for i, (q, _d) in enumerate(QUERIES):
        print(f"\n「{q}」")
        for label in results:
            row = results[label]
            if i >= len(row):
                continue
            cnt, _ms, sample = row[i]
            names = [str(s[0]).split("/")[-1][:34] for s in sample if s[0] != "__ERR__"]
            print(f"  {label:<20} {cnt:>3} 条  {names}")

    con.close()
    if args.keep:
        print(f"\n临时副本保留在：{tmp}")
    else:
        shutil.rmtree(tmp, ignore_errors=True)
        print("\n临时副本已清理")
    return 0


def _has_dbstat(con: sqlite3.Connection) -> bool:
    try:
        con.execute("SELECT 1 FROM dbstat LIMIT 1")
        return True
    except sqlite3.Error:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
