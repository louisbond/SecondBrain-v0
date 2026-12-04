"""从 md 文件抢救 items 表记录（P1）。

## 为什么需要这个脚本

`/api/settings/reindex` 的 `reindex_all()` 只重建 **notes / links / FTS /
note_tags / note_partitions** 五张表 —— 它扫的是 vault 里的 md，重建的是
「笔记索引」。而 `items` 表（采集条目：source_url / raw_text / status /
audio_hash / ai_summary / 审阅队列状态）**没有任何重建入口**。

后果：如果 `data/secondbrain.db` 丢了或坏了，把 md 放回去再点「重建索引」，
笔记能回来，但**采集队列全空** —— 界面上的「待审阅」一条都没有，
用户会以为采集的东西全丢了。

这个脚本补的就是这个缺口：**从磁盘上的 md 反推 items 的最小可用记录**。

## 能力边界（必须诚实，不要给用户假象）

能从 md 的 frontmatter 恢复：
    source_url, platform, captured_at, extractor, asr, status, title, inbox_path

**恢复不了**（md 里没有这些信息，或只有部分）：
    ai_summary, ai_summary_type, ai_model   —— AI 加工产物
    audio_hash, audio_ms, audio_path        —— 音频归档元数据（audio_file 有，hash 未必）
    layout_text                             —— 加工后的正文
    embeddings                              —— 向量（需要重跑嵌入）
    jobs                                    —— 任务历史（含失败原因）
    error_reason, error_detail              —— 失败诊断

所以本脚本产出的是「**能让你重新开始加工的最小记录**」，不是「还原到丢失前状态」。
AI 摘要要重跑，向量要重建，任务历史不可恢复。

## 安全设计

1. **默认 dry-run**：不传 `--apply` 绝对不写库，只打印将要插入什么。
2. **写前自动备份**：`--apply` 时先用 `VACUUM INTO` 出一份
   `data/backups/pre-rescue-<时间戳>.db`，失败则整个中止。
3. **只插不改**：已存在同 `source_url` 的记录一律跳过，绝不 UPDATE 覆盖现有数据。
4. **跳过占位/测试 md**：正文是「（等待本地视频转写）」或 title 含「删除测试」
   这类空壳不插 —— 往库里塞垃圾比不恢复更糟。

## 跑法

    # 先看会给库里加什么（默认，不写）
    python scripts/rescue_items_from_md.py --db <path>

    # 确认后真写（会先自动备份）
    python scripts/rescue_items_from_md.py --db <path> --apply

    # 指定扫描位置（默认真实部署目录）
    python scripts/rescue_items_from_md.py --db X --review-dir Y --vault Z --apply
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path

# ------------------------------------------------------------------ 默认路径

def _find_deploy() -> Path:
    """找已安装的 SecondBrain（v58）。

    原来是硬编码 D 盘。用户是双系统：D 是另一个系统的写法，当前系统
    数据在 E 盘。抢救工具在真出事时必须能找到库，不能因为盘符写死就失败。
    """
    import os

    env = os.environ.get("SECOND_BRAIN_APP", "").strip()
    if env and Path(env).is_dir():
        return Path(env)
    for drive in "EDFGHIJKLMNOPQRSTUVWXYZ":
        p = Path(f"{drive}:/AllDocument666/Systems666/SecondBrain")
        if (p / "SecondBrain.exe").is_file():
            return p
    return Path("E:/AllDocument666/Systems666/SecondBrain")


DEPLOY = _find_deploy()
DEFAULT_DB = DEPLOY / "data" / "secondbrain.db"
DEFAULT_REVIEW = DEPLOY / "data" / "cache" / "review"

def _find_vault(deploy: Path) -> Path:
    """vault 优先读配置，其次按同名目录探测。"""
    import os

    env = os.environ.get("SECOND_BRAIN_VAULT", "").strip()
    if env and Path(env).is_dir():
        return Path(env)
    for drive in "EDFGHIJKLMNOPQRSTUVWXYZ":
        p = Path(f"{drive}:/AllDocument666/Systems666/ChaoNaoKu")
        if p.is_dir():
            return p
    return deploy.parent / "ChaoNaoKu"


DEFAULT_VAULT = _find_vault(DEPLOY)

#: vault 下被视为「采集条目」的层（A 层原文与 B 层成品）。
#: C 层 `03_Notes` 是用户原创笔记、D 层 `_reports` 是周报，都不产生 items。
CAPTURE_LAYERS = ("01_Inbox", "02_Processed")

FRONTMATTER = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n", re.S)

#: 正文是这些内容的 md 不是真实采集结果，不该进库。
#:
#: **比对前会抹掉括号与空白**（见 `_flatten`），所以不必穷举全半角组合。
#:
#: 2026-11-27 修正：原来这里逐字面列了 4 条（全角 + 全半角各一条），
#: 实测漏掉 6 个形态 —— 全半角**混用**的两种（`(等待…）` / `（等待…)`）
#: 判不出来，因为 `（` 是 U+FF08、`(` 是 U+0028，是不同字符。
#: 同时缺了产品代码里另外三类占位的出处：
#:   · `bilibili.py:146`              「（本视频确实没有字幕，正文仅为简介）」
#:   · `inbox_doc.PLACEHOLDER_PENDING`「（尚未取到字幕/正文）」
#:   · `inbox_doc._PLACEHOLDER_TEXTS` 「（未获取到字幕：B 站要求登录态才返回字幕列表）」
#: 这些若进了库就是永远没内容的空壳。现在只列文案本体，括号形态交给
#: `_flatten` 归一化处理，以后加新文案也不会再漏混用。
PLACEHOLDER_BODIES = (
    "等待本地视频转写",
    "本视频确实没有字幕，正文仅为简介",
    "未获取到字幕：B 站要求登录态才返回字幕列表",
    "尚未取到字幕/正文",
    "正文A正文A",
    "正文B正文B",
)

#: 归一化时抹掉的字符：各种括号 + 所有空白。
#:
#: 为什么要抹：占位文案的括号是**全半角混用**的雷区。穷举
#: `（…）`、`(…)`、`(…）`、`（…)` 四种组合既啰嗦又容易漏（我就漏了两种）。
#: 抹掉后只比文字本体，形态怎么变都能命中。
_FLATTEN_RE = re.compile(r"[（）()\[\]【】〔〕「」『』\s]+")


def _flatten(text: str) -> str:
    """抹掉括号与空白，只留文字本体，用于占位文案比对。"""
    return _FLATTEN_RE.sub("", text or "")

#: 正文有效长度低于这个数、且不含中文/字母时，视为空壳。
#:
#: **为什么不能只靠 PLACEHOLDER_BODIES**：那是字符串匹配，占位文案一改
#: （比如以后写成"转写中…"）就漏了。这里加一道结构化判据兜底。
#: 阈值 40 的依据：实测最短的真实正文是 1097 字符（B 站简介），
#: 而空壳都是 < 300 字符的占位话术，两者差一个数量级，取中间偏下无风险。
MIN_REAL_BODY_CHARS = 40

#: title 含这些词的 md 是测试产物。
TEST_TITLE_MARKERS = ("删除测试", "de1ete", "测试A", "测试B", "测试C")

VALID_STATUS = {
    "queued",
    "extracting",
    "extracted",
    "extract_failed",
    "ai_processing",
    "ai_failed",
    "pending_review",
    "reviewed",
}


# ------------------------------------------------------------------ 解析


def parse_frontmatter(text: str) -> dict[str, str]:
    """把关卡之间的 `key: value` 拆成 dict。YAML 的列表/多行值这里不管。"""
    m = FRONTMATTER.match(text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def body_of(text: str) -> str:
    """去掉 frontmatter 后的正文。"""
    m = FRONTMATTER.match(text)
    return text[m.end() :] if m else text


def is_placeholder(body: str) -> bool:
    """这条 md 的正文是不是明确的「占位符」空壳。

    与「正文为空」严格区分，两者处理方式不同：

      · `（等待本地视频转写）` → **占位符**。上传后从没转写成功，
        放进库只会多一条永远没内容的空壳 → 跳过。
      · 抽出正文后完全空（如 B 站字幕取不到，`## 字幕/正文全文`
        下面什么都没有）→ **空正文**。采集确实跑过，只是没拿到内容 →
        保留记录但 status 压回 `queued`，让用户重新采集。

    判定必须基于**抽出后的正文**，不能用整个 `body`：
    `视频1.md` 的文件正文里有 `# 原始内容：视频1` 这行标题，
    整段 `strip()` 后非空，会被误判成"有内容"。
    """
    extracted = extract_raw_text(body).strip()
    if not extracted:
        return False  # 空 ≠ 占位符，交给调用方按 queued 处理

    # 判据一：命中已知占位文案。
    #
    # 两边都 `_flatten` 再比 —— 抹掉括号与空白，这样全半角混用的
    # `(等待…）`、`（等待…)` 也能命中（2026-11-27 实测漏过这两种）。
    if len(extracted) < 400:
        flat = _flatten(extracted)
        if any(_flatten(marker) in flat for marker in PLACEHOLDER_BODIES):
            return True

    # 判据二（兜底）：短得不像真正文，且没有任何实质字符。
    # 真实正文最短实测 1097 字符，空壳都 < 300，中间差一个数量级。
    if len(extracted) < MIN_REAL_BODY_CHARS:
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in extracted)
        has_word = any(ch.isalnum() for ch in extracted)
        # 有中文但极短（如"暂无"）也算空壳；纯标点/空白更算
        if not (has_cjk and len(extracted) >= 10) and not (
            has_word and len(extracted) >= 20
        ):
            return True
    return False


def looks_like_test(fm: dict[str, str], path: Path) -> bool:
    """测试产物的两个特征：title 关键词、文件名里的 de1ete。"""
    title = fm.get("title", "")
    blob = f"{title} {path.name}"
    return any(marker in blob for marker in TEST_TITLE_MARKERS)


def extract_raw_text(body: str) -> str:
    """从正文里抠出「字幕/正文全文」那一段。

    A 层 md 的结构固定：
        # 原始内容：<标题>
        ## 字幕/正文全文
        <正文...>
        ## 来源
        <url>
    取不到就退回整段正文（去掉标题行）。
    """
    m = re.search(r"^##\s*字幕/正文全文\s*$(.*?)(?:^##\s|\Z)", body, re.M | re.S)
    if m:
        return m.group(1).strip()
    # 退回：去掉第一行 markdown 标题
    lines = [ln for ln in body.splitlines() if not ln.startswith("# ")]
    return "\n".join(lines).strip()


def title_from_body(body: str) -> str:
    """从 `# 原始内容：<标题>` 那一行取标题。

    **不要从文件名取**：文件名是 `<日期>-<标题>.md`，直接当 title 会带
    `2026-11-27-` 前缀，与库里原本的 title 对不上（实测库里是
    `原来世间只有一门学科`，文件名是 `2026-11-27-原来世间只有一门学科.md`）。
    """
    m = re.search(r"^#\s*原始内容[：:]\s*(.+?)\s*$", body, re.M)
    if m:
        return m.group(1).strip()
    return ""


def strip_date_prefix(stem: str) -> str:
    """文件名兜底：去掉 `YYYY-MM-DD-` 前缀。"""
    return re.sub(r"^\d{4}-\d{2}-\d{2}-", "", stem)


def infer_status(fm: dict[str, str], raw_text: str) -> str:
    """按 frontmatter 推断 items.status。

    注意 md 的 `status` 和 items 的 `status` 不是同一套枚举：
      · md 里的 `status: extracted` 表示「正文已抽出来」
      · items 的 `extracted` 表示采集完成待加工
    两者在这里恰好同名同义，但 md 的 `status` 可能缺失，所以要有兜底。
    """
    raw = fm.get("status", "").strip()
    if raw in VALID_STATUS:
        return raw
    # md 没有 status：有正文就算 extracted，没正文算 queued
    return "extracted" if raw_text else "queued"


def collect_candidates(
    review_dir: Path | None,
    vault: Path | None,
) -> list[dict[str, str | int]]:
    """扫 review 暂存区 + vault 采集层，返回候选记录。"""
    roots: list[Path] = []
    if review_dir and review_dir.is_dir():
        roots.append(review_dir)
    if vault:
        for layer in CAPTURE_LAYERS:
            d = vault / layer
            if d.is_dir():
                roots.append(d)

    seen_urls: set[str] = set()
    out: list[dict[str, str | int]] = []
    skipped: list[tuple[Path, str]] = []

    for root in roots:
        for md in sorted(root.rglob("*.md")):
            try:
                text = md.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                skipped.append((md, f"读取失败：{exc}"))
                continue

            fm = parse_frontmatter(text)
            source_url = fm.get("source_url", "").strip()
            if not source_url:
                skipped.append((md, "frontmatter 无 source_url"))
                continue

            if looks_like_test(fm, md):
                skipped.append((md, "疑似测试产物"))
                continue

            body = body_of(text)
            if is_placeholder(body):
                skipped.append((md, "正文是占位符"))
                continue

            if source_url in seen_urls:
                skipped.append((md, "同一 source_url 已扫到（重复文件）"))
                continue
            seen_urls.add(source_url)

            raw_text = extract_raw_text(body)
            # **正文空不丢弃**：`原来世间只有一门学科.md` 就是这种情况 ——
            # frontmatter 齐全但「字幕/正文全文」下面是空的（那次采集没拿到正文，
            # 库里对应 status 停在 `extracting`）。丢掉这条等于连"采过这个链接"
            # 的事实一起丢了；用户重新采集会更方便，所以保留记录但把 status
            # 压回 `queued`，绝不冒充 `extracted`。
            if not raw_text:
                placeholder_note = "（正文为空，需重新采集）"
                raw_text = placeholder_note
                force_status = "queued"
            else:
                force_status = ""

            asr = fm.get("asr", "false").strip().lower() in {"true", "1", "yes"}

            out.append(
                {
                    "source_url": source_url,
                    "platform": fm.get("platform", "") or None,
                    # 标题优先从 `# 原始内容：<标题>` 取，其次文件名去掉日期前缀。
                    # 直接用 md.stem 会带上 `2026-11-27-` 前缀，与库里对不上。
                    "title": title_from_body(body)
                    or fm.get("title", "")
                    or strip_date_prefix(md.stem),
                    "status": force_status or infer_status(fm, raw_text),
                    "extractor": fm.get("extractor", "") or None,
                    "asr": 1 if asr else 0,
                    "inbox_path": md.as_posix(),
                    "raw_text": raw_text,
                    "created_at": fm.get("captured_at", "")
                    or datetime.fromtimestamp(md.stat().st_mtime).isoformat(
                        timespec="seconds"
                    ),
                }
            )

    for path, reason in skipped:
        print(f"  [跳过] {reason:28} {path.name}")
    return out


# ------------------------------------------------------------------ 数据库


def vacuum_into(src: Path, target: Path) -> None:
    """用 VACUUM INTO 出一份自洽快照（不依赖 -wal 是否已落盘）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=10.0)
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
    finally:
        conn.close()


