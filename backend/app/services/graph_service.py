"""图谱数据服务：把库里的笔记、分区、标签、链接变成一张可渲染的图。

前端用自研的轻量 3D 力导向引擎渲染（零外部依赖）：
节点有类型（笔记 / 分区 / 标签），边有关系（链接 / 引用 / 归属 / 标签）。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from app.core.db import get_db
from app.core.vault import now_iso

# v68：图例改为【分区】【文件】【标签】【附件】——手稿不再单独成节点。
NODE_TYPES = {
    "note": "文件",
    "partition": "分区",
    "tag": "标签",
    "attachment": "附件",
}

# 附件引用：![[assets/x.png]] 或 [[assets/x.pdf]]（只认库内 assets 路径）
_ASSET_RE = re.compile(r"!?\[\[(assets/[^\]\|]+?)(?:\|[^\]]*)?\]\]")


def _note_file_exists(note_path: str) -> bool:
    """notes.note_path 指向的文件是否真的存在。

    note_path 可能是绝对路径，也可能是相对 vault 的路径（如 `03_Notes/x.md`）。
    两种情况都要能解析 —— 相对路径不能按 cwd 判断（源码测试与打包运行的
    cwd 不同，会得出相反结论）。
    """
    from app.core.md_check import md_exists

    return md_exists(note_path)


def _safe_filename(title: str) -> str:
    r"""把用户输入的标题变成安全的文件名（v71w）。

    Windows 文件名非法字符：`\ / : * ? " < > |`，另外去掉首尾空格和点
    （末尾的点在 Windows 上会自动被吃掉，导致"改名了但名字没变"）。
    """
    s = re.sub(r'[\\/:*?"<>|]', "", str(title or "")).strip().rstrip(".")
    s = re.sub(r"\s+", " ", s)
    return s[:120] or "未命名"


def _graph_label(row: dict[str, Any]) -> str:
    """图谱节点显示名（v70p 改为与右侧知识库完全一致）。

    ## 演变与踩坑

    用户 2026-11-24 先报：「图中的节点和右侧的【知识库】好像对不上」。
    当时节点名直接取 `notes.title`，而很多平台的源文件名本身就是内容哈希，
    于是图谱显示 `ff82faf3c7c0f549...`，知识库显示 `2026-11-23-ff82faf3....md`
    —— 同一篇两个样子。

    v70m 我改成去猜一个"可读标题"（把哈希换成正文首句），结果用户第二次报：
    「'结论：老板...'那条哪来的」—— 节点变成了正文首句，
    而知识库仍是文件名，**还是对不上，而且更让人困惑**：
    图上冒出一个知识库里根本搜不到的名字。

    ## 最终口径

    **两个地方必须用同一个字符串**。知识库列的是文件名（`entry.stem`），
    所以图谱也用文件名，只做两件无害的清理：
      · 去掉 `2026-11-23-` 这种日期前缀（纯噪音，用户自己也不看）
      · 去掉 `.md` 扩展名

    这样 `2026-11-23-ff82faf3c7c0f549....md` 在图谱和文件树里
    都是 `ff82faf3c7c0f549....`，一眼能对上。

    **不再用正文首句** —— 那是"猜一个好看的名字"，反而制造了新的不一致。
    要可读标题是另一件事（改文件名/改 title），不在展示层偷偷替换。
    """
    path = str(row.get("note_path") or "")
    stem = path.rsplit("/", 1)[-1]
    if stem.endswith(".md"):
        stem = stem[:-3]
    # 去掉日期前缀（2026-11-23-）
    return re.sub(r"^\d{4}-\d{2}-\d{2}-", "", stem) or stem or path


class GraphService:
    """图谱数据。"""

    def __init__(self) -> None:
        self.db = get_db()

    def build(
        self,
        limit: int = 400,
        include_tags: bool = True,
        include_partitions: bool = True,
        level: str = "all",
    ) -> dict[str, Any]:
        """构图。

        ## v71w（用户 2026-11-30）：支持三层分别成图

        用户原话：「a/b/c 层要分成三棵树状图，三棵树上的节点可以各自有
        自己的关系，就像【全知识】app 中人物/事件关系图一样」。

        `level` 现在接受：
          · `all`        全部层混在一起（旧的默认行为）
          · `inbox`      A 层（01_Inbox，采集原素材）
          · `processed`  B 层（02_Processed，提炼稿）
          · `note`       C 层（03_Notes，原创）

        原来只认 `note` / `processed`，漏了 `inbox` —— 而 `notes` 表里
        `inbox` 有 19 条（三层里最多的），所以"按层看图"一直是残缺的。
        """
        db = self.db

        # ---- 节点：笔记 ----
        level_filter = ""
        params: list[Any] = []
        if level in ("inbox", "note", "processed"):
            level_filter = " AND level = ?"
            params.append(level)
        rows = db.query(
            "SELECT id, note_path, title, level, digested FROM notes "
            f"WHERE archived = 0{level_filter} ORDER BY id DESC LIMIT ?",
            [*params, limit],
        )
        # v70p（用户 2026-11-24）：「根本没改，'结论：老板...'那条哪来的」。
        #
        # 实测：notes 表里有 2 条，但其中一条的 note_path **文件已经不存在**
        # （用户手工删了 md / 或删条目时没清 notes）。图谱只按 archived=0
        # 过滤、不看文件，于是画出一个指向空文件的节点，而右侧知识库只列
        # 真实存在的文件 —— 两边对不上。
        #
        # 这里**按文件存在性过滤**：notes 是索引，文件才是事实。
        # 不在这里修 DB（索引该由 reindex 维护），只保证"画出来的都真实存在"。
        rows = [r for r in rows if _note_file_exists(str(r["note_path"]))]

        # v69d：笔记 → 主分区（颜色组按分区上色要用）。
        #
        # 一篇笔记可以挂多个分区，颜色组只能取一个，否则同一个点会被
        # 两条规则抢。取"路径最短的那个"（= 层级最浅，通常是最主要的归档位置），
        # 同层级再按 id 升序 —— 保证每次打开图谱颜色都一样，不会闪。
        note_partition: dict[int, str] = {}
        for pr in db.query(
            "SELECT np.note_id, p.path FROM note_partitions np "
            "JOIN partitions p ON p.id = np.partition_id "
            "ORDER BY LENGTH(p.path) ASC, p.id ASC"
        ):
            # 先到先得：上面的排序保证了短路径在前
            note_partition.setdefault(int(pr["note_id"]), str(pr["path"]))

        nodes: list[dict[str, Any]] = []
        id_by_path: dict[str, int] = {}
        for r in rows:
            digested = bool(r["digested"])
            nodes.append(
                {
                    "id": f"n:{r['id']}",
                    "kind": "note",
                    # v70m：节点名与右侧知识库保持一致（不再直接显示哈希）
                    "label": _graph_label(dict(r)),
                    "path": r["note_path"],
                    "level": r["level"],
                    # v69d：颜色组按分区上色，前端需要知道归属（空串=未归类）
                    "partition": note_partition.get(int(r["id"]), ""),
                    # 有个人手稿的笔记是库的核心资产 → 更大更醒目
                    "has_manuscript": digested,
                    # v71f（用户 2026-11-28）：「粒子大小 3:1:2:2」。
                    # 文件是**基准份 1** = 4px。四类统一：分区 3 / 文件 1 /
                    # 标签 2 / 附件 2（12 / 4 / 8 / 8）。
                    #
                    # 原来「有手稿 size=3、否则 1」会让同类节点出现两种尺寸，
                    # 用户看到的就是"大小不一致"而不是"分类有层级"。
                    # 手稿的区分改为**颜色/描边**（`has_manuscript` 字段前端已有），
                    # 大小只表达类别。
                    "size": 4,
                }
            )
            id_by_path[str(r["note_path"])] = int(r["id"])

        edges: list[dict[str, Any]] = []

        # ---- v68：个人手稿节点**不再单独挂出** ----
        #
        # 用户要求图谱图例改成【分区】【文件】【标签】【附件】——
        # 也就是"手稿"这一层从图里去掉（它本来就是笔记的一个属性，
        # 单独画成节点会让图里一半的点都是"手稿"这种无信息量的标签）。
        #
        # 手稿信息仍然保留在 note 节点上：`has_manuscript` 字段还在，
        # 前端拿它把有手稿的节点画得更大、更醒目。
        #
        # ---- 节点：附件（图片 / 音视频 / 文档）----
        #
        # 从笔记正文里抽 `![[assets/...]]` 与 `[[assets/...]]` 引用，
        # 每个被引用的文件生成一个 attachment 节点并连到引用它的笔记。
        # 这样用户在图谱上就能看到"这张图被哪几篇用过"。
        #
        # v71aa（用户 2026-12-01）：「分区/文件/标签/附件应该改为
        # A/B/C 层共有的能力，尤其是分区相当于分类的文件夹」。
        #
        # 这说明三棵树各自都要有这四类节点，但**必须是本层自己的**。
        # 以前这里查全表（`WHERE archived = 0` 不看 level），于是
        # A 层树里会冒出只在 B 层被引用的附件 —— 看起来像"共用"，
        # 实际是串层污染：用户点 A 层却看到 B 层的图。
        #
        # 判据用 `level`：附件挂在"引用它的笔记"上，笔记属于哪层，
        # 这个附件就属于哪层的树。
        _attach_sql = "SELECT id, note_path FROM notes WHERE archived = 0"
        _attach_params: list[Any] = []
        if level in ("inbox", "note", "processed"):
            _attach_sql += " AND level = ?"
            _attach_params.append(level)
        _attach_sql += " ORDER BY id DESC LIMIT ?"
        _attach_params.append(limit)
        _attach_rows = db.query(_attach_sql, _attach_params)
        _attach_seen: dict[str, list[str]] = {}
        for _r in _attach_rows:
            _rel = str(_r["note_path"] or "")
            try:
                _txt = Path(_rel).read_text(encoding="utf-8", errors="replace")[:20000]
            except OSError:
                continue
            for _m in _ASSET_RE.finditer(_txt):
                _asset = _m.group(1).strip()
                if not _asset:
                    continue
                _attach_seen.setdefault(_asset, []).append(f"n:{_r['id']}")

        for _asset, _srcs in list(_attach_seen.items())[:120]:
            _aid = f"a:{_asset}"
            nodes.append(
                {
                    "id": _aid,
                    "kind": "attachment",
                    "label": _asset.rsplit("/", 1)[-1],
                    "path": _asset,
                    # v71f：附件是 2 份 = 8px（与标签同级）。它是内容的
                    # 一部分，比"文件"这个纯索引节点更值得被看见。
                    "size": 8,
                    "ref_count": len(_srcs),
                }
            )
            for _src in _srcs[:8]:
                edges.append({"source": _src, "target": _aid, "kind": "attachment"})

        # ---- 节点：分区 ----
        #
        # v71aa：分区必须**按层隔离**。
        #
        # 用户 2026-12-01：「分区/文件/标签/附件应该改为 A/B/C 层共有的能力，
        # 尤其是分区相当于分类的文件夹」。
        #
        # 「共有能力」= 每棵树都有分区，但**各自只显示自己那层的分类**。
        # 以前这里查 `FROM partitions`（全表，不看层），于是 A 层树里
        # 挂着一堆只有 B/C 层笔记在用的分区，看起来"分区是全局的"，
        # 实际是串层。用户点进 A 层想看"我的原素材怎么分类的"，
        # 看到的却是 B 层的分类结构。
        #
        # 判据：只保留**本层笔记实际挂过的分区**（通过 note_partitions）。
        # 这样 A 层树的分区集合 = "A 层原素材的分类"，语义才对。
        # level='all' 时不过滤（保持旧的混合视图）。
        if include_partitions:
            _filter_by_layer = level in ("inbox", "note", "processed")
            if _filter_by_layer:
                # note_id -> partition 已在上面按"主分区"算过（note_partition），
                # 但一篇笔记可能挂多个分区，树里应该显示全部用到的，
                # 所以这里直接查关联表、并用本层 notes 的 id 集合限定范围。
                _layer_note_ids = [int(r["id"]) for r in rows]
                _used_part_ids = set()
                if _layer_note_ids:
                    _ph = ",".join("?" * len(_layer_note_ids))
                    for _r in db.query(
                        f"SELECT DISTINCT np.partition_id AS pid FROM note_partitions np "
                        f"WHERE np.note_id IN ({_ph})",
                        _layer_note_ids,
                    ):
                        _used_part_ids.add(int(_r["pid"]))

            prows = db.query(
                "SELECT p.id, p.name, p.path, p.parent_id, "
                "(SELECT COUNT(*) FROM note_partitions np WHERE np.partition_id = p.id) AS cnt "
                "FROM partitions p ORDER BY p.level, p.path"
            )
            for r in prows:
                # 按层隔离：本层没用到的分区不画（否则 A 层树里全是 B/C 的分类）
                if _filter_by_layer and int(r["id"]) not in _used_part_ids:
                    continue
                nodes.append(
                    {
                        "id": f"p:{r['id']}",
                        "kind": "partition",
                        "label": r["name"],
                        "path": r["path"],
                        # v70z（用户 2026-11-24）：「黄色的分区应该作为根节点或
                        # 分支的根节点」。
                        #
                        # 原来分区 size = 1 + cnt（和笔记同量级），在一堆笔记
                        # 中间完全看不出它是"分类"而不是"另一篇笔记"。
                        # 现在给分区一个**显著更大的基准尺寸**（6 起步，每篇
                        # 笔记 +1.5，上限 16）—— 视觉上它就是分支的锚点，
                        # 不用看颜色也能认出来。
                        # v71f：分区是 3 份（12px）。
                        #
                        # **不随笔记数变化**：用户要的是固定的 3:1:2:2，
                        # 一加权重就变成 18（实测该分区 10 篇笔记 → 12+6），
                        # 比例失真成 4.5:1:2:2。分类的重要性由"它是个锚点"
                        # 表达，不需要靠大小再叠加一层信息。
                        "size": 12,
                    }
                )
            for r in prows:
                if r["parent_id"]:
                    edges.append(
                        {
                            "source": f"p:{r['parent_id']}",
                            "target": f"p:{r['id']}",
                            "kind": "hierarchy",
                        }
                    )

        # ---- 节点：标签 ----
        #
        # v71aa：与分区同理，标签也按层隔离。
        #
        # 以前查 `FROM tags`（全表），A 层树里会挂着只有 B/C 层笔记
        # 才打的标签 —— 用户点 A 层看到"这些标签我压根没在原素材上用过"。
        if include_tags:
            _filter_tags_by_layer = level in ("inbox", "note", "processed")
            _used_tag_ids: set[int] = set()
            if _filter_tags_by_layer:
                _layer_ids = [int(r["id"]) for r in rows]
                if _layer_ids:
                    _ph = ",".join("?" * len(_layer_ids))
                    for _r in db.query(
                        f"SELECT DISTINCT nt.tag_id AS tid FROM note_tags nt "
                        f"WHERE nt.note_id IN ({_ph})",
                        _layer_ids,
                    ):
                        _used_tag_ids.add(int(_r["tid"]))

            trows = db.query(
                "SELECT t.id, t.name, "
                "(SELECT COUNT(*) FROM note_tags nt WHERE nt.tag_id = t.id) AS cnt "
                "FROM tags t ORDER BY cnt DESC LIMIT 60"
            )
            for r in trows:
                if _filter_tags_by_layer and int(r["id"]) not in _used_tag_ids:
                    continue
                nodes.append(
                    {
                        "id": f"t:{r['id']}",
                        "kind": "tag",
                        "label": r["name"],
                        # v71f：标签固定 2 份（8px）。理由同上 ——
                        # 加权重会让比例漂移，用户就看不到 3:1:2:2 了。
                        "size": 8,
                    }
                )

        # ---- 边：笔记 ↔ 分区（归属）----
        #
        # v71aa：**两端都必须真实存在**。
        #
        # 以前只校验 source（笔记）在不在，没校验 target（分区）。
        # 分区按层过滤之后，被裁掉的分区会留下一条指向不存在节点的悬空边 ——
        # 力导向引擎拿到它会把"不存在的那一端"当成原点，整张图被拽偏。
        #
        # 注意 `_node_ids` 必须在**所有节点都 append 完之后**才取，
        # 提前取会漏掉后面才加的分区/标签节点（那样边会被全部丢掉）。
        _node_ids = {x["id"] for x in nodes}
        if include_partitions:
            arows = db.query(
                "SELECT np.note_id, np.partition_id FROM note_partitions np"
            )
            for r in arows:
                src, dst = f"n:{r['note_id']}", f"p:{r['partition_id']}"
                if src in _node_ids and dst in _node_ids:
                    edges.append(
                        {
                            "source": src,
                            "target": dst,
                            "kind": "belongs",
                        }
                    )

        # ---- 边：笔记 ↔ 标签 ----
        if include_tags:
            tedges = db.query("SELECT note_id, tag_id FROM note_tags")
            for r in tedges:
                src, dst = f"n:{r['note_id']}", f"t:{r['tag_id']}"
                # 同上：标签也按层过滤了，两端都得在。
                # 以前这里完全不校验，A 层树会连出几百条指向不存在标签的边。
                if src in _node_ids and dst in _node_ids:
                    edges.append(
                        {
                            "source": src,
                            "target": dst,
                            "kind": "tagged",
                        }
                    )

        # ---- 边：笔记 ↔ 笔记（确认链接 / 引用）----
        #
        # v71aa：跨层链接必须丢掉。A 层素材和它的 B 层成品是两条独立笔记，
        # 如果 A 层树里保留"指向 B 层成品"的边，力导向会把一个**不在本树里**
        # 的节点当成连线的另一端 —— 画面上看不出问题，但那根边指向虚空，
        # 布局会被持续拉扯（表现为整体偏向左上、怎么转视角都别扭）。
        lrows = db.query(
            "SELECT src_note_id, dst_note_id, kind FROM links"
        )
        for r in lrows:
            src, dst = f"n:{r['src_note_id']}", f"n:{r['dst_note_id']}"
            if src not in _node_ids or dst not in _node_ids:
                continue
            edges.append(
                {
                    "source": src,
                    "target": dst,
                    "kind": str(r["kind"] or "link"),
                }
            )

        # 只保留两端都在节点集里的边
        valid_ids = {x["id"] for x in nodes}
        # v71w：把手动关系边合进来。
        #
        # 手动边两端都是 note_path，要换成节点 id 才能画。找不到对应节点
        # （比如那条笔记已被删/已归档）就跳过 —— 不能凭一条悬空的记录
        # 画出一根没头没尾的线。
        try:
            for me in self.manual_edges():
                sid = id_by_path.get(str(me.get("source_path") or ""))
                tid = id_by_path.get(str(me.get("target_path") or ""))
                if sid is None or tid is None:
                    continue
                edges.append(
                    {
                        "source": f"n:{sid}",
                        "target": f"n:{tid}",
                        "kind": "manual",
                        "label": str(me.get("label") or ""),
                        "manual": True,
                    }
                )
        except Exception:  # noqa: BLE001 - 老库无表时安静跳过
            pass

        edges = [
            e
            for e in edges
            if e["source"] in valid_ids and e["target"] in valid_ids
        ]

        return {
            "nodes": nodes,
            "edges": edges,
            "stats": {
                "nodes": len(nodes),
                "edges": len(edges),
                "notes": sum(1 for n in nodes if n["kind"] == "note"),
                "manuscripts": sum(1 for n in nodes if n["kind"] == "manuscript"),
                "partitions": sum(1 for n in nodes if n["kind"] == "partition"),
                "tags": sum(1 for n in nodes if n["kind"] == "tag"),
            },
        }

    # -- 三层分别成图（v71w）------------------------------------------
    def build_three_trees(self, limit: int = 400) -> dict[str, Any]:
        """一次返回 A / B / C 三棵树。

        ## 为什么一次返回而不是让前端请求三次

        三层切换要**瞬时**响应（用户会在 A/B/C 之间来回点）。
        每切一次发一次 HTTP，再叠加图谱的力导向布局计算，会有明显的停顿。
        一次拿全，前端本地切换，体感是即时的。

        代价是首屏数据量变大 —— 但这台机器本地库只有几十条笔记，
        实测 payload 不到 100KB，可以接受。真到几千条时再改成按需加载。

        ## 三层各自独立

        每棵树是 `build(level=...)` 的结果，**互不混色**。用户要求
        「三棵树上的节点可以各自有自己的关系」，所以层间不画跨层边 ——
        一篇 A 层原素材和它的 B 层提炼稿在库里是两条独立笔记，
        跨层连线会让"这棵树上到底有什么"变得含糊。
        """
        trees: dict[str, Any] = {}
        meta = {
            "inbox": {"key": "inbox", "label": "A 层 · 原素材", "dir": "01_Inbox"},
            "processed": {"key": "processed", "label": "B 层 · 提炼稿", "dir": "02_Processed"},
            "note": {"key": "note", "label": "C 层 · 原创", "dir": "03_Notes"},
        }
        for key in ("inbox", "processed", "note"):
            try:
                data = self.build(
                    limit=limit,
                    include_tags=True,
                    include_partitions=True,
                    level=key,
                )
            except Exception:  # noqa: BLE001 - 单层失败不该让整页空白
                data = {"nodes": [], "edges": [], "stats": {"nodes": 0, "edges": 0}}
            data["meta"] = meta[key]
            trees[key] = data
        return {"trees": trees}

    # -- 节点编辑（v71w）----------------------------------------------
    def rename_node(self, note_path: str, new_title: str) -> dict[str, Any]:
        """给节点改名：**改文件名 + 改 title 字段**。

        用户要求「知识图谱中的节点要能点击进行操作删改移动操作」。

        为什么两处都改：
          · 文件名是 md 的身份（双链 `[[...]]` 靠它解析）
          · title 是展示名（图谱/列表读它）

        只改一个会出现"重命名后双链断了"或"列表还是旧名"。
        这里先改文件（失败就整体放弃），再更新索引。
        """
        from app.core.config import get_config
        from app.services.index_service import get_index_service

        new_title = (new_title or "").strip()
        if not new_title:
            raise ValueError("标题不能为空")

        p = Path(str(note_path))
        if not p.exists():
            raise FileNotFoundError(f"文件不存在：{note_path}")

        safe = _safe_filename(new_title)
        target = p.with_name(safe + ".md")
        if target != p and target.exists():
            raise ValueError(f"同名文件已存在：{target.name}")

        # v71ac 批次 2：capture 必须在物理改名前（旧路径快照）
        from app.services import relink_service as rs

        root = Path(get_config().vault.path)
        if target != p:
            cap = rs.capture(root)  # 必须在物理改名前
            p.rename(target)
            old_rel = p.resolve().relative_to(root.resolve()).as_posix()
            new_rel = target.resolve().relative_to(root.resolve()).as_posix()
            rel = rs.relink_with_capture(
                cap, [rs.PathChange(old_rel, new_rel)], new_title=new_title
            )
            if rel.errors:
                logging.getLogger(__name__).warning("图谱改名后重链有错误：%s", rel.errors)

        # 更新 frontmatter/正文里的 title，再重建这篇的索引
        try:
            from app.core import vault as vault_mod

            note = vault_mod.read_note(target)
            if note is not None:
                fm = dict(note.frontmatter)
                fm["title"] = new_title
                vault_mod.write_note_atomic(target, fm, note.body)
        except Exception:  # noqa: BLE001 - 写 frontmatter 失败不该回滚改名
            pass

        try:
            get_index_service().reindex_one(target)
        except Exception:  # noqa: BLE001
            pass

        # 校验确实落在库里（防止改到库外的文件）
        root = Path(get_config().vault.path)
        try:
            target.resolve().relative_to(root.resolve())
        except (ValueError, OSError) as exc:
            raise ValueError(f"目标路径不在库内：{target}") from exc

        return {"ok": True, "path": target.as_posix(), "title": new_title}

    def move_node(self, note_path: str, target_dir: str) -> dict[str, Any]:
        """把节点移到库内另一个目录（A/B/C 层之间搬）。

        `target_dir` 是**相对库根**的目录（如 `02_Processed`）。
        只允许在库内移动 —— 出库就等于脱离索引，图谱会立刻看不到它。
        """
        import shutil

        from app.core.config import get_config
        from app.services.index_service import get_index_service

        root = Path(get_config().vault.path)
        src = Path(str(note_path))
        if not src.exists():
            raise FileNotFoundError(f"文件不存在：{note_path}")

        dest_dir = (root / target_dir.strip("/")).resolve()
        try:
            dest_dir.relative_to(root.resolve())
        except (ValueError, OSError) as exc:
            raise ValueError("目标目录不在库内") from exc
        dest_dir.mkdir(parents=True, exist_ok=True)

        dest = dest_dir / src.name
        if dest.resolve() == src.resolve():
            return {"ok": True, "path": src.as_posix(), "moved": False}
        if dest.exists():
            raise ValueError(f"目标位置已有同名文件：{dest.name}")

        # v71ac 批次 2：capture 必须在物理移动前；relink 统一处理路径与双链
        from app.services import relink_service as rs

        cap = rs.capture(root)
        old_rel = src.resolve().relative_to(root.resolve()).as_posix()
        new_rel = dest.resolve().relative_to(root.resolve()).as_posix()
        shutil.move(str(src), str(dest))
        rel = rs.relink_with_capture(cap, [rs.PathChange(old_rel, new_rel)])
        if rel.errors:
            logging.getLogger(__name__).warning("图谱移动后重链有错误：%s", rel.errors)
        try:
            get_index_service().reindex_one(dest)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "path": dest.as_posix(), "moved": True, "relink": rel.as_dict()}

    # -- 手动关系（v71w）----------------------------------------------
    def add_edge(self, source_path: str, target_path: str, label: str = "") -> dict[str, Any]:
        """手动连一条关系边（用户要求「各自有自己的关系」）。

        存到 `graph_edges` 表，与"正文双链自动推导的边"分开：
        自动边由 md 内容决定（改了内容就变），手动边是用户显式声明，
        **不随内容变动消失**。两者在返回时合并，手动边带 `manual: true`。
        """
        s = str(source_path).strip()
        t = str(target_path).strip()
        if not s or not t:
            raise ValueError("两端都要有笔记")
        if s == t:
            raise ValueError("不能连自己")
        ts = now_iso()
        self.db.write(
            lambda conn: conn.execute(
                "INSERT INTO graph_edges(source_path, target_path, label, created_at) "
                "VALUES(?,?,?,?) "
                "ON CONFLICT(source_path, target_path) DO UPDATE SET label=excluded.label",
                (s, t, (label or "").strip(), ts),
            )
        )
        return {"ok": True, "source": s, "target": t, "label": label}

    def remove_edge(self, source_path: str, target_path: str) -> dict[str, Any]:
        s = str(source_path).strip()
        t = str(target_path).strip()
        self.db.write(
            lambda conn: conn.execute(
                "DELETE FROM graph_edges WHERE source_path=? AND target_path=?",
                (s, t),
            )
        )
        return {"ok": True}

    def manual_edges(self) -> list[dict[str, Any]]:
        try:
            rows = self.db.query(
                "SELECT source_path, target_path, label FROM graph_edges"
            )
        except Exception:  # noqa: BLE001 - 老库没有这张表时别让整页崩
            return []
        return [dict(r) for r in rows]

    # -- 目录树（快速跳转用）------------------------------------------
    def vault_tree(self) -> list[dict[str, Any]]:
        """vault 目录树：目录 → 子目录 / md 文件。"""
        from app.core.config import get_config

        root = get_config().vault.path

        def _walk(path: Path) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            try:
                entries = sorted(path.iterdir(), key=lambda p: (p.is_file(), p.name))
            except OSError:
                return out
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.is_dir():
                    children = _walk(entry)
                    rel = entry.relative_to(root).as_posix()
                    # v71ac：分区=文件夹。目录节点直接带 partition_id / layer，
                    # 前端知识库树与归类面板读同一张 partitions 表，不再各算各的。
                    from app.services import folder_service as _fs, partition_service

                    pp = _fs.partition_path_from_dir(rel)
                    prow = None
                    if pp:
                        try:
                            prow = partition_service.get_partition_service().get_by_path(pp)
                        except Exception:  # noqa: BLE001 - 树只读，查不到就当普通目录
                            prow = None
                    out.append(
                        {
                            "kind": "dir",
                            "name": entry.name,
                            "path": rel,
                            "children": children,
                            "layer": _fs._layer_of(rel),
                            "partition_id": int(prow["id"]) if prow else None,
                            "partition_path": pp or None,
                            "isPartition": bool(prow),
                        }
                    )
                elif entry.suffix.lower() == ".md":
                    out.append(
                        {
                            "kind": "file",
                            # v70p：与图谱节点同名（都去掉日期前缀），
                            # 左右两边一眼能对上。原始文件名仍在 path 里。
                            "name": re.sub(
                                r"^\d{4}-\d{2}-\d{2}-", "", entry.stem
                            ),
                            "path": entry.relative_to(root).as_posix(),
                            "children": [],
                        }
                    )
            return out

        return _walk(Path(root))


_service: GraphService | None = None


def get_graph_service() -> GraphService:
    global _service
    if _service is None:
        _service = GraphService()
    return _service
