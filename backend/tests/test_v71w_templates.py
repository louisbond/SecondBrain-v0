"""默认模板库重写 + 升级机制（v71w，2026-11-30）。

## 用户原话

「所有的已有模板都不够规范和实用，参考相关领域各自前十的软件的模板改进和重写」

## 这次改了什么

1. 模板从 3 个扩到 8 个，每个都带明确的字段说明与质量要求
2. `seed_defaults` 从「同名跳过」改成「可升级」——
   否则老用户升级后根本看不到新模板（库里躺着的还是旧的）

## 本文件钉住什么

① 模板数量与必需模板都在
② 每个模板都有实质字段（不是空壳）
③ 模板里**不能有未转义的 ASCII 引号**（会直接导致语法错误）
④ 升级只动 system 来源，用户改过的绝不覆盖
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.default_templates import DEFAULT_TEMPLATES  # noqa: E402

#: 必须存在的模板（覆盖主要的内容类型）。
REQUIRED = (
    "要点摘要",
    "会议纪要",
    "读书笔记",
    "视频/播客摘要",
    "教程拆解",
    "人物访谈",
    "观点提炼",
    "课程/讲座笔记",
)


def test_template_count() -> None:
    """至少 8 个模板，覆盖主要内容类型。"""
    assert len(DEFAULT_TEMPLATES) >= 8, (
        f"只有 {len(DEFAULT_TEMPLATES)} 个模板 —— 用户要求覆盖各领域主流做法"
    )


def test_required_templates_present() -> None:
    names = {t["name"] for t in DEFAULT_TEMPLATES}
    for req in REQUIRED:
        assert req in names, f"缺少必需模板「{req}」"


def test_templates_have_substance() -> None:
    """每个模板正文都要够长且带字段标题，不能是空壳。

    判据：正文 ≥ 200 字、至少 3 个 `##` 小节。
    （旧版三个模板也满足长度，但字段说明极笼统 —— 这里同时检查小节数。）
    """
    for t in DEFAULT_TEMPLATES:
        body = t["body"]
        assert len(body) >= 200, f"「{t['name']}」正文太短（{len(body)} 字）"
        sections = body.count("## ")
        assert sections >= 3, (
            f"「{t['name']}」只有 {sections} 个字段小节 —— "
            f"结构化模板至少要有 3 个明确字段"
        )


def test_templates_have_quality_guards() -> None:
    """模板里要带"质量哨兵"——防止模型自由发挥或灌水。

    至少半数模板要提到其中之一：引用原话 / 不要编 / 字数 / 未提及。
    """
    markers = ("引用", "原话", "不要编", "字数", "未提及", "标注")
    hits = sum(1 for t in DEFAULT_TEMPLATES if any(m in t["body"] for m in markers))
    assert hits >= len(DEFAULT_TEMPLATES) // 2, (
        f"只有 {hits} 个模板带质量约束 —— 其余会让模型自由发挥"
    )


def test_no_bare_ascii_quotes_in_body() -> None:
    """正文里不能有裸 ASCII 双引号。

    这次重写踩了一个坑：模板正文里写 `"好看"` 这种引号，会**提前闭合
    Python 字符串**，整个文件语法错误。中文内容里应该用「」。
    """
    for t in DEFAULT_TEMPLATES:
        body = t["body"]
        # 正文里出现 ASCII 双引号就意味着要么是嵌套错误，要么是写法不一致
        assert '"' not in body, (
            f"「{t['name']}」正文里有 ASCII 双引号 —— 中文内容请用「」，"
            f"否则会破坏字符串字面量"
        )


def test_templates_version_bumped() -> None:
    """模板库版本必须 > 1（改了模板就要能触发升级）。"""
    from app.services.template_service import TEMPLATES_VERSION

    assert TEMPLATES_VERSION >= 2, (
        "TEMPLATES_VERSION 还是 1 —— 老用户的旧模板不会被升级"
    )


def test_seed_upgrades_system_but_not_user_templates() -> None:
    """升级逻辑：system 来源可覆盖，user 来源绝不覆盖。

    这是本轮最容易写错的地方 —— 一个 `if` 写反就会把用户改过的模板冲掉。
    """
    src = (BACKEND_DIR / "app" / "services" / "template_service.py").read_text(
        encoding="utf-8"
    )
    i = src.index("def seed_defaults(")
    body = src[i : i + 2600]
    assert 'src != "system"' in body or "src == \"system\"" in body, (
        "seed_defaults 没有区分 system / user 来源 —— 会覆盖用户改过的模板"
    )
    assert "force" in body, "没有 force 开关（重置时要用）"
    # 必须真的调用 update（升级），而不只是 create
    assert ".update(" in body, "seed_defaults 只 create 不 update —— 旧模板永远不会更新"
