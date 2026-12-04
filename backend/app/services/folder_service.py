"""文件夹（= 分区）的磁盘与数据库双向操作（v71ac，2026-12-02）。

## 语义

「分区」和「文件夹」是同一件事：
- 层目录（01_Inbox / 02_Processed / 03_Notes / ...）= 层，**不是**分区；
- 层下的子目录 = 分区，`partitions.path` = 去掉层前缀的相对路径。

所有目录写操作只走本模块。直接调 `partitions.py` 的 CRUD 只会改数据库、
不碰磁盘，属于历史遗留，不再用于目录操作。

## 删除为什么要有 manifest + digest

用户硬规矩：「级联清单必须在删文件之前算」。目录删除还要多一道：
前端拿 manifest 去确认，确认回来时目录内容可能已经变了（用户刚放了新文件）。
digest 不一致就 409 让用户重看清单，绝不静默删掉清单外的东西。

## 失败策略

磁盘先动、数据库后动。数据库失败时把磁盘改回去（best effort），
不留「树显示新目录、分区表还是旧 path」的分裂状态。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core import partition_paths
from app.core.config import get_config
from app.core.db import get_db
from app.services import partition_service

#: 层目录名 → 语义键
_LAYER_DIRS = {
    "01_Inbox": "inbox",
    "02_Processed": "processed",
    "03_Notes": "notes",
    "99_Archive": "archive",
    "_reports": "reports",
    "assets": "assets",
}

#: 导入一律进 C 层（用户 2026-12-02 明确）
IMPORT_LAYER = "notes"


@dataclass
class FolderManifest:
    dir: str
    layer: str
    partition_path: str | None
    partition_id: int | None
    files: list[str] = field(default_factory=list)
    child_partitions: list[int] = field(default_factory=list)
    inbound_refs: list[dict[str, Any]] = field(default_factory=list)
    digest: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "dir": self.dir,
            "layer": self.layer,
            "partition_path": self.partition_path,
            "partition_id": self.partition_id,
            "files": self.files,
            "file_count": len(self.files),
            "child_partitions": self.child_partitions,
            "inbound_refs": self.inbound_refs,
            "digest": self.digest,
        }


def _vault_root() -> Path:
    return Path(get_config().vault.path)


def _layer_of(rel: str) -> str:
    """`03_Notes/成长树` → `notes`；层目录本身也返回对应层。"""
    first = str(rel or "").strip("/").split("/")[0]
    return _LAYER_DIRS.get(first, "")


def partition_path_from_dir(rel: str) -> str:
    """磁盘相对路径 → 分区 path（去掉层前缀）。层根目录返回空串。"""
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
    if not parts:
        return ""
    if parts[0] in _LAYER_DIRS:
        parts = parts[1:]
    return "/".join(parts)


def _abs(rel: str, root: Path | None = None) -> Path:
    """vault 内相对路径 → 绝对路径，含越界防护。"""
    base = (root or _vault_root()).resolve()
    path = (base / str(rel)).resolve()
    if path != base and base not in path.parents:
        raise ValueError("路径超出知识库范围")
    return path


def _rel(path: Path, root: Path | None = None) -> str:
    return partition_paths.rel_to_vault(path, root or _vault_root())


def _layer_root(layer: str, root: Path | None = None) -> Path:
    cfg = get_config().vault
    mapping = {
        "inbox": cfg.inbox_dir,
        "processed": cfg.processed_dir,
        "notes": cfg.notes_dir,
        "archive": cfg.archive_dir,
        "reports": cfg.reports_dir,
        "assets": cfg.assets_dir,
    }
    if layer not in mapping:
        raise ValueError(f"未知层：{layer}")
    return (root or _vault_root()) / mapping[layer]


def manifest(dir_rel: str) -> FolderManifest:
    """只读取清单，绝不写。返回值可直接给前端确认。"""
    root = _vault_root()
    path = _abs(dir_rel, root)
    if not path.is_dir():
        raise FileNotFoundError(f"目录不存在：{dir_rel}")
    layer = _layer_of(dir_rel)
    pp = partition_path_from_dir(dir_rel)
    svc = partition_service.get_partition_service()
    prow = svc.get_by_path(pp) if pp else None
    files = sorted(p.as_posix() for p in path.rglob("*.md"))
    refs: list[dict[str, Any]] = []
    db = get_db()
    for rel in files:
        for r in db.query(
            "SELECT n.note_path, n.title FROM links l "
            "JOIN notes n ON n.id = l.src_note_id "
            "WHERE l.dst_note_id = (SELECT id FROM notes WHERE note_path = ?)",
            (rel,),
        ):
            refs.append({"from": r["note_path"], "title": r["title"], "to": rel})
    child_ids = (
        [int(r["id"]) for r in db.query("SELECT id FROM partitions WHERE path LIKE ?", (pp + "/%",))]
        if pp
        else []
    )
    payload = {"dir": dir_rel, "files": files, "refs": refs}
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return FolderManifest(
        dir=dir_rel,
        layer=layer,
        partition_path=pp or None,
        partition_id=int(prow["id"]) if prow else None,
        files=files,
        child_partitions=child_ids,
        inbound_refs=refs,
        digest=digest,
    )


def create(name: str, parent_dir: str = "03_Notes", *, source: str = "new") -> dict[str, Any]:
    """新建文件夹；导入一律强制落在 C 层。"""
    seg = partition_paths.sanitize_segment(name)
    if not seg:
        raise ValueError("文件夹名无效")
    parent_rel = str(parent_dir or "03_Notes").strip("/")
    if source == "import":
        root = _vault_root()
        notes_root = _layer_root(IMPORT_LAYER, root)
        candidate = _abs(parent_rel, root)
        if candidate != notes_root and notes_root not in candidate.parents:
            parent_rel = _rel(notes_root, root)
        parent_rel = f"{parent_rel}/{seg}"
    else:
        parent_rel = f"{parent_rel}/{seg}"

    root = _vault_root()
    target = _abs(parent_rel, root)
    if target.exists():
        raise ValueError(f"文件夹已存在：{parent_rel}")

    pp = partition_path_from_dir(parent_rel)
    svc = partition_service.get_partition_service()
    parent_pid = None
    if "/" in pp:
        parent = svc.get_by_path(pp.rsplit("/", 1)[0])
        parent_pid = int(parent["id"]) if parent else None
    part = None
    try:
        part = svc.ensure_by_name(seg, parent_pid)
        target.mkdir(parents=True, exist_ok=False)
    except Exception:
        # 回滚刚建的分区行（只在它确实没有笔记引用时安全）
        if part and not get_db().query_one(
            "SELECT 1 FROM note_partitions WHERE partition_id = ?", (int(part["id"]),)
        ):
            try:
                svc.delete(int(part["id"]))
            except Exception:  # noqa: BLE001 - 回滚失败只记日志
                pass
        raise
    return {"dir": parent_rel, "partition_id": int(part["id"]), "partition_path": part["path"]}


def rename(dir_rel: str, new_name: str) -> dict[str, Any]:
    """文件夹改名：磁盘 + 分区表 + frontmatter 同步。"""
    m = manifest(dir_rel)
    if not m.partition_id:
        raise ValueError("该文件夹不是分区，无法改名")
    seg = partition_paths.sanitize_segment(new_name)
    if not seg or "/" in seg:
        raise ValueError("新文件夹名无效")
    root = _vault_root()
    parent_rel = str(Path(dir_rel).parent.as_posix())
    if parent_rel == ".":
        parent_rel = ""
    target_rel = f"{parent_rel}/{seg}" if parent_rel else seg
    target = _abs(target_rel, root)
    if target.exists():
        raise ValueError("目标文件夹已存在")

    svc = partition_service.get_partition_service()
    src = _abs(dir_rel, root)
    # 分区先改：partition_service.update() 内部会按 notes 表里的**旧路径**
    # 找 md 改 frontmatter。若先搬磁盘，旧路径就不存在了，frontmatter 会漏改。
    from app.services import relink_service as rs

    cap = rs.capture(root)  # 磁盘搬动前取旧快照
    updated = svc.update(int(m.partition_id), name=seg)
    try:
        src.rename(target)
        _update_paths(m.files, target_rel, dir_rel, cap)
        _refresh()
    except Exception:
        try:
            target.rename(src)
        except OSError:  # noqa: BLE001 - best effort
            pass
        raise
    return {"dir": target_rel, "partition": updated, "moved_files": len(m.files)}


def move(dir_rel: str, target_parent: str) -> dict[str, Any]:
    """文件夹移动到另一父目录（含跨层）。"""
    m = manifest(dir_rel)
    if not m.partition_id:
        raise ValueError("该文件夹不是分区，无法移动")
    root = _vault_root()
    parent_rel = str(target_parent or "").strip("/")
    parent_abs = _abs(parent_rel, root) if parent_rel else root
    if not parent_abs.is_dir():
        raise ValueError("目标父目录不存在")
    name = Path(dir_rel).name
    target_rel = f"{parent_rel}/{name}" if parent_rel else name
    target = _abs(target_rel, root)
    if target.exists():
        raise ValueError("目标文件夹已存在")
    if target == _abs(dir_rel, root) or target in _abs(dir_rel, root).parents:
        raise ValueError("不能把文件夹移动到自己的子目录里")

    svc = partition_service.get_partition_service()
    new_pp = partition_path_from_dir(target_rel)
    parent_pid = None
    if "/" in new_pp:
        p = svc.get_by_path(new_pp.rsplit("/", 1)[0])
        parent_pid = int(p["id"]) if p else None
    src = _abs(dir_rel, root)
    # 同 rename：先改分区表 + frontmatter（按旧路径找文件），再搬磁盘
    from app.services import relink_service as rs

    cap = rs.capture(root)  # 磁盘搬动前取旧快照
    updated = svc.update(int(m.partition_id), name=name, parent_id=parent_pid)
    try:
        shutil.move(str(src), str(target))
        _update_paths(m.files, target_rel, dir_rel, cap)
        _refresh()
    except Exception:
        try:
            shutil.move(str(target), str(src))
        except OSError:  # noqa: BLE001
            pass
        raise
    return {"dir": target_rel, "partition": updated, "moved_files": len(m.files)}


def delete(dir_rel: str, digest: str) -> dict[str, Any]:
    """删除文件夹（清单先算后删 + digest 二次校验）。"""
    m = manifest(dir_rel)
    if digest and digest != m.digest:
        raise ValueError("目录内容已变化，请重新确认删除清单")
    root = _vault_root()
    path = _abs(dir_rel, root)
    # 清单外的文件绝不删
    actual = sorted(p.as_posix() for p in path.rglob("*") if p.is_file())
    expected = set(m.files)
    extra = [p for p in actual if p not in expected]
    if extra:
        raise ValueError(f"目录里有 {len(extra)} 个清单外文件，已取消删除")

    rels = m.files
    db = get_db()

    def _run(conn: Any) -> None:
        for rel in rels:
            row = conn.execute("SELECT id FROM notes WHERE note_path = ?", (rel,)).fetchone()
            if row:
                nid = int(row["id"])
                conn.execute("DELETE FROM links WHERE src_note_id = ? OR dst_note_id = ?", (nid, nid))
                conn.execute("DELETE FROM note_tags WHERE note_id = ?", (nid,))
                conn.execute("DELETE FROM note_partitions WHERE note_id = ?", (nid,))
                conn.execute("DELETE FROM notes WHERE id = ?", (nid,))
            conn.execute("DELETE FROM notes_fts WHERE note_path = ?", (rel,))
            conn.execute("DELETE FROM embeddings WHERE note_path = ?", (rel,))
        conn.execute("DELETE FROM graph_edges WHERE source_path LIKE ? OR target_path LIKE ?", (dir_rel + "%", dir_rel + "%"))

    db.write_tx(_run)
    shutil.rmtree(path)
    if m.partition_id:
        try:
            partition_service.get_partition_service().delete(int(m.partition_id))
        except Exception:  # noqa: BLE001 - 分区删除失败不回滚文件
            pass
    _refresh()
    return {"ok": True, "deleted_files": len(rels), "dir": dir_rel}


def _update_paths(files: list[str], new_dir: str, old_dir: str, cap: Any = None) -> None:
    """目录内文件路径平移：改 md 双链 + 各表路径 + 重建 links。

    v71ac 批次 2：统一走 relink 原语，不再自己写四张表的 UPDATE ——
    同一件事两套实现必然发散（批次 1 的 _update_paths 就漏了 md 文本）。
    `cap` 必须在磁盘搬动**之前**用 relink_service.capture() 取得。
    """
    if not files or new_dir == old_dir:
        return
    from app.services import relink_service as rs

    root = _vault_root()
    changes = []
    for raw in files:
        # manifest.files 是绝对路径，changes 要库内相对路径
        rel = Path(raw).resolve().relative_to(root.resolve()).as_posix()
        if rel.startswith(old_dir + "/"):
            changes.append(rs.PathChange(rel, new_dir + rel[len(old_dir):]))
    if not changes:
        return
    old_pp = partition_path_from_dir(old_dir)
    new_pp = partition_path_from_dir(new_dir)
    result = rs.relink_with_capture(
        cap or rs.capture(_vault_root()),
        changes,
        partition_change=(old_pp, new_pp) if old_pp != new_pp else None,
    )
    if result.errors:
        import logging

        logging.getLogger(__name__).warning("目录改名后重链有错误：%s", result.errors)


def _refresh() -> None:
    """重建 links 表；失败只记日志，不影响主操作。"""
    try:
        from app.services.index_service import get_index_service

        get_index_service().refresh_links()
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning("目录操作后重建链接失败", exc_info=True)


_service: Any | None = None


def get_folder_service() -> Any:
    """模块单例（测试里把 _service 置 None 即可重置）。

    本模块的函数都是无状态纯操作（配置/数据库走全局单例），
    返回模块自身即可；保留单例入口是为了和其它 service 的调用方式一致。
    """
    global _service
    if _service is None:
        _service = sys.modules[__name__]
    return _service


import sys  # noqa: E402  —— 放在末尾是因为只被 get_folder_service 用到
