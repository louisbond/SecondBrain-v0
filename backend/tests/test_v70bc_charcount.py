"""字数显示必须与原文框同源，且加载中不显示（v70bc，2026-11-27）。

## 两次迭代的教训

### v70bb：两个数字来自不同条目

| 位置 | 取值 | 来源 |
|---|---|---|
| 元信息 | `current.raw_length` | 列表接口（3 秒轮询） |
| 原文框 | `ContentEditor` 自算 | `/items/{id}/content` |

两条独立异步链路 → 「2911 字 vs 473 字」属于不同条目。
修法：元信息改用 `detailBody` 的长度。

### v70bc：我的修法引入了新问题

```js
if (body.trim()) return body.trim().length
return Number(current.value?.raw_length ?? 0)   // ← 回退
```

详情还没加载时回退到 `raw_length` → 出现「元信息 819 字 / 原文 0 字」。
**把一个"两个都错"换成了一个"有数字没内容"**，看起来更像坏了。

正确做法：加载中**两边都不给数字**（原文框显示「加载中…」，
元信息也不显示字数），详情到了再一起显示。

## 本文件守什么

① 模板不以 `current.raw_length` 作为显示字数
② 有 `loadingDetail` 判断，加载中不给数字
③ 原文框与元信息用同一个 computed
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REVIEW_SECTION = (
    BACKEND_DIR.parent / "frontend" / "src" / "views" / "workbench" / "ReviewSection.vue"
)


def _src() -> str:
    return REVIEW_SECTION.read_text(encoding="utf-8")


def test_meta_count_does_not_use_raw_length_directly() -> None:
    """模板里不能直接把 `current.raw_length` 当字数显示。

    那是列表字段，与原文框（详情接口）不同源 —— 这正是 2911 vs 473 的成因。
    """
    t = _src()
    # 允许出现在注释里，但不能在插值里
    assert "{{ current.raw_length" not in t, (
        "元信息又直接用了 current.raw_length —— 会和原文框串成不同条目"
    )


def test_meta_count_uses_shared_computed() -> None:
    """字数只能有一个出处，且不能再用列表字段。

    ## v71t 调整（2026-11-30）

    原来这里断言 `{{ shownCharCount }}` 必须出现在模板里 —— 那是
    元信息行显示字数的实现方式。

    但用户第二次截图指出：头部写「待审阅 · 未入 A 层　5141 字」，
    紧接着正文框标题行又写「📄 原文　5141 字」，**同一个数上下两行**。
    所以元信息那处已经被删掉，字数只保留正文框那一处。

    本用例要守的是 v70bb 那个 bug 的**根因**：不能两处各自算一套。
    所以判据改成：`shownCharCount` 必须存在（仍是唯一派生源），
    而**不允许**退回 `current.raw_length` 直接插值。
    """
    t = _src()
    assert "shownCharCount" in t, "缺 shownCharCount（唯一的字数派生源）"
    # 元信息那处已删（v71t），但也不能被 raw_length 顶上来
    assert "{{ current.raw_length" not in t, (
        "又直接拿列表字段当字数 —— 会和原文框串成不同条目（v70bb 原 bug）"
    )
    # 正文框那处仍在用（ContentEditor 自己算，与 detailBody 同源）
    assert "ContentEditor" in t, "正文框不见了"


def test_loading_state_hides_count() -> None:
    """加载中必须**不显示数字**（返回 null），而不是回退到 raw_length。"""
    t = _src()
    # 取 computed 定义那一段
    i = t.find("const shownCharCount")
    assert i > 0, "找不到定义"
    block = t[i : i + 900]
    assert "loadingDetail" in block, (
        "shownCharCount 没判断 loadingDetail —— 加载中会回退到列表字数，"
        "出现「819 字 / 原文 0 字」"
    )
    assert "return null" in block, "加载中应返回 null（不给数字）"


def test_loading_state_renders_hint() -> None:
    """元信息在加载中要显示「加载中…」，与原文框状态一致。"""
    t = _src()
    assert "加载中…" in t, "元信息缺加载态提示"


def test_short_content_badge_guards_null() -> None:
    """「内容较短」的判据要防 null（否则 null < 500 会误判）。

    ## v71t 修正（2026-11-30）

    原实现取「内容较短」前 600 字符来查判据。我在它上方加了几行注释后
    判据被挤出窗口，测试变红 —— 但**代码根本没坏**，是注释把它推远了。

    这正是这个仓库反复踩的坑：`in` 断言会被注释误导（v71l 的 `os._exit`、
    v71s 的「✓ 完成」）。所以先把注释剥掉，再按整句找 `v-if`。
    """
    t = _src()
    # 剥掉 HTML 注释（保留代码），避免注释里的字面量影响判断
    code = re.sub(r"<!--.*?-->", "", t, flags=re.S)
    i = code.find("内容较短")
    assert i > 0, "找不到「内容较短」提示"
    # 从提示文字往回找它所在的标签 v-if
    block = code[max(0, i - 400) : i]
    assert "shownCharCount !== null" in block or "shownCharCount != null" in block, (
        "内容较短判据没防 null —— 加载中会被当成「内容过短」"
    )
