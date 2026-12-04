"""解析器接入的三条路径（v70ar）。

`app/core/toml_parser.py` 现在是**主路径**，不再是"文件坏了才跑"的补丁。
这一份测的是**接线**：

| 模式 | 期望 |
|---|---|
| `auto`（默认） | 自带解析器出结果，`tomllib` 同时比对；正常文件不留问题记录 |
| `builtin` | 只用自带解析器 |
| `tomllib` | 只用标准库；它拒绝时**退回自带解析器抢救** |

为什么必须测接线：`toml_parser` 自己的 77 项测试全绿，但如果
`_read_toml` 没调用它，功能等于没做。这类"模块很好但没接上"
的错误只能从入口测出来。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core import config as C  # noqa: E402


@pytest.fixture(autouse=True)
def _clean() -> None:
    C.clear_config_problems()


@pytest.fixture
def mode(monkeypatch: pytest.MonkeyPatch):
    """切换解析器模式。"""

    def _set(value: str) -> None:
        monkeypatch.setattr(C, "_TOML_PARSER_MODE", value)

    return _set


GOOD = """
[vault]
path = "D:/v"

[collect]
batch_limit = 4
enabled = true
ratio = 0.75

[ai.embedding]
model_dir = "D:/m"
"""

#: 一个 segment 里两遍 model_dir
BAD = """
[vault]
path = "D:/v"

[collect]
batch_limit = 4

[ai.embedding]
model_dir = "D:/a"
model_dir = "D:/b"
"""


# --------------------------------------------------------------------------
# auto（默认）
# --------------------------------------------------------------------------


def test_auto_is_the_default() -> None:
    """默认必须是 `auto` —— 否则自带解析器又变成"平时不跑"。"""
    assert C._TOML_PARSER_MODE in ("auto", "")


def test_auto_parses_good_file_without_problems(tmp_path: Path) -> None:
    p = tmp_path / "c.toml"
    p.write_text(GOOD, encoding="utf-8")
    data = C._read_toml(p)

    assert C._get(data, "collect.batch_limit", None) == 4
    assert C._get(data, "ai.embedding.model_dir", None) == "D:/m"
    assert C.config_problems() == []


def test_auto_reports_error_with_line_and_col(tmp_path: Path) -> None:
    p = tmp_path / "c.toml"
    p.write_text(BAD, encoding="utf-8")
    data = C._read_toml(p)

    # 用户设置保住
    assert C._get(data, "collect.batch_limit", None) == 4
    probs = C.config_problems()
    assert len(probs) == 1
    first = probs[0]
    # 行列号要能直接指给用户（BAD 以换行开头，故重复键在第 11 行）
    assert first["line"] == 11, first.get("line")
    assert first["col"] >= 1
    assert first["parser"].startswith("builtin")
    assert "第 11 行" in first["message"]


def test_auto_mode_reports_which_parser_ran(tmp_path: Path) -> None:
    """成功解析时也要能看出是谁解析的（排查用）。"""
    p = tmp_path / "c.toml"
    p.write_text(GOOD, encoding="utf-8")
    C._read_toml(p)
    # 正常文件不该有问题记录，但模式可以单独查
    assert C._parse_toml_text(GOOD)[2] in ("builtin+tomllib", "builtin")


# --------------------------------------------------------------------------
# builtin / tomllib
# --------------------------------------------------------------------------


def test_builtin_mode(tmp_path: Path, mode) -> None:
    mode("builtin")
    p = tmp_path / "c.toml"
    p.write_text(GOOD, encoding="utf-8")
    data = C._read_toml(p)
    assert C._get(data, "collect.batch_limit", None) == 4
    assert C.config_problems() == []


def test_tomllib_mode_still_salvages(tmp_path: Path, mode) -> None:
    """`tomllib` 模式也不能"坏了就整份丢掉" —— 那正是本次要修的 bug。

    标准库拒绝时仍要退回自带解析器抢救，否则改成这个模式等于回退到
    修复前的行为（用户所有设置静默失效）。
    """
    mode("tomllib")
    p = tmp_path / "c.toml"
    p.write_text(BAD, encoding="utf-8")
    data = C._read_toml(p)

    assert C._get(data, "collect.batch_limit", None) == 4
    probs = C.config_problems()
    assert probs, "没记录问题"
    assert "recovery" in probs[0]["parser"]


def test_tomllib_mode_on_good_file(tmp_path: Path, mode) -> None:
    mode("tomllib")
    p = tmp_path / "c.toml"
    p.write_text(GOOD, encoding="utf-8")
    data = C._read_toml(p)
    assert C._get(data, "collect.batch_limit", None) == 4
    assert C.config_problems() == []


# --------------------------------------------------------------------------
# 差分裁判：我们和 tomllib 不一致时必须以 tomllib 为准
# --------------------------------------------------------------------------


def test_mismatch_falls_back_to_tomllib(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自带解析器给出**不同**结果时，必须用标准库的并报警。

    这是 `auto` 模式的核心保险：自带解析器有 bug 时不能让用户读到
    错误的值，而且要留下痕迹（否则 bug 永远发现不了）。

    做法：把内置解析器的 `parse_with_recovery` 换成故意返回错误结果的
    假实现，然后验证 `_parse_toml_text` 采用了标准库的结果。
    """
    from app.core import toml_parser as builtin

    def _wrong(text: str) -> tuple[dict, list[dict]]:
        return {"collect": {"batch_limit": 999}}, []

    monkeypatch.setattr(builtin, "parse_with_recovery", _wrong)
    monkeypatch.setattr(C, "_TOML_PARSER_MODE", "auto")

    data, problems, used = C._parse_toml_text("[collect]\nbatch_limit = 4\n")

    # 结果以 tomllib 为准，不是我们那个错的 999
    assert data["collect"]["batch_limit"] == 4
    assert used == "tomllib(override)"
    # 必须留下问题记录
    assert problems and "不一致" in problems[0]["message"]


