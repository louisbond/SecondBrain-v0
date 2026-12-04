"""配置文件解析容错 + 写入校验（v70aq）。

两个真实事故：

**① 解析失败把整份配置丢掉**（`_read_toml` 里 `return {}` 之后还写着
一段降级解析 —— 那是**永远执行不到的死代码**）。
后果：用户模型路径、采集上限、阈值全部回退默认值，界面上只字不提。
2026-11-26 我自己就踩了一次：一个 section 出现两遍 `model_dir`，
`batch_limit` 一直是最初的 100，排查了半天以为是代码 bug。

**② 写配置把文件写坏却不知道**。`set_toml_value` 直接
`path.write_text(...)`，写出来不合法也照写，等下次启动才炸。
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core import config as C  # noqa: E402

#: 一个段里出现两遍 `model_dir` —— TOML 严格模式直接报
#: `Cannot overwrite a value`（这就是那个真实事故的形态）
DUP_KEY = """
[vault]
path = "D:/vault"

[collect]
batch_limit = 4
min_chars = 150

[duplicate]
vector_threshold = 0.75

[ai.embedding]
model_dir = "D:/models/a"
model_dir = "D:/models/b"
"""


@pytest.fixture(autouse=True)
def _clean() -> None:
    C.clear_config_problems()


# --------------------------------------------------------------------------
# 降级抢救
# --------------------------------------------------------------------------


def test_duplicate_key_is_really_illegal(tmp_path: Path) -> None:
    """先确认这份样例**真的**会被严格解析器拒绝，否则后面全是假绿。"""
    p = tmp_path / "c.toml"
    p.write_text(DUP_KEY, encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        tomllib.loads(p.read_text(encoding="utf-8"))


def test_salvage_keeps_good_settings(tmp_path: Path) -> None:
    """坏掉一两行不该让整份配置失效 —— 好的设置必须还在。"""
    p = tmp_path / "c.toml"
    p.write_text(DUP_KEY, encoding="utf-8")
    data = C._read_toml(p)

    assert C._get(data, "collect.batch_limit", None) == 4
    assert C._get(data, "collect.min_chars", None) == 150
    assert C._get(data, "duplicate.vector_threshold", None) == 0.75
    assert C._get(data, "vault.path", None) == "D:/vault"


def test_salvage_expands_nested_sections(tmp_path: Path) -> None:
    """`[ai.embedding]` 必须展开成嵌套 dict。

    第一版把它存成平铺键 `"ai.embedding"`，而 `_get()` 是逐层往下找的
    → `ai` 整段读不到 → 模型路径全部回退默认值（比原来的 bug 更隐蔽）。
    """
    p = tmp_path / "c.toml"
    p.write_text(DUP_KEY, encoding="utf-8")
    data = C._read_toml(p)

    assert isinstance(data.get("ai"), dict)
    assert isinstance(data["ai"].get("embedding"), dict)
    # 重复键那行被判非法、跳过 → 剩下第一行生效。
    # （v70ar 起用完整解析器：重复键是**语法错误**，不能"后者覆盖"。
    #  以前那个逐行扫描的应急版本会静默取后者，看起来很"宽容"，
    #  但真 TOML 里这就是非法输入，静默接受等于掩盖用户的笔误。）
    assert C._get(data, "ai.embedding.model_dir", None) == "D:/models/a"


def test_duplicate_key_is_reported(tmp_path: Path) -> None:
    """重复键必须被**报告**出来，不能静默取一个值了事。

    用户写了两遍多半是手滑或脚本追加写坏了 —— 告诉他在第几行，
    他才能去删。静默取后者的后果：配置永远和文件内容不一致。
    """
    p = tmp_path / "c.toml"
    p.write_text(DUP_KEY, encoding="utf-8")
    C._read_toml(p)

    probs = C.config_problems()
    assert probs, "重复键没有产生任何记录"
    inner = probs[0].get("problems") or []
    assert inner and inner[0]["line"] == 15, inner
    assert "重复" in inner[0]["message"]


def test_salvage_records_problem(tmp_path: Path) -> None:
    """问题必须被记下来 —— 只 print 到 stderr 在打包后的 exe 里没人看得见。"""
    p = tmp_path / "c.toml"
    p.write_text(DUP_KEY, encoding="utf-8")
    C._read_toml(p)

    probs = C.config_problems()
    assert len(probs) == 1
    assert "语法错误" in probs[0]["message"]
    assert str(p) == probs[0]["path"]
    # 抢救出的段要能列出来（否则用户不知道哪些还在）
    assert "collect.batch_limit" in probs[0]["salvaged_sections"]
    assert "ai.embedding.model_dir" in probs[0]["salvaged_sections"]


def test_good_file_records_nothing(tmp_path: Path) -> None:
    """正常文件不该留问题记录。"""
    p = tmp_path / "c.toml"
    p.write_text("[collect]\nbatch_limit = 7\n", encoding="utf-8")
    data = C._read_toml(p)

    assert C._get(data, "collect.batch_limit", None) == 7
    assert C.config_problems() == []


def test_missing_file_is_not_a_problem(tmp_path: Path) -> None:
    """文件不存在 ≠ 有问题（首次运行会播种模板）。"""
    assert C._read_toml(tmp_path / "nope.toml") == {}
    assert C.config_problems() == []


def test_scalar_types_are_preserved(tmp_path: Path) -> None:
    """降级解析也要把 true/false、整数、浮点、数组读成正确的类型。

    读成字符串也能跑（三个 `_as_*` 都容错），但下游一旦直接用
    `if cfg.x` 就会出错 —— 比如字符串 `"false"` 是真值。
    """
    p = tmp_path / "c.toml"
    p.write_text(
        "[t]\n"
        "flag = true\n"
        "off = false\n"
        "n = 42\n"
        "f = 0.5\n"
        "arr = [1, 2, 3]\n"
        "s = 'literal'\n",
        encoding="utf-8",
    )
    data = C._read_toml(p)
    t = data["t"]
    assert t["flag"] is True
    assert t["off"] is False
    assert t["n"] == 42
    assert t["f"] == 0.5
    assert t["arr"] == [1, 2, 3]
    assert t["s"] == "literal"


def test_bad_line_does_not_poison_whole_section(tmp_path: Path) -> None:
    """一行坏数据（比如没闭合的引号）不该带走同段其它键。"""
    p = tmp_path / "c.toml"
    p.write_text(
        "[collect]\n"
        'batch_limit = 4\n'
        'broken = "unclosed\n'
        "min_chars = 150\n",
        encoding="utf-8",
    )
    data = C._read_toml(p)
    assert C._get(data, "collect.batch_limit", None) == 4
    assert C._get(data, "collect.min_chars", None) == 150


# --------------------------------------------------------------------------
# 写入校验
# --------------------------------------------------------------------------


def test_write_refuses_illegal_content(tmp_path: Path) -> None:
    """写出来不合法就**一个字节都不动**。

    这是第二道防线：即使调用方逻辑有 bug（比如 v46 的 `startswith`
    误匹配、v70aq 的追加写），也不会留下一个坏文件等下次启动炸。
    """
    p = tmp_path / "c.toml"
    original = '[collect]\nbatch_limit = 4\n'
    p.write_text(original, encoding="utf-8")

    # 塞一行非法内容（重复键）
    ok = C._commit_toml(p, original.splitlines() + ["batch_limit = 9"])
    assert ok is False
    assert p.read_text(encoding="utf-8") == original, "文件被写坏了"


def test_write_accepts_legal_content(tmp_path: Path) -> None:
    p = tmp_path / "c.toml"
    p.write_text("[collect]\nbatch_limit = 4\n", encoding="utf-8")
    assert C._commit_toml(p, ["[collect]", "batch_limit = 9"]) is True
    assert "batch_limit = 9" in p.read_text(encoding="utf-8")


def test_set_toml_value_roundtrip(tmp_path: Path) -> None:
    """正常写入要能生效，且写完后文件仍然合法。"""
    p = tmp_path / "c.toml"
    p.write_text("[collect]\nbatch_limit = 4\nmin_chars = 150\n", encoding="utf-8")

    # 传 int（这是设置页改数字时应有的写法）
    assert C.set_toml_value(p, "collect", "batch_limit", 9) is True
    text = p.read_text(encoding="utf-8")
    assert "batch_limit = 9" in text
    # 写完后必须能被严格解析（否则就是又写坏了一个）
    parsed = tomllib.loads(text)
    # **类型必须还是 int**，不能变成 "9"
    assert parsed["collect"]["batch_limit"] == 9
    assert isinstance(parsed["collect"]["batch_limit"], int)
    # 同段只有一个 batch_limit
    assert text.count("batch_limit") == 1


def test_set_toml_value_string_stays_string(tmp_path: Path) -> None:
    """字符串仍然要加引号 —— 否则 `"4"` 会被写成裸 4，读回来变 int。"""
    p = tmp_path / "c.toml"
    p.write_text("[t]\nk = 'x'\n", encoding="utf-8")
    assert C.set_toml_value(p, "t", "k", "4") is True
    parsed = tomllib.loads(p.read_text(encoding="utf-8"))
    assert parsed["t"]["k"] == "4"
    assert isinstance(parsed["t"]["k"], str)


def test_set_toml_value_bool_stays_bool(tmp_path: Path) -> None:
    """布尔要写成 `true`/`false`，不能写成 `"true"`。

    写字符串的后果：`_as_bool` 能容错所以功能正常，但用户手工看配置时
    分不清"字符串 true"和"真 true"，而且任何 `if cfg.x:` 的裸判断都会
    把 `"false"` 当假 —— 这类 bug 只在特定路径上出现，极难查。
    """
    p = tmp_path / "c.toml"
    p.write_text("[asr]\ngpu = false\n", encoding="utf-8")
    assert C.set_toml_value(p, "asr", "gpu", True) is True
    parsed = tomllib.loads(p.read_text(encoding="utf-8"))
    assert parsed["asr"]["gpu"] is True


def test_set_toml_value_raw_still_wins(tmp_path: Path) -> None:
    """`raw=True` 是老的逃生舱，不能被新逻辑抢走。"""
    p = tmp_path / "c.toml"
    p.write_text("[t]\nk = 0\n", encoding="utf-8")
    assert C.set_toml_value(p, "t", "k", "42", raw=True) is True
    parsed = tomllib.loads(p.read_text(encoding="utf-8"))
    assert parsed["t"]["k"] == 42
    assert isinstance(parsed["t"]["k"], int)


def test_set_toml_value_escapes_backslashes(tmp_path: Path) -> None:
    """Windows 路径必须转义（v69k 的老坑，别退回去）。"""
    p = tmp_path / "c.toml"
    p.write_text("[ai.embedding]\nmodel_dir = ''\n", encoding="utf-8")
    win = r"C:\Users\me\models"

    assert C.set_toml_value(p, "ai.embedding", "model_dir", win) is True
    text = p.read_text(encoding="utf-8")
    parsed = tomllib.loads(text)
    # 解析回来必须和原字符串一模一样
    assert parsed["ai"]["embedding"]["model_dir"] == win


def test_set_toml_value_new_section_is_legal(tmp_path: Path) -> None:
    """新建 section 也要走校验（这条分支原来直接 write_text）。"""
    p = tmp_path / "c.toml"
    p.write_text("[collect]\nbatch_limit = 4\n", encoding="utf-8")
    assert C.set_toml_value(p, "brand_new", "k", "v") is True
    parsed = tomllib.loads(p.read_text(encoding="utf-8"))
    assert parsed["brand_new"]["k"] == "v"


# --------------------------------------------------------------------------
# capabilities 接口要把问题带出去
# --------------------------------------------------------------------------


def test_capabilities_surfaces_config_problem(tmp_path: Path) -> None:
    """设置页要能看见「配置有语法错误」——否则用户永远不知道自己在改什么。"""
    p = tmp_path / "c.toml"
    p.write_text(DUP_KEY, encoding="utf-8")
    C._read_toml(p)

    from app.services.capabilities import _config_block

    block = _config_block()
    assert block["ok"] is False
    assert "语法错误" in block["reason"]
    assert block["problems"]


def test_capabilities_config_ok_when_clean() -> None:
    from app.services.capabilities import _config_block

    C.clear_config_problems()
    block = _config_block()
    assert block["ok"] is True
    assert block["reason"] == ""
