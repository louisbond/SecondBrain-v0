"""「告警说 3504 字，原文框却空」的回归测试（v71ab，2026-12-01）。

## 用户报的现象

截图：审阅区选中一条，黄条写「内容可能不完整：71.4 分钟的视频只取到
3504 字」，可下面的原文框是「（还没有正文 —— 点右上「编辑」可以自己写字）」。

## 根因：两个字段的来源不同

* 告警读 `items.raw_text`（`incomplete_reason` 直接数 `len(body)`）；
* 原文框读 `/api/items/{id}/content` 的 `body`（从 md 文件解析），
  前端 `bodyLines = splitBody(d.body || d.text)` —— **优先 body**。

采集走 `need_transcript` 分支时，md 故意写占位等转写，正文只暂存在
`raw_text`。转写若没跑成功但条目仍被标成 `extracted`（有字幕但很短、
OCR 补写失败等），`raw_text` 有内容而 md 停在占位 → 告警说有字、原文框空。

## 修法

在 `_mark_raw_ready` 这个**三条分支的汇聚点**补齐 md 正文。
只在失败路径（948 行）补是不够的 —— 这个项目已经因为「加在分支上」栽过多次。

## 能证伪

把 `_mark_raw_ready` 里新增的调用去掉，test_mark_raw_ready_flushes_raw_text 会红。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.ingest import inbox_doc  # noqa: E402


def test_content_endpoint_prefers_md_body_over_raw_text() -> None:
    """锁定现象的机制：content 接口的 body 来自 md，不是 raw_text。

    这条不动产品代码 —— 它证明"两个字段会分叉"是真实契约，
    所以必须在采集收尾把它们同步，不能指望前端自己发现。
    """
    src = (BACKEND_DIR / "app" / "api" / "routes" / "items.py").read_text(encoding="utf-8")
    start = src.index("async def get_item_content(")
    end = src.index("async def get_item_audio(", start)
    fn = src[start:end]
    assert "parse_frontmatter" in fn, "content 的 body 应该来自 md 文件"
    assert '"body": body' in fn, "content 返回的 body 应该是 md 正文"


def test_placeholder_md_would_render_empty() -> None:
    """md 里是占位时，前端 cleanBody 会剔掉 → 原文框空。"""
    assert inbox_doc.is_placeholder_text(inbox_doc.PLACEHOLDER_PENDING)


def test_mark_raw_ready_flushes_raw_text_to_inbox() -> None:
    """汇聚点必须把 raw_text 补进 md —— 否则告警有字、正文空。"""
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    start = src.index("def _mark_raw_ready(")
    end = src.index("\ndef ", start + 10)
    fn = src[start:end]
    assert "_flush_raw_text_to_inbox(item_id)" in fn, (
        "_mark_raw_ready 没把 raw_text 补进 md —— "
        "有字幕但转写没跑时，告警说有字、原文框空"
    )


def test_flush_runs_before_warning_and_transition() -> None:
    """补正文要在状态迁移和告警之前 —— 迁移会改 frontmatter 的 status。"""
    src = (BACKEND_DIR / "app" / "workers" / "pipeline.py").read_text(encoding="utf-8")
    start = src.index("def _mark_raw_ready(")
    end = src.index("\ndef ", start + 10)
    fn = src[start:end]
    flush = fn.index("    _flush_raw_text_to_inbox(item_id)\n")
    warn = fn.index("    _mark_content_warning(item_id, dur_snapshot)\n")
    trans = fn.index("        ingest.transition(\n")
    assert flush < warn < trans, (
        "顺序错了：补正文 → 告警 → 状态迁移。"
        "_flush 自己会重写 frontmatter，晚于迁移就会把 status 倒退"
    )


def test_staged_items_must_show_body_from_cache_md() -> None:
    """缓存区条目（staged）的正文必须显示 —— 不能等它进了 A 层。

    用户 2026-12-01 第二次反馈：「就算是在缓存区也要在原文显示啊」。
    审阅区所有条目按定义都还在缓存区（`staged=True`、`待审阅 · 未入 A 层`），
    如果只有 A 层 md 才能显示正文，整个审阅区就永远是空的。

    接口契约：有 inbox_path（哪怕指向 cache/review/）就解析那个 md 的 body。
    """
    src = (BACKEND_DIR / "app" / "api" / "routes" / "items.py").read_text(encoding="utf-8")
    start = src.index("async def get_item_content(")
    end = src.index("async def get_item_audio(", start)
    fn = src[start:end]
    assert "path.exists()" in fn, "缓存区 md 文件存在时必须解析它"
    assert "parse_frontmatter(path.read_text" in fn, "必须读缓存区 md 的正文"
    # 且不能因为 staged 就把正文藏起来
    assert "staged" not in fn, "content 接口不该因为条目还在缓存区就隐藏正文"


def test_front_end_falls_back_when_cache_md_is_placeholder() -> None:
    """缓存区 md 是占位时，前端必须回退到 raw_text。

    这条锁住 v71ab 的第二层修复：后端补 md 只对新采集生效，
    历史条目（md 已写死占位）只能靠前端 pickBody 兜底。
    """
    js = (
        (BACKEND_DIR.parent / "frontend" / "src" / "composables" / "review" / "bodyText.js")
        .read_text(encoding="utf-8")
    )
    assert "export function pickBody" in js, "缺少正文兜底函数"
    start = js.index("export function pickBody")
    fn = js[start:]
    assert "cleanBody(d.body" in fn, "必须先清洗 body 再判有效性"
    assert "return cleanBody(d.text" in fn, "body 无效时必须回退 text"
