"""审阅区状态白名单必须**只有一处定义**（v71o，2026-11-30）。

## 为什么要专门一条测试

"哪些状态要出现在审阅区"原本散在五处：

| 位置 | 说明 |
|---|---|
| `backend/app/services/ingest_service.py` | `_REVIEW_QUEUE_STATUSES`（唯一定义源） |
| `backend/app/services/workbench_service.py` | 直接 import 上面那个 ✅ |
| `frontend/src/composables/review/stages.js` | `REVIEWABLE`（一份副本） |
| `frontend/src/composables/review/emptyDiag.js` | 原来是副本，v71o 改成派生 ✅ |
| `backend/tests/diag_review.py` | 原来是副本、**已过期**，v71o 改成 import ✅ |

后端两处早就同源了。前端那处跨语言没法 import，只能靠这条测试比对。

## 已经出过的事故

- v70g：漏了 `extract_failed` → 失败素材从审阅区彻底消失
- v70s 之前：漏过 `extracting`
- v71d 之后：`queued` / `extracting` 移出白名单，但 `diag_review.py`
  和 `_verify_v70m.py` 里的副本没跟上 → 诊断工具给出**错误结论**

最后那类最隐蔽：功能是对的，**诊断工具在骗人**。

## 本文件怎么测

读两边的源码文件、解析出状态列表、逐一比对。
不 import 前端（那是 .js），但读源码足够——两个文件格式都很稳定。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
FRONTEND_REVIEW = REPO_DIR / "frontend" / "src" / "composables" / "review"

sys.path.insert(0, str(BACKEND_DIR))


def _backend_statuses() -> set[str]:
    from app.services.ingest_service import _REVIEW_QUEUE_STATUSES

    return set(_REVIEW_QUEUE_STATUSES)


def _frontend_reviewable() -> set[str]:
    """从 `stages.js` 里抠出 `REVIEWABLE` 数组的字面量。

    只取 `export const REVIEWABLE = [ ... ]` 这一段，避开同文件里
    `APPROVE_READY` 等其它数组。
    """
    src = (FRONTEND_REVIEW / "stages.js").read_text(encoding="utf-8")
    m = re.search(r"export const REVIEWABLE\s*=\s*\[(.*?)\]", src, re.S)
    assert m, "stages.js 里找不到 REVIEWABLE 数组 —— 是不是改名了？"
    body = m.group(1)
    # 去掉行注释再抠引号里的状态名
    body = re.sub(r"//[^\n]*", "", body)
    return set(re.findall(r"['\"]([a-z_]+)['\"]", body))


def test_backend_and_frontend_statuses_match() -> None:
    """后端 `_REVIEW_QUEUE_STATUSES` 与前端 `REVIEWABLE` 必须完全一致。

    破坏性验证：往 `stages.js` 的 REVIEWABLE 里加一个状态（或删一个），
    本用例立刻红。
    """
    back = _backend_statuses()
    front = _frontend_reviewable()

    only_back = back - front
    only_front = front - back
    assert not only_back, (
        f"后端有、前端没有：{sorted(only_back)} —— "
        f"这些状态在任务栏有数字，但审阅区看不到"
    )
    assert not only_front, (
        f"前端有、后端没有：{sorted(only_front)} —— "
        f"审阅区会显示后端不认为该显示的状态"
    )


def test_empty_diag_derives_from_stages() -> None:
    """`emptyDiag.js` 的 `REVIEW_QUEUE_STATES` 必须是派生，不能是硬编码副本。

    v71o 之前它自己列了一遍。内容虽然一样，但加状态时要改两处，
    漏改就出现"统计 3 条 / 队列 0 条"的假告警。
    """
    src = (FRONTEND_REVIEW / "emptyDiag.js").read_text(encoding="utf-8")
    assert "REVIEW_QUEUE_STATES = REVIEWABLE" in src, (
        "emptyDiag.js 又变回硬编码副本了 —— 应该 `= REVIEWABLE` 派生"
    )
    assert "from './stages.js'" in src or 'from "./stages.js"' in src, (
        "emptyDiag.js 没有从 stages.js 引入 REVIEWABLE"
    )


def test_diag_script_uses_backend_constant() -> None:
    """诊断脚本不能再硬编码一份（它曾经过期，给出错误结论）。"""
    src = (BACKEND_DIR / "tests" / "diag_review.py").read_text(encoding="utf-8")
    assert "_REVIEW_QUEUE_STATUSES" in src, (
        "diag_review.py 又自己写了一份白名单 —— 它上次就是这样过期的"
    )


def test_no_leftover_hardcoded_copy() -> None:
    """扫一遍两个 review 前端文件，不许再出现"手写四个状态"的数组。

    这条防的是"以后有人在别处又加一份"。
    """
    for name in ("stages.js", "emptyDiag.js"):
        src = (FRONTEND_REVIEW / name).read_text(encoding="utf-8")
        # 去掉注释，避免注释里提到的旧状态名误报
        code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
        code = re.sub(r"//[^\n]*", "", code)
        # 统计 'extract_failed' 作为字面量出现在数组里的次数
        if name == "emptyDiag.js":
            assert "'extract_failed'" not in code, (
                "emptyDiag.js 里又出现了字面量 'extract_failed' —— "
                "应该从 REVIEWABLE 派生，不要手写"
            )
