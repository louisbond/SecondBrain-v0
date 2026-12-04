"""A 层已有的不重复采集 + 内容不完整要有记号（v71e，用户 2026-11-28）。

## 用户的两条要求

1. 「A 层已有的不采集」
2. 「内容提取不完整的要有记号作为提示」

## 为什么这两条是一起的

第 2 条恰恰是因为第 1 条没做好才暴露出来：同一条链接被重新采集，
新抓的字幕比旧的短（B 站字幕接口对同一视频返回 0/377/2592 字），
直接把更完整的正文覆盖掉。用户看到"内容突然变短了"，却没有任何提示。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


# ---------------------------------------------------------------- 判定：不完整

def test_complete_content_not_flagged() -> None:
    """13.6 分钟 / 3795 字（279 字/分钟）→ 正常。"""
    from app.services.ingest.inbox_doc import incomplete_reason

    assert incomplete_reason("正文" * 1897, 817_000) == ""


def test_short_content_flagged() -> None:
    """13.6 分钟只有 378 字（28 字/分钟）→ 必须标出来。

    这是真实数据：B 站同一视频字幕接口这次只返回 377 字，
    相对 13 分 37 秒的视频漏了约 85% 内容，而 `is_placeholder_text`
    判不出来（它不是空，也不是占位文案）。
    """
    from app.services.ingest.inbox_doc import incomplete_reason

    r = incomplete_reason("正文" * 189, 817_000)
    assert r, "28 字/分钟的内容没被标记 —— 用户拿到残缺笔记没有任何提示"
    assert "不完整" in r
    assert "378" in r, f"提示里要写清实际字数，实际：{r}"


def test_short_video_not_flagged() -> None:
    """30 秒的短片不判 —— 它本来就没几个字。"""
    from app.services.ingest.inbox_doc import incomplete_reason

    assert incomplete_reason("正文" * 1897, 30_000) == ""


def test_no_duration_not_flagged() -> None:
    """拿不到时长就不判 —— 编一个结论比不给结论更糟。"""
    from app.services.ingest.inbox_doc import incomplete_reason

    assert incomplete_reason("很短的正文", 0) == ""
    assert incomplete_reason("很短的正文", None) == ""


def test_empty_body_returns_empty() -> None:
    """空正文不归这个判据管（那是 `is_placeholder_text` 的事）。"""
    from app.services.ingest.inbox_doc import incomplete_reason

    assert incomplete_reason("", 817_000) == ""


# ---------------------------------------------------------------- 去重：扫 md 库

def test_vault_hit_finds_note_in_staging() -> None:
    """**采集暂存区**里的 md 也算"已有"（用隔离环境造数据，不依赖真库）。

    暂存区是「已采但还没审阅通过」的素材 —— 正文抓好了、用户可能已经
    补过手稿。再次采集同一条链接会重新抓取并覆盖它（2026-11-28 三条素材
    被短字幕覆盖就是这么来的）。判重不该分"在库外还是库内"。
    """
    import importlib
    import os
    import tempfile

    saved = {k: os.environ.get(k) for k in ("SECOND_BRAIN_HOME", "SECOND_BRAIN_CONFIG")}
    home = Path(tempfile.mkdtemp(prefix="sb-v71e-"))
    review = home / "data" / "cache" / "review"
    review.mkdir(parents=True, exist_ok=True)
    (home / "vault").mkdir(parents=True, exist_ok=True)
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ.pop("SECOND_BRAIN_CONFIG", None)
    try:
        from app.core import config as config_mod

        config_mod.store.reload()
        for mod_name, attr in (("app.core.config", "_config"),):
            try:
                mod = importlib.import_module(mod_name)
                if hasattr(mod, attr):
                    setattr(mod, attr, None)
            except Exception:  # noqa: BLE001
                pass
        config_mod.store.reload()

        url = "https://www.bilibili.com/video/BVTestV71E01"
        (review / "2026-11-28-测试素材.md").write_text(
            "---\ntype: inbox\n"
            'source_url: "' + url + '"\n'
            "title: 测试素材\nstatus: extracted\n---\n"
            "# 原始内容：测试素材\n\n## 字幕/正文全文\n正文内容\n",
            encoding="utf-8",
        )

        from app.services.ingest.dedupe import vault_hit

        hit = vault_hit(url)
        assert hit is not None, "暂存区里明明有这条 md，却判成没有 —— 会重复采集并覆盖它"
        assert hit["layer"] == "采集暂存区"
        assert "测试素材" in hit["title"]
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_vault_hit_misses_unknown_url() -> None:
    """不存在的链接必须未命中 —— 否则所有新素材都采不进来。"""
    from app.services.ingest.dedupe import vault_hit

    assert vault_hit("https://www.bilibili.com/video/BVnotexist0000") is None


def test_evaluate_blocks_when_vault_has_it() -> None:
    """`evaluate()` 在 items 表没有、但 md 库里有时，也要判重复。"""
    import inspect

    from app.services.ingest import dedupe

    src = inspect.getsource(dedupe.evaluate)
    assert "vault_hit" in src, (
        "evaluate 没有查 md 库 —— items 记录被删掉后，同一条素材会"
        "被重新采集并覆盖掉已有的 md（v71e）"
    )