def test_builtin_rejects_what_tomllib_accepts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """反向：我们拒绝、标准库接受 → 以标准库为准（不能错杀合法配置）。"""
    from app.core import toml_parser as builtin

    def _too_strict(text: str) -> tuple[dict, list[dict]]:
        return {}, [{"line": 1, "col": 1, "message": "我太严格了"}]

    monkeypatch.setattr(builtin, "parse_with_recovery", _too_strict)
    monkeypatch.setattr(C, "_TOML_PARSER_MODE", "auto")

    data, problems, used = C._parse_toml_text("[collect]\nbatch_limit = 4\n")

    assert data["collect"]["batch_limit"] == 4
    assert used == "tomllib(override)"
    assert problems


def test_toml_equal_handles_nan_and_bool() -> None:
    """裁判的相等判断要正确处理 `nan` 与 `bool/int` 的区别。

    直接用 `==` 会：把 nan 判成不等（假报警）、把 True 判成等于 1（漏报）。
    """
    import math

    assert C._toml_equal(math.nan, math.nan)
    assert not C._toml_equal(True, 1)
    assert not C._toml_equal(1, True)
    assert C._toml_equal({"a": 1}, {"a": 1})
    assert not C._toml_equal({"a": 1}, {"a": 2})
    assert not C._toml_equal({"a": 1}, {"b": 1})
    assert C._toml_equal([1, math.nan], [1, math.nan])


# --------------------------------------------------------------------------
# BOM / 编码
# --------------------------------------------------------------------------


def test_bom_is_stripped(tmp_path: Path) -> None:
    """Windows 记事本另存会加 BOM，tomllib 不认（会报错）。

    配置文件被记事本编辑过是极常见的事，必须容忍。
    """
    p = tmp_path / "c.toml"
    p.write_bytes(b"\xef\xbb\xbf" + GOOD.encode("utf-8"))
    data = C._read_toml(p)
    assert C._get(data, "collect.batch_limit", None) == 4
    assert C.config_problems() == []


def test_non_utf8_is_reported(tmp_path: Path) -> None:
    """非 UTF-8（比如 GBK 保存的中文注释）要说清楚，不能静默空配置。"""
    p = tmp_path / "c.toml"
    p.write_bytes("[collect]\n# 中文注释\nbatch_limit = 4\n".encode("gbk"))
    data = C._read_toml(p)
    assert data == {}
    probs = C.config_problems()
    assert probs and "UTF-8" in probs[0]["message"]


# --------------------------------------------------------------------------
# 真实配置
# --------------------------------------------------------------------------


def test_reads_real_config_if_present() -> None:
    """真实 config.toml（如果这台机器上有）必须能正常读。

    这条能抓到"解析器在真实文件上就挂了"这种最糟的情况。
    """
    path = C.active_config_path()
    if not path.is_file():
        pytest.skip("没有真实 config.toml")
    data = C._read_toml(path)
    assert data, "真实配置读成了空 dict"
    assert C.config_problems() == [], f"真实配置有问题：{C.config_problems()}"
