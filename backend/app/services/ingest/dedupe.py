"""采集去重与冲突决策（批次 6 第 2 步）。

## 这一层管什么

`IngestService.submit()` 原来把「该不该收这一条」的判断和「真的写进去」
混在同一个 100 行的循环里，分支是这样摊开的：

```
if 没 url            → rejected  empty_url
if source_url 命中且活着 → duplicates exact_duplicate
if 向量相似度 > 阈值   → similar   （可强制入库）
if INSERT 撞唯一约束   → rejected  duplicate_conflict
if 超出批量上限       → rejected  batch_limit
```

五个分支夹带着取值、拼消息、`continue`，想回答「什么情况下会被拒」
必须通读整个循环。这一步把它们收进一个函数 `evaluate()`，
返回一个 `Verdict`，`submit()` 只负责按 kind 分发。

## 与 url_parser 的分工

| 模块 | 回答 |
|---|---|
| `url_parser` | 这条链接**是什么**（平台、规范化 URL、要不要展开短链） |
| `dedupe` | 这条链接**该不该收**（已存在？很像？可以强制吗） |

两者都只读，都不写库。真正的写入仍在 `ingest_service` 里。

## 为什么 `duplicate_conflict` 不在这里

它是**写的时候才发现**的并发竞态（两个请求同时提交同一个 URL，
`INSERT` 撞 UNIQUE），不是事前判断。放在判断层会让人误以为
"判断过就一定不会冲突"。它留在 `submit()` 的写入分支里。

## 阈值口径

`score > threshold` 是**严格大于**，不是 `>=`。改这个符号会让
"刚好 0.85"的条目在两台机器上表现不一致（浮点表示差异），
所以这里保持原样并有用例锁住。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.services.ingest.url_parser import record_alive

#: 软提示的默认文案。放这里是因为它和"什么算相似"是同一件事的两面；
#: 前端目前不渲染它（见 ingest_service 的说明），但接口里带着。
SIMILAR_MESSAGE = "已有一条很像的，可强制入库"

#: Verdict.kind 的取值。`accept` 是"没发现问题，可以写"。
KIND_ACCEPT = "accept"
KIND_DUPLICATE = "duplicate"
KIND_SIMILAR = "similar"


@dataclass(frozen=True)
class Verdict:
    """一条采集条目的判定结果。

    :param kind: accept / duplicate / similar
    :param item_id: duplicate 时命中的那条条目 id
    :param title: duplicate 时命中的那条条目标题（**不是**本次提交的标题）
    :param status: duplicate 时该条目的当前状态
    :param candidates: similar 时的候选（含 score / note_path / title）
    """

    kind: str
    item_id: int | None = None
    title: str = ""
    status: str = ""
    candidates: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def accepted(self) -> bool:
        return self.kind == KIND_ACCEPT


def vault_hit(canonical: str) -> dict[str, Any] | None:
    """在**整个 md 库**里找这个链接是否已经存在过（v71e，用户 2026-11-28）。

    ## 为什么不能只查 items 表

    用户原话：「A 层已有的不采集」。

    `exact_hit` 只查 `items` 表。但表里那一行可能：
      · 被删了（`DELETE /api/items/{id}` 会删 items 行，md 留在回收站/库里）
      · 被重建过（`rebuild_items_from_inbox` 之前的状态）

    而 md 本身还在 `01_Inbox` / `02_Processed` / `03_Notes` 里。
    这时再次采集同一条链接，就会**重新抓取并覆盖掉已有的 md** ——
    实测后果：2026-11-28 用户的三条素材被重新采集的短字幕覆盖，
    从 9012/4277/2911 字变成 5931/2148/4773 字。

    ## 判据

    扫四个目录下所有 md 的 frontmatter `source_url`，与规范化后的 url 比。
      · `01_Inbox`（A 层原素材）
      · `02_Processed`（B 层提炼）
      · `03_Notes`（C 层原创，一般没有 source_url，但为完整性也扫）
      · `99_Archive` / `归档`

    命中就返回 `{path, title, layer}`，调用方据此告诉用户"这条已经在库里了"。

    **只读**：只解析 frontmatter，不写任何文件。命中数很少时开销可忽略
    （全库几百个 md，frontmatter 只读前几十行）。
    """
    from app.core.config import get_config
    from app.core.vault import read_note

    try:
        vault = Path(str(get_config().vault.path))
    except Exception:  # noqa: BLE001
        return None
    if not vault.is_dir():
        return None

    # vault 里的四层 + **采集暂存区**。
    #
    # 暂存区（`<data>/cache/review/`）也必须扫：那是「已采但还没审阅通过」
    # 的素材，正文已经抓好了、用户可能已经补过手稿。再次采集同一条链接
    # 会重新抓取并覆盖它 —— 2026-11-28 三条素材被短字幕覆盖就是这么来的。
    # 判重不分"在库外还是库内"，只要这份内容已经存在就不该重抓。
    targets: list[tuple[Path, str]] = []
    for dirname, label in (
        ("01_Inbox", "A 层原素材"),
        ("02_Processed", "B 层提炼"),
        ("03_Notes", "C 层原创"),
        ("99_Archive", "归档"),
        ("归档", "归档"),
    ):
        d = vault / dirname
        if d.is_dir():
            targets.append((d, label))
    _review = Path(str(get_config().data_dir)) / "cache" / "review"
    if _review.is_dir():
        targets.append((_review, "采集暂存区"))

    for d, label in targets:
        for md in d.rglob("*.md"):
            try:
                note = read_note(md)
            except Exception:  # noqa: BLE001
                continue
            if note is None:
                continue
            url = str((note.frontmatter or {}).get("source_url") or "").strip()
            if not url:
                continue
            if _same_url(url, canonical):
                return {
                    "path": str(md),
                    "title": str((note.frontmatter or {}).get("title") or ""),
                    "layer": label,
                }
    return None


def _same_url(a: str, b: str) -> bool:
    """两个 url 是否指向同一条内容（容错比较）。

    为什么不直接 `==`：库里存的是**采集当时**规范化后的结果，而不同时期
    平台的追踪参数（`?spm=` / `&vd_source=`）清得程度不一样。所以对两边
    都跑一遍规范化再比。

    `canonical_source_url` 需要 platform 参数才能抽出 B 站 bvid 这类主键，
    但对本函数来说"两边都规范化后相等"已经足够 —— 拿不到 platform 时
    传空串，它会退化成 `normalize_url`（仍是有效的容错比较）。
    """
    if not a or not b:
        return False
    if a == b:
        return True
    try:
        from app.core.parser import canonical_source_url

        if canonical_source_url(a, "") == canonical_source_url(b, ""):
            return True
    except Exception:  # noqa: BLE001 - 规范化失败就退回裸比较
        pass
    return False


def exact_hit(db: Any, canonical: str) -> dict[str, Any] | None:
    """`source_url` 精确命中**且记录还活着**的那一条。

    为什么必须过 `record_alive`：命中一条 md 已被删掉的死记录时，
    判成"已存在"会让用户永远采不进来（2026-11-23 的真实反馈）。
    死记录的正确处理是「复活它」——由 `ingest_service._insert_item` 负责。

    为什么用 `canonical`（规范化后）而不是原始 url：短链展开 + 平台
    规范化之后才是稳定的主键，原始 url 的大小写/追踪参数各不相同。
    """
    row = db.query_one(
        "SELECT id, title, status, raw_text, inbox_path FROM items "
        "WHERE source_url = ?",
        (canonical,),
    )
    if row is None:
        return None
    entry = dict(row)
    return entry if record_alive(entry) else None


def similar_candidates(
    url: str, title: str, threshold: float, top_k: int = 3
) -> tuple[dict[str, Any], ...]:
    """向量软提示：标题相似的已有笔记。

    **没有标题就返回空** —— `similar_to_incoming` 只对标题做向量，
    空标题会编码出无意义向量，召回一堆噪声。

    整个函数吞掉异常：embedding 不可用 / 模型没加载 / 库里没有向量，
    都只是"没有软提示"，不该让整批提交失败。
    """
    if not title:
        return ()
    try:
        from app.services.embedding_service import get_embedding_service

        svc = get_embedding_service()
        if not svc.available():
            return ()
        hits = svc.similar_to_incoming(url, title, top_k=top_k)
        # 严格大于：见模块注释的阈值口径
        return tuple(h for h in hits if h.get("score", 0) > threshold)
    except Exception:  # noqa: BLE001 - 软提示失败不该阻断提交
        return ()


def evaluate(
    *,
    db: Any,
    canonical: str,
    title: str,
    force: bool,
    threshold: float,
    top_k: int = 3,
) -> Verdict:
    """判断这一条该不该收。

    顺序是有意义的：**精确重复优先于相似提示**。一条链接如果真的已经
    在库里，说"已有一条很像的"是误导 —— 它就是同一条。

    :param force: 用户明确要求强制入库（`force_similar` 全局开关
        或条目级 `force`）。它**只能绕过相似提示，绕过不了精确重复**：
        同一条链接采两次没有意义，只会把已有内容覆盖掉。
    """
    hit = exact_hit(db, canonical)
    if hit is not None:
        return Verdict(
            kind=KIND_DUPLICATE,
            item_id=int(hit["id"]),
            title=str(hit.get("title") or ""),
            status=str(hit.get("status") or ""),
        )

    # v71e（用户 2026-11-28）：「A 层已有的不采集」。
    #
    # items 表里没有，但 md 还在库里的情况必须拦 —— 否则会重新抓取并
    # **覆盖掉已有的 md**（实测把 9012 字的正文覆盖成 5931 字）。
    vhit = vault_hit(canonical)
    if vhit is not None:
        return Verdict(
            kind=KIND_DUPLICATE,
            title=str(vhit.get("title") or ""),
            status=f"已在{vhit.get('layer')}",
        )

    if force:
        return Verdict(kind=KIND_ACCEPT)

    candidates = similar_candidates(canonical, title, threshold, top_k=top_k)
    if candidates:
        return Verdict(kind=KIND_SIMILAR, candidates=candidates)

    return Verdict(kind=KIND_ACCEPT)