def existing_urls(db: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return {str(r[0]) for r in conn.execute("select source_url from items")}
    finally:
        conn.close()


def insert_items(db: Path, records: list[dict[str, str | int]]) -> int:
    """只 INSERT 新记录。已存在同 source_url 的跳过（不 UPDATE）。"""
    if not records:
        return 0
    cols = [
        "source_url",
        "platform",
        "title",
        "status",
        "extractor",
        "asr",
        "inbox_path",
        "raw_text",
        "created_at",
    ]
    sql = (
        f"INSERT INTO items({','.join(cols)}) "
        f"VALUES({','.join('?' for _ in cols)})"
    )
    conn = sqlite3.connect(str(db), timeout=10.0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        n = 0
        for rec in records:
            conn.execute(sql, [rec.get(c) for c in cols])
            n += 1
        conn.execute("COMMIT")
        return n
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


# ------------------------------------------------------------------ 主流程


def main() -> int:
    ap = argparse.ArgumentParser(
        description="从 md 反推 items 表记录（默认 dry-run）"
    )
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="目标数据库")
    ap.add_argument("--review-dir", type=Path, default=DEFAULT_REVIEW)
    ap.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    ap.add_argument(
        "--apply",
        action="store_true",
        help="真的写库（不传 = 只预览）。写前会自动 VACUUM INTO 备份。",
    )
    args = ap.parse_args()

    db: Path = args.db
    if not db.is_file():
        print(f"[FAIL] 数据库不存在：{db}")
        return 1

    print("=" * 72)
    print(f"数据库   : {db}")
    print(f"review   : {args.review_dir}")
    print(f"vault    : {args.vault}（只扫 {'/'.join(CAPTURE_LAYERS)}）")
    print(f"模式     : {'APPLY（会写库）' if args.apply else 'DRY-RUN（不写任何东西）'}")
    print("=" * 72)
    print()

    print("扫描 md：")
    candidates = collect_candidates(args.review_dir, args.vault)
    print()

    have = existing_urls(db)
    new = [r for r in candidates if str(r["source_url"]) not in have]
    dup = len(candidates) - len(new)

    print(f"可抢救记录 {len(candidates)} 条：已有 {dup} 条（跳过），待插入 {len(new)} 条")
    print()
    if new:
        print(f"{'#':>3} {'status':12} {'platform':9} {'bytes':>7}  title")
        print("-" * 72)
        for i, rec in enumerate(new, 1):
            print(
                f"{i:>3} {rec['status']:12} {(rec['platform'] or '-'):9} "
                f"{len(str(rec['raw_text'])):>7}  {str(rec['title'])[:34]}"
            )
        print()

    if not args.apply:
        print("DRY-RUN 结束，没有写库。确认无误后加 --apply 执行。")
        print()
        print("提醒：本脚本只能恢复 source_url/platform/title/status/extractor/")
        print("      asr/inbox_path/raw_text/created_at。AI 摘要、音频 hash、")
        print("      向量、任务历史无法从 md 恢复，需重跑。")
        return 0

    if not new:
        print("没有需要插入的记录，未做任何写操作。")
        return 0

    # --apply：先备份
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = db.parent / "backups" / f"pre-rescue-{stamp}.db"
    print(f"写前备份 → {backup}")
    try:
        vacuum_into(db, backup)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 备份失败，中止（未写库）：{exc}")
        return 1
    if not backup.is_file() or backup.stat().st_size == 0:
        print("[FAIL] 备份文件为空，中止（未写库）")
        return 1
    print(f"[OK] 备份完成：{backup.stat().st_size} 字节")
    print()

    try:
        n = insert_items(db, new)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 写入失败：{exc}")
        print(f"       库未改动（事务已回滚）。备份仍在：{backup}")
        return 1

    print(f"[OK] 已插入 {n} 条记录")
    print()
    print("下一步（脚本不做，需你在界面或 API 触发）：")
    print("  1. POST /api/settings/reindex       重建 notes/links/FTS")
    print("  2. POST /api/settings/embeddings/rebuild  重建向量")
    print("  3. AI 摘要需重新生成（原摘要不在 md 里）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
