"""分区 → 磁盘目录映射（v71k）。

## 为什么需要

分区在库里是一棵树（`partitions.path`，最多 3 层）。但 2026-11-29 之前
**分区只存在于数据库，从没落到文件系统**：vault 磁盘上只有
`01_Inbox/` `02_Processed/` `03_Notes/` `99_Archive/` `_reports/` 五个层目录，
所有 md 平铺在里面。

用户的判断标准很直接（原话）：
「分区有没有起到实际作用，也即是本地的 md 集合在其他软件，例如 obsidian
打开，仍具有对应结构」

Obsidian 没有数据库，它**只能靠目录树表达结构**。分区不落到目录 =
Obsidian 打开只看到一坨平铺文件，分区的实际价值为零。

## 规则

- B 层：`02_Processed/<分区路径>/<文件名>.md`
- C 层：`03_Notes/<分区路径>/<文件名>.md`
- 无分区 → 仍写层目录根（保持旧行为，不动未分类的文件）
- 分区路径是多级时按级展开（`知识管理/方法论` → 两层目录）
- A 层（`01_Inbox`）**不按分区分目录**：A 层是"采集原文、还没分类"的地方，
  那时还没有分区。分区是加工（B/C 层）的产物。

## 落盘冲突怎么处理

Obsidian 的目录就是分区，**目录名必须能反推回分区名**。所以这里：
- 只做 Windows 非法字符剔除（反斜杠 / 冒号 / 星号 / 问号 / 引号 / 尖括号 / 竖线），
  **不做任意截断**；
- 超长时截断到 60 字符后追加原串的 8 位哈希 —— 否则两个长分区名
  截断后同名，会被合并进同一个目录，分区就丢了。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

#: 目录名不再允许作为分区分段的名字（会与层目录/工具目录冲突）
RESERVED_SEGMENTS = {
    "01_Inbox",
    "02_Processed",
    "03_Notes",
    "99_Archive",
    "_reports",
    "assets",
    "logs",
}

#: Windows 非法字符 + 控制字符
_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

#: 单段最大长度（Windows 路径单段上限 255，留出文件名与层级余量）
_MAX_SEGMENT = 60


def sanitize_segment(name: str) -> str:
    """把一段分区名变成安全的目录名。

    与 `vault.sanitize_filename` 的区别：那个是给**文件名**用的（会折叠点号、
    砍长度到 60）；目录名要能反推回分区名，所以只剔除非法字符，
    超长时保留哈希尾巴避免两个长名截断后撞车。
    """
    raw = (name or "").strip()
    if not raw:
        return ""
    cleaned = _ILLEGAL.sub("", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # `.` / `..` 会造成路径穿越，直接判无效
    if cleaned in ("", ".", ".."):
        return ""
    # 前后空格与点会让 Windows 目录名行为诡异
    cleaned = cleaned.strip(". ")
    if not cleaned:
        return ""
    if len(cleaned) > _MAX_SEGMENT:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned[:_MAX_SEGMENT]}.{digest}"
    return cleaned


def partition_segments(partition_path: str) -> list[str]:
    """`知识管理/方法论` → `["知识管理", "方法论"]`（逐段净化，丢掉无效段）。"""
    parts = [
        p.strip()
        for p in str(partition_path or "").replace("\\", "/").split("/")
        if p.strip()
    ]
    out: list[str] = []
    for part in parts:
        seg = sanitize_segment(part)
        if not seg:
            continue
        # 与层目录/工具目录同名会被索引当成工具路径排除，跳过这一层
        if seg in RESERVED_SEGMENTS:
            continue
        out.append(seg)
    return out


def pick_primary(partitions: list[str] | None) -> str:
    """从多个分区里挑**一个**作为落盘目录。

    一个笔记可以挂多个分区，但磁盘上一个文件只能在一个目录里。
    取**层级最深**的那个当主分区：
    - 深分区本身就在浅分区的子树里（`成长树/思维逻辑` ⊂ `成长树`），
      落到深目录时两层都表达到了；
    - 两个毫不相关的分区挂在同一笔记上时，落哪个都只表达了一半，
      取深的至少让文件待在更具体的目录里，不丢信息量最少。
    """
    if not partitions:
        return ""
    best = ""
    best_depth = -1
    for raw in partitions:
        segs = partition_segments(str(raw))
        if not segs:
            continue
        if len(segs) > best_depth:
            best_depth = len(segs)
            best = "/".join(segs)
    return best


def dir_for(base_dir: Path, partitions: list[str] | None) -> Path:
    """算出该笔记应该落在哪个目录。

    无可用分区时返回 `base_dir` 本身（保持旧的平铺行为）。
    """
    primary = pick_primary(partitions)
    if not primary:
        return Path(base_dir)
    target = Path(base_dir)
    for seg in primary.split("/"):
        target = target / seg
    return target


def rel_to_vault(path: Path, vault_root: Path) -> str:
    """绝对路径 → 库内 posix 相对路径（不在库里就原样返回 posix 绝对路径）。"""
    try:
        return Path(path).resolve().relative_to(Path(vault_root).resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path).as_posix()
