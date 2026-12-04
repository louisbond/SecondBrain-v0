"""把已有 md 按分区搬进对应子目录（v71k 迁移脚本）。

## 为什么需要它

`partition_paths.py` 只改**新写入**的落盘位置。用户库里已有的 md 仍然
平铺在层目录里 —— 也就是说升级后拿 Obsidian 打开，看到的还是老样子。
用户对这件事的判断标准就是"换个工具打开还看不看得见结构"，
所以历史数据必须搬。

## 用法

```bash
# 1) 先看计划（不动任何文件）
.venv/Scripts/python.exe scripts/migrate_partition_dirs.py \
    --config D:/AllDocument666/Systems666/SecondBrain/config/config.toml \
    --home   D:/AllDocument666/Systems666/SecondBrain \
    --dry-run

# 2) 真跑（会先备份 vault + DB）
.venv/Scripts/python.exe scripts/migrate_partition_dirs.py \
    --config ... --home ... --apply
```

## 安全设计（每一步都能单独解释）

1. **先备份**：vault 逐文件 `copy2` 到 `<home>/data/backups/partition-migrate-<ts>/vault`，
   DB 用 `VACUUM INTO`（不是 copy 文件 —— WAL 模式下直接复制数据库文件
   会得到一个可能损坏的副本，这是 SQLite 官方明确警告的做法）。
2. **dry-run 与 apply 走同一份计划代码**：`plan()` 是纯函数，两种模式
   唯一的差别是最后是否执行。这样"试跑看到的"和"真跑的"不可能不一致。
3. **`shutil.move` 而不是 复制+删**：同盘时是 rename（原子），
   跨盘时才退化复制。复制+删在中断时会留下两份或零份。
4. **不覆盖已有文件**：目标已存在时用 `unique_path` 生成新名。
5. **每个动作都打印**，最后打印目录树 —— 迁移结果要能肉眼验证。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# 允许 `python scripts/xxx.py` 直接跑（项目根是 backend/）
_BACKEND = Path(__file__).resolve().parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


@dataclass
class Move:
    """一条迁移计划。"""

    src: Path
    dst: Path
    partitions: list[str]
    level: str


@dataclass
class Plan:
    moves: list[Move] = field(default_factory=list)
    skipped_no_partition: list[Path] = field(default_factory=list)
    skipped_out_of_scope: list[Path] = field(default_factory=list)
    conflicts: list[tuple[Path, Path]] = field(default_factory=list)


def _read_frontmatter(path: Path) -> dict:
    from app.core import vault as vault_mod

    note = vault_mod.read_note(path)
    return note.frontmatter if note else {}


def build_plan(vault_root: Path, processed_dir: str, notes_dir: str) -> Plan:
    """算出所有要搬的文件。**纯读，不动磁盘。**

    只处理 B/C 层：
    - A 层（`01_Inbox`）是"采集原文、还没分类"，那时还没有分区，不该有子目录；
    - `_reports` / `99_Archive` / `assets` 是工具产出或归档，不是分区容器。
    """
    from app.core.partition_paths import dir_for

    plan = Plan()
    for level_dir in (processed_dir, notes_dir):
        base = vault_root / level_dir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md")):
            rel_parts = path.relative_to(base).parts
            # 已经在某个子目录里 → 需要判断是不是已经对了（可能是别的工具建的目录）
            fm = _read_frontmatter(path)
            raw_parts = [str(p) for p in (fm.get("partitions") or []) if str(p).strip()]
            if not raw_parts:
                # 目录里已有的分区（用户在 Obsidian 里手工分好的），
                # 也当成一种分区信息来源，避免把它们搬回根目录
                if len(rel_parts) > 1:
                    plan.skipped_out_of_scope.append(path)
                else:
                    plan.skipped_no_partition.append(path)
                continue
            target_dir = dir_for(base, raw_parts)
            if target_dir.resolve() == path.parent.resolve():
                continue  # 已经在正确位置
            dst = target_dir / path.name
            if dst.exists():
                plan.conflicts.append((path, dst))
            plan.moves.append(
                Move(src=path, dst=dst, partitions=raw_parts, level=level_dir)
            )
    return plan


def print_plan(plan: Plan, vault_root: Path) -> None:
    print(f"\n{'=' * 70}")
    print(f"迁移计划：{len(plan.moves)} 个文件要搬")
    print(f"{'=' * 70}")
    for m in plan.moves:
        try:
            src_rel = m.src.relative_to(vault_root).as_posix()
        except ValueError:
            src_rel = str(m.src)
        try:
            dst_rel = m.dst.relative_to(vault_root).as_posix()
        except ValueError:
            dst_rel = str(m.dst)
        print(f"  {src_rel}")
        print(f"    → {dst_rel}    （分区：{'/'.join(m.partitions)}）")
    if plan.conflicts:
        print(f"\n⚠ {len(plan.conflicts)} 个目标已存在同名文件，将自动改名（不覆盖）：")
        for src, dst in plan.conflicts:
            print(f"  {src.name} → 目标已有 {dst.name}")
    if plan.skipped_no_partition:
        print(f"\n无分区、保持原位：{len(plan.skipped_no_partition)} 个")
        for p in plan.skipped_no_partition[:5]:
            print(f"  {p.name}")
        if len(plan.skipped_no_partition) > 5:
            print(f"  …… 共 {len(plan.skipped_no_partition)} 个")
    if plan.skipped_out_of_scope:
        print(f"\n已在子目录里、但 frontmatter 没有分区（用户手工目录，不动）：{len(plan.skipped_out_of_scope)} 个")
        for p in plan.skipped_out_of_scope[:5]:
            print(f"  {p}")
    print()


def backup_vault(vault_root: Path, backup_root: Path) -> int:
    """逐文件复制 vault（用 copy2，不用 bash cp 循环 —— 会被 IO 限流打断）。"""
    count = 0
    for path in vault_root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(vault_root)
        target = backup_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        count += 1
    return count


def backup_db(db_path: Path, target: Path) -> bool:
    """VACUUM INTO 备份（WAL 模式下复制文件会得到损坏副本）。"""
    if not db_path.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        conn.execute("VACUUM INTO ?", (target.as_posix(),))
    finally:
        conn.close()
    return True


def apply_plan(plan: Plan, vault_root: Path, db_path: Path) -> dict[str, int]:
    """执行计划：搬文件 + 同步 4 张表 + 改写 wiki 链接。

    **顺序很关键**：先搬文件再改库。反过来的话中途失败会在库里留下
    "指向不存在文件"的行，而界面上看不出来（文件树按磁盘扫，搜索按库里查）。
    """
    from app.core import vault as vault_mod

    # timeout=30：应用**可能正在运行**并持有写锁。SQLite 默认 5 秒就抛
    # "database is locked"，一批几十个文件搬到一半失败会留下半迁移状态
    # （文件已搬、库里路径没改）。给 30 秒让它排队，比中途炸掉安全。
    #
    # 注意：这里用的是**连接改数据**，不是替换 .db 文件 ——
    # WAL 模式下替换文件会让运行中的进程读写到不一致的两份数据。
    db = sqlite3.connect(db_path.as_posix(), timeout=30.0)
    db.row_factory = sqlite3.Row
    moved = 0
    link_fixes = 0
    try:
        for m in plan.moves:
            src, dst = m.src, m.dst
            if not src.exists():
                print(f"  [跳过] 源文件不存在：{src}")
                continue
            m.dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                dst = vault_mod.unique_path(dst.parent, dst.stem, dst.suffix)
            old_abs = src.as_posix()
            new_abs = dst.as_posix()
            shutil.move(str(src), str(new_abs))
            moved += 1

            # 4 张表都按绝对路径存（见 notes_service.delete_note 的注释）
            db.execute("UPDATE notes SET note_path=? WHERE note_path=?", (new_abs, old_abs))
            db.execute(
                "UPDATE notes_fts SET note_path=? WHERE note_path=?", (new_abs, old_abs)
            )
            db.execute(
                "UPDATE embeddings SET note_path=? WHERE note_path=?", (new_abs, old_abs)
            )
            db.execute(
                "UPDATE items SET processed_path=? WHERE processed_path=?",
                (new_abs, old_abs),
            )
            db.execute(
                "UPDATE items SET inbox_path=? WHERE inbox_path=?", (new_abs, old_abs)
            )
            # wiki 链接：Obsidian 的 [[路径]] 也要跟着改，否则搬完变死链
            link_fixes += _rewrite_wikilinks(vault_root, old_abs, new_abs)
            print(f"  [搬迁] {src.name} → {dst.relative_to(vault_root).as_posix()}")
        db.commit()
    finally:
        db.close()
    return {"moved": moved, "link_fixes": link_fixes}


def _rewrite_wikilinks(vault_root: Path, old_abs: str, new_abs: str) -> int:
    """把所有 md 里指向旧路径的 [[...]] 改成新路径。返回改了几个文件。"""
    old_rel = Path(old_abs).relative_to(vault_root).as_posix()
    new_rel = Path(new_abs).relative_to(vault_root).as_posix()
    old_noext = old_rel[:-3] if old_rel.endswith(".md") else old_rel
    new_noext = new_rel[:-3] if new_rel.endswith(".md") else new_rel
    changed = 0
    for md in vault_root.rglob("*.md"):
        try:
            text = md.read_text(encoding="utf-8")
        except OSError:
            continue
        if old_noext not in text:
            continue
        updated = text.replace(f"[[{old_noext}]]", f"[[{new_noext}]]")
        if updated != text:
            md.write_text(updated, encoding="utf-8")
            changed += 1
    return changed


def print_tree(root: Path, max_depth: int = 3) -> None:
    """打印目录树（迁移结果的肉眼证据）。"""
    print(f"\n目录树：{root}")
    for path in sorted(root.rglob("*")):
        if not path.is_dir() and path.suffix != ".md":
            continue
        try:
            depth = len(path.relative_to(root).parts)
        except ValueError:
            continue
        if depth > max_depth:
            continue
        indent = "  " * (depth - 1)
        mark = "/" if path.is_dir() else ""
        print(f"  {indent}{path.name}{mark}")


def main() -> int:
    parser = argparse.ArgumentParser(description="把已有 md 按分区搬进子目录")
    parser.add_argument("--config", required=False, help="config.toml 路径")
    parser.add_argument("--home", required=False, help="部署根（含 data/）")
    parser.add_argument("--dry-run", action="store_true", help="只看计划，不动文件")
    parser.add_argument("--apply", action="store_true", help="真的执行（会先备份）")
    parser.add_argument("--no-backup", action="store_true", help="跳过备份（仅在已有备份时用）")
    args = parser.parse_args()

    if args.config:
        os.environ["SECOND_BRAIN_CONFIG"] = args.config
    if args.home:
        os.environ["SECOND_BRAIN_HOME"] = args.home

    from app.core.config import get_config

    cfg = get_config()
    vault_root = Path(cfg.vault.path)
    home = Path(os.environ.get("SECOND_BRAIN_HOME") or cfg.data_dir.parent)
    # AppConfig 上 db_path / data_dir 是**顶层字段**（不在 storage 段里，
    # `storage.db_path` 只是 toml 里的键名）。写成 cfg.storage.db_path 会
    # AttributeError —— 我第一次跑就撞上这个。
    db_path = Path(cfg.db_path)

    print(f"vault   : {vault_root}")
    print(f"db      : {db_path}")
    if not vault_root.is_dir():
        print("vault 不存在，退出")
        return 2

    plan = build_plan(vault_root, cfg.vault.processed_dir, cfg.vault.notes_dir)
    print_plan(plan, vault_root)

    if not args.apply:
        print("（dry-run：未改动任何文件。加 --apply 执行）")
        return 0

    if not plan.moves:
        print("没有需要搬的文件，退出")
        return 0

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    if not args.no_backup:
        backup_root = home / "data" / "backups" / f"partition-migrate-{ts}"
        print(f"备份 vault → {backup_root / 'vault'}")
        n = backup_vault(vault_root, backup_root / "vault")
        print(f"  已复制 {n} 个文件")
        db_backup = backup_root / "secondbrain.db"
        if backup_db(db_path, db_backup):
            print(f"备份 db   → {db_backup}")
        else:
            print("⚠ 数据库备份跳过（文件不存在）")

    stats = apply_plan(plan, vault_root, db_path)
    print(f"\n完成：搬了 {stats['moved']} 个文件，修正 {stats['link_fixes']} 个文件里的链接")
    print_tree(vault_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
