"""frontmatter 写-读闭环（2026-11-16 修的块标量缺陷）。

背景：`dump_frontmatter()` 把含换行的字符串写成 `key: |` 块标量，
而 `parse_frontmatter()` 原先只把这类值置成空串、后面的缩进行继续按普通行解析 →
多行 AI 摘要 / 个人手稿读回来是空字符串或字符串列表（行首是 `- ` 时）。
写进去读不出来，还会在 `fill_manuscript` 回写时把摘要抹成 `ai_summary: []`。

这里锁住三件事：
1. `|` / `>` / `|-` 三种块标量都能读回**字符串**；
2. 块里出现 `- 列表项` 或 `key: value` 形态的行，不会被误当成数组项 / 新字段；
3. dump → parse 往返后，摘要与手稿**逐字符不变**。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import vault as V  # noqa: E402


def parse(fm_text: str) -> dict:
    data, _ = V.parse_frontmatter("---\n" + fm_text + "\n---\n正文\n")
    return data


# ------------------------------------------------------------------ 块标量读取
def test_literal_block_keeps_newlines():
    data = parse("ai_summary: |\n  第一行\n  第二行")
    assert data["ai_summary"] == "第一行\n第二行"


def test_literal_block_keeps_blank_line_between_paragraphs():
    data = parse("ai_summary: |\n  第一段\n\n  第二段")
    assert data["ai_summary"] == "第一段\n\n第二段"


def test_folded_block_joins_lines_with_space():
    data = parse("note: >\n  一句话\n  接着写")
    assert data["note"] == "一句话 接着写"


def test_folded_block_blank_line_becomes_newline():
    data = parse("note: >\n  甲\n\n  乙")
    assert data["note"] == "甲\n乙"


def test_chomping_indicator_is_accepted():
    data = parse("ai_summary: |-\n  只有一行")
    assert data["ai_summary"] == "只有一行"


def test_block_keeps_relative_indentation():
    """块内的相对缩进要保留（手稿里的嵌套列表靠它）。"""
    data = parse("personal_summary: |\n  外层\n    - 内层")
    assert data["personal_summary"] == "外层\n  - 内层"


# ------------------------------------------------- 块内的"像语法"的行不能误判
def test_block_starting_with_dash_is_text_not_list():
    """这是原缺陷的核心：`- ` 开头的行曾被当成数组项。"""
    data = parse("ai_summary: |\n  - 先定义问题\n  - 再列未知")
    assert data["ai_summary"] == "- 先定义问题\n- 再列未知"
    assert not isinstance(data["ai_summary"], list)


def test_block_line_with_colon_does_not_become_new_key():
    data = parse("ai_summary: |\n  结论：模型错了\n  原因：没先写清楚")
    assert "原因" not in data, "块内的 冒号 行被误当成新字段"
    assert data["ai_summary"] == "结论：模型错了\n原因：没先写清楚"


def test_keys_after_block_still_parse():
    data = parse(
        "ai_summary: |\n  摘要第一行\n  摘要第二行\n"
        "tags:\n  - 方法论\n"
        "digested: true"
    )
    assert data["ai_summary"] == "摘要第一行\n摘要第二行"
    assert data["tags"] == ["方法论"]
    assert data["digested"] is True


def test_block_is_last_key_before_closing_fence():
    data = parse("title: 标题\npersonal_summary: |\n  末行")
    assert data["personal_summary"] == "末行"


# --------------------------------------------------------------- 普通语法未回归
def test_plain_forms_still_work():
    data = parse(
        'title: 标题\n'
        "tags:\n  - a\n  - b\n"
        "partitions: [知识管理/方法论]\n"
        "digested: false\n"
        'quoted: "带 空格 的值"'
    )
    assert data["title"] == "标题"
    assert data["tags"] == ["a", "b"]
    assert data["partitions"] == ["知识管理/方法论"]
    assert data["digested"] is False
    assert data["quoted"] == "带 空格 的值"


def test_empty_file_returns_empty_dict():
    assert V.parse_frontmatter("没有 frontmatter 的正文") == ({}, "没有 frontmatter 的正文")


# ------------------------------------------------------------------ 写-读闭环
@pytest.mark.parametrize(
    "summary",
    [
        "单行摘要",
        "两行\n摘要",
        "- 列表一\n- 列表二",
        "含 **粗体** 与 `代码` 的多行\n\n第二个自然段",
        "结论：模型错了\n原因：没先写清楚",
        "带缩进\n  - 子项",
    ],
)
def test_roundtrip_summary_is_byte_identical(summary):
    fm = {"title": "t", "ai_summary": summary, "personal_summary": "手稿" + summary}
    text = V.render_markdown(fm, "正文")
    back, body = V.parse_frontmatter(text)
    assert back["ai_summary"] == summary
    assert back["personal_summary"] == "手稿" + summary
    assert body.strip() == "正文"


def test_note_properties_survive_roundtrip(tmp_path: Path):
    fm = {
        "title": "先建模再动手",
        "type": "processed",
        "ai_summary": "第一行\n- 要点\n最后一行",
        "personal_summary": "## 我的判断\n\n- [x] 做完一项",
        "digested": True,
    }
    path = tmp_path / "n.md"
    V.write_note(path, fm, "# 正文\n")
    note = V.read_note(path)
    assert note is not None
    assert note.summary == fm["ai_summary"]
    assert note.manuscript == fm["personal_summary"]
    assert note.digested is True


def test_legacy_list_summary_is_joined_not_repr():
    """历史脏数据（块被解析成列表）不能让界面显示 "['a', 'b']"。"""
    data = {"ai_summary": ["第一行", "第二行"]}
    text = V.dump_frontmatter({"title": "t", **{}})  # 仅确保函数可用
    assert "---" in text
    # 直接构造 Note 验证属性取值
    note = V.Note(path=Path("x.md"), level="processed", frontmatter=data)
    assert note.summary == "第一行\n第二行"
    assert "[" not in note.summary
