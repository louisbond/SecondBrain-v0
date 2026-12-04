"""审阅区与核准区的职责边界（v71u，2026-11-30）。

## 用户原话

「你全放审阅区，那核准区是干什么用的，你能不能弄清各部分的职责在更改啊」

## 出了什么问题

`pending_review` / `ai_failed` 同时出现在两个区域的白名单里：

| 区域 | 白名单 | 动作 |
|---|---|---|
| 采集区「审阅」 | `extracted` + `pending_review` + `ai_failed` + `extract_failed` | 审阅通过 → 写 **A 层** |
| 加工区「核准」 | `pending_review` + `ai_failed` | 核准 → 写 **B 层** |

于是同一条素材在两处同时出现，而审阅区那个按钮写着「审阅通过（A 层）」
—— 可它**早就在 A 层了**（`inbox_path` 指向 `01_Inbox`），按下去是空操作。

实测数据坐实了这一点：

```
id=5 extracted       inbox=data/cache/review/...      ← 缓存区，未入 A 层
id=2 pending_review  inbox=ChaoNaoKu/01_Inbox/...     ← 已在 A 层
```

而那 3 条 `pending_review` 在采集区审阅里躺着，加工区核准区里也有。

## 正确边界（用户 2026-11-22 确认过的流程）

```
解析 → 等待 → 采集中 → 待审阅（extracted，缓存区，未入 A）
  →【审阅通过】→ 待加工（raw_ready，已在 A）
  →【AI 总结】→ 待手核（pending_review，已在 A）
  →【核准】→ 写 B 层
```

判据是**单一的**：「还没写入 A 层」→ 审阅区。其余归加工区。

## 本文件钉住什么

① 后端白名单 = {extracted, extract_failed}
② 前端 REVIEWABLE 与后端逐项相等（不各自维护期望值）
③ 准入表 ⊆ 展示表（这条不变式被打破就说明职责又混了）
④ `pending_review` / `ai_failed` 不出现在审阅链路的任何白名单里
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO = BACKEND_DIR.parent
FRONTEND = REPO / "frontend" / "src"

sys.path.insert(0, str(BACKEND_DIR))

#: 已进入 A 层、属于加工区核准区的状态。
INBOX_SIDE = ("pending_review", "ai_failed")
#: 还停在缓存区、属于审阅区的状态。
CACHE_SIDE = ("extracted", "extract_failed")


def _read(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


def _strip_comments(src: str) -> str:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(ln.split("//")[0] for ln in src.splitlines())


def _extract_states(src: str, name: str) -> set[str]:
    """从 `export const NAME = [ ... ]` 里抠出字符串项。

    ## 为什么要容忍三种写法

    实测踩过：`REVIEWABLE` 是多行数组（每项后跟逗号），
    而 `APPROVE_READY = ['extracted']` 是**单行**——最后一项后面是 `]` 不是逗号。
    只用 `'([a-z_]+)'\\s*[,\\n]` 会把它当成空数组，
    于是「准入 ⊆ 展示」变成 `set() ⊆ {...}` 恒真，测试假绿。

    所以这里的字符类把 `]` 也算作合法终止符。
    """
    i = src.index(f"export const {name} = [")
    body = src[i : src.index("]", i) + 1]
    return set(re.findall(r"'([a-z_]+)'\s*[,\]\n]", body))


# ------------------------------------------------------------------ 后端白名单


def test_backend_whitelist_is_pre_inbox_only() -> None:
    """审阅区白名单只能有「还没入 A 层」的状态。"""
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    assert set(_REVIEW_QUEUE_STATUSES) == set(CACHE_SIDE), (
        f"审阅区白名单 = {sorted(_REVIEW_QUEUE_STATUSES)}，"
        f"应为 {sorted(CACHE_SIDE)}（还没入 A 层的那些）"
    )


def test_inbox_side_states_not_in_review_whitelist() -> None:
    """已在 A 层的状态不能出现在审阅区白名单。"""
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    for st in INBOX_SIDE:
        assert st not in _REVIEW_QUEUE_STATUSES, (
            f"{st} 已经写进 A 层并跑过 AI —— 它属于加工区核准区，"
            f"再放进审阅区就会同一条素材显示两遍（用户 2026-11-30）"
        )


def test_confirm_collect_normal_path_is_extracted_only() -> None:
    """审阅通过的**正常路径**必须只收 extracted。

    `acceptable` 里允许留 pending_review / ai_failed 作兼容兜底，
    但注释必须说清那是异常路径 —— 否则后来者会以为这是设计意图。
    """
    src = (BACKEND_DIR / "app" / "api" / "routes" / "items.py").read_text(encoding="utf-8")
    i = src.index('@router.post("/{item_id}/confirm-collect")')
    body = src[i : i + 4000]
    assert "正常路径只有 extracted" in body or "正常路径**只会**收到" in body, (
        "confirm-collect 没说明正常路径只收 extracted —— "
        "v68 那个「三种状态都接受」的注释会误导人以为这是设计的正常入口"
    )


# ------------------------------------------------------------------ 前端白名单


def test_frontend_reviewable_equals_backend() -> None:
    """前端 `REVIEWABLE` 必须与后端白名单**逐项相等**。

    两边各自维护一份期望值不行 —— "期望值写错"和"实现写错"看起来一样。
    这里直接从后端常量取，和前端数组做集合比对。
    """
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    fe = _extract_states(_read("composables/review/stages.js"), "REVIEWABLE")
    assert fe, "REVIEWABLE 解析为空 —— 正则又漏了某种写法"
    assert fe == set(_REVIEW_QUEUE_STATUSES), (
        f"前端 REVIEWABLE {sorted(fe)} ≠ 后端 {sorted(_REVIEW_QUEUE_STATUSES)}"
    )


def test_frontend_approve_ready_subset_of_reviewable() -> None:
    """准入 ⊆ 展示 —— 这条不变式一破就说明职责又混了。

    v71u 之前 `APPROVE_READY` 含 pending_review / ai_failed，
    而它们本轮被移出 REVIEWABLE。若不一起改，准入表就指向
    审阅区根本不会显示的状态，`review-visibility.test.mjs` 当场报红。
    """
    src = _read("composables/review/stages.js")
    rev = _extract_states(src, "REVIEWABLE")
    approved = _extract_states(src, "APPROVE_READY")

    assert rev, "REVIEWABLE 解析为空 —— 正则又漏了某种写法"
    assert approved, "APPROVE_READY 空了 —— 没人能点审阅通过了"
    assert approved <= rev, (
        f"准入 {sorted(approved)} 不是展示 {sorted(rev)} 的子集 —— "
        f"会对着看不见的条目放行"
    )
    for st in INBOX_SIDE:
        assert st not in approved, (
            f"{st} 不该能「审阅通过」—— 它在 A 层了，下一步是核准（写 B 层）"
        )


# ------------------------------------------------------- 两个区域不该收同一批


def test_review_and_approve_sets_are_disjoint() -> None:
    """审阅区白名单与核准区白名单必须互斥（同一条只能属于一边）。

    核准区由 `review_service.list_pending`（pending_review）与
    `list_ai_failed`（ai_failed）构成 —— 正好是 INBOX_SIDE。
    """
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    review_side = set(_REVIEW_QUEUE_STATUSES)
    approve_side = set(INBOX_SIDE)
    overlap = review_side & approve_side
    assert not overlap, (
        f"这些状态同时被审阅区和核准区收取：{sorted(overlap)} —— "
        f"同一条素材会在两个区域各显示一次"
    )


def test_review_service_pending_covers_inbox_side() -> None:
    """核准区必须真的收 pending_review（不能因为审阅区收紧而被饿死）。"""
    src = (BACKEND_DIR / "app" / "services" / "review_service.py").read_text(encoding="utf-8")
    # 只查代码，不查注释
    code = _strip_comments(src)
    assert "status = 'pending_review'" in code, (
        "list_pending 不再收 pending_review —— 核准区会变空"
    )
    assert "status = 'ai_failed'" in code, (
        "list_ai_failed 不再收 ai_failed —— AI 失败的条目无处可去"
    )
