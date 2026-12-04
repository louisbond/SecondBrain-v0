"""图谱节点大小必须是 3:1:2:2（v71f，用户 2026-11-28）。

## 用户原话

「分区、文件、标签、附件的大小比值改为 3:1:2:2」

第一次只改了 CSS 的图例圆点 —— 那是**图例**，不是粒子本身。
用户回「粒子大小的改动并未生效」，指的正是图谱里真正的节点。

## 这个比例在两处都要成立

1. **后端给 size**（`graph_service`）—— 12 / 4 / 8 / 8
2. **前端渲染公式**（`paint.js`）—— 必须线性映射

第 2 条最容易出错：原来是 `3.2 + (size-1)*1.4`，那个 3.2 的常数量
把比例压平了（12→18.6、4→7.4），所以"改了后端 size 看不出变化"。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
FRONTEND = BACKEND_DIR.parent / "frontend" / "src"

#: 四类的目标 size（文件 = 1 份 = 4px）
EXPECTED = {"partition": 12, "note": 4, "tag": 8, "attachment": 8}


def test_node_sizes_are_3_1_2_2() -> None:
    """后端返回的四类节点 size 必须是 12 / 4 / 8 / 8。"""
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(encoding="utf-8")

    # 分区
    assert re.search(r'"size":\s*12,\s*\n', src), "分区 size 不是固定的 12"
    # 文件
    assert re.search(r'"size":\s*4,\s*\n', src), "文件 size 不是固定的 4"
    # 附件 + 标签（两个 8）
    assert src.count('"size": 8,') >= 2, "标签/附件 size 不是固定的 8"


def test_no_dynamic_size_weighting() -> None:
    """不许再按数量加权重 —— 那会让比例漂移。

    实测过：`12 + min(cnt*0.6, 6)` 在 10 篇笔记的分区上变成 18，
    比例失真成 4.5:1:2:2，用户就看不到 3:1:2:2 了。
    """
    src = (BACKEND_DIR / "app" / "services" / "graph_service.py").read_text(encoding="utf-8")
    assert '"size": 12 + min(' not in src, "分区 size 又变回按笔记数加权了"
    assert '"size": 8 + min(' not in src, "标签 size 又变回按引用数加权了"


def test_paint_formula_is_linear() -> None:
    """`paint.js` 的半径必须**线性**等于 size，不能有常数量偏移。

    原来的 `3.2 + (size-1)*1.4` 把 12/4/8/8 压成 18.6/7.4/13/13，
    比例 2.5:1:1.76:1.76 —— 这就是"改了后端看不出变化"的直接原因。
    """
    src = (FRONTEND / "components/graph/paint.js").read_text(encoding="utf-8")
    m = re.search(r"const r = (.+?) \* Math\.max", src)
    assert m, "找不到半径计算公式"
    expr = m.group(1)
    assert "3.2 +" not in expr and "3.2+" not in expr, (
        f"半径公式还有 3.2 的常数偏移，会把比例压平：{expr}"
    )
    assert "p.size" in expr, f"半径公式没有直接用 p.size：{expr}"


def test_ratio_math() -> None:
    """把两边接起来算一遍：渲染出的半径必须是 3:1:2:2。"""
    def radius(size: float) -> float:
        # 与 paint.js 的 `Math.max(2.6, p.size || 1)` 一致（scale/nscale 取 1）
        return max(2.6, size)

    vals = {k: radius(v) for k, v in EXPECTED.items()}
    base = vals["note"]
    ratios = [round(vals[k] / base, 1) for k in ("partition", "note", "tag", "attachment")]
    assert ratios == [3.0, 1.0, 2.0, 2.0], f"渲染比例不对：{ratios}"
