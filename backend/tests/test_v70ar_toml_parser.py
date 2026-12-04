"""TOML 解析器（`app/core/toml_parser.py`）的正确性验证（v70ar）。

## 为什么需要这一份

`toml_parser.py` 现在是**主解析路径**（`auto` 模式下每次加载都跑），
不再是"文件坏了才用的应急补丁"。所以它错了就是所有配置都读错，
必须用 `tomllib`（CPython 的参照实现）逐条对比。

三层验证：

1. **固定用例**：TOML 1.0 规范的各类构造，两边必须完全一致；
2. **错误检测**：非法输入两边都该拒绝（不能把错的说成对的）；
3. **差分模糊测试**：程序化生成大量随机文档，两边结果必须一致。
   这一层最容易发现"我以为对、其实漏了"的边界。
"""

from __future__ import annotations

import datetime as dt
import math
import random
import string
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core import toml_parser as tp  # noqa: E402

# --------------------------------------------------------------------------
# 固定用例
# --------------------------------------------------------------------------

VALID: dict[str, str] = {
    "空文件": "",
    "只有注释": "# a\n# b\n",
    "只有空白": "\n\n  \t\n",
    "整数": "a = 0\nb = -17\nc = +99\nd = 1_000_000",
    "进制": "a = 0xFF\nb = 0o755\nc = 0b1101\nd = 0xdead_beef",
    "浮点": "a = 3.14\nb = -0.01\nc = 5e+22\nd = 1e6\ne = -2E-2\nf = 6.626e-34",
    "特殊浮点": "a = inf\nb = -inf\nc = nan\nd = +inf",
    "布尔": "a = true\nb = false",
    # 注意：这些用例必须用 """..."""（保留真实换行与反斜杠），
    # 不能用 r'...\n...' —— r 前缀下 `\n` 是两个字符而不是换行，
    # `tomllib` 会报 "Expected newline"，我第一版就是这么写错的。
    "基本字符串": """a = "hello"
b = "tab\\there"
c = "quote\\"inside"
d = "back\\\\slash\"""",
    "unicode 转义": """a = "\\u00e9"
b = "\\U0001F600\"""",
    "字面量字符串": """a = 'C:\\Users\\me\\docs'
b = '\\d not escape'""",
    "多行基本": 'a = """\nline1\nline2\n"""',
    "多行续行": 'a = """\\\n    joined\\\n    text"""',
    "多行内的引号": 'a = """he said "hi" ok"""\nb = """two "" quotes"""',
    "多行字面量": "a = '''\nraw \\n stays\n'''",
    "数组单行": "a = [1, 2, 3]\nb = []\nc = [[1, 2], [3, 4]]",
    "数组多行": "a = [\n  1,\n  2,\n  3,\n]",
    "数组带注释": "a = [\n  1,  # one\n  2,  # two\n]",
    "混合数组": 'a = [1, "two", true]',
    "内联表": 'a = {x = 1, y = "s"}',
    "内联表点号键": "a = {p.q = 2, p.r = 3}",
    "嵌套内联表": "a = {x = {y = 1}}",
    "空内联表": "a = {}",
    "表": "[t]\nx = 1",
    "嵌套表": "[a]\nx = 1\n[a.b]\ny = 2\n[a.b.c]\nz = 3",
    "点号表头": "[a.b.c]\nx = 1",
    "数组表": "[[item]]\nn = 1\n[[item]]\nn = 2",
    "数组表嵌套": "[[fruit]]\nname = 'apple'\n[[fruit.variety]]\nname = 'red'",
    "点号键": "a.b.c = 1\nd.e = 2",
    "带引号的键": '"key with space" = 1\n\'literal key\' = 2',
    "引号键里的点": '"a.b" = 1',
    "日期时间": "a = 1979-05-27T07:32:00Z",
    "日期时间偏移": "a = 1979-05-27T00:32:00-07:00",
    "本地日期时间": "a = 1979-05-27T07:32:00",
    "空格分隔日期时间": "a = 1979-05-27 07:32:00",
    "本地日期": "a = 1979-05-27",
    "本地时间": "a = 07:32:00",
    "带小数秒": "a = 07:32:00.999999",
    "CRLF": "a = 1\r\nb = 2\r\n",
    "值后注释": "a = 1 # tail",
    "段后注释": "[t] # c\nx = 1",
    "空表": "[t]",
    "表里再开子表": "[a]\n[a.b]\n[a.b.c]",
}

INVALID: dict[str, str] = {
    "整数前导零": "a = 007",
    "重复键": "a = 1\na = 2",
    "重复表头": "[a]\nx = 1\n[a]\ny = 2",
    "未闭合字符串": 'a = "abc',
    "未闭合数组": "a = [1, 2",
    "未闭合内联表": "a = {x = 1",
    "无引号字符串": "a = hello",
    "裸键带空格": "a b = 1",
    "内联表跨行": "a = {x = 1,\ny = 2}",
    "空键": "= 1",
    "缺等号": "a 1",
    "值缺失": "a =",
    "表头未闭合": "[a\nx = 1",
    "数组表未闭合": "[[a]\nx = 1",
    "无效转义": r'a = "\q"',
    "短 unicode": r'a = "\u12"',
    "点号键结尾": "a. = 1",
    "内联表后扩展": "a = {x = 1}\n[a]\ny = 2",
    "点号键后开表头": "a.b = 1\n[a]\nc = 2",
    "只有等号": "=",
    "字符串里裸换行": 'a = "x\ny"',
}


@pytest.mark.parametrize("name", sorted(VALID))
def test_valid_matches_tomllib(name: str) -> None:
    src = VALID[name]
    expected = tomllib.loads(src)
    got = tp.parse(src)
    assert _same(got, expected), f"{name}\n ref={expected!r}\n got={got!r}"


def _same(a: Any, b: Any) -> bool:
    """递归比较，且把 `nan` 当作相等。

    `nan != nan` 是浮点语义，直接 `==` 会让含 `nan` 的用例永远失败 ——
    这不是解析错误。diff 测试必须用这个，不能用裸 `==`。
    """
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return True
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    # bool 与 int 在 Python 里 == 成立，但 TOML 里是不同类型
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


@pytest.mark.parametrize("name", sorted(INVALID))
def test_invalid_rejected_like_tomllib(name: str) -> None:
    """非法输入必须**两边都拒绝**。

    只测"我们拒绝"不够 —— 要确认 tomllib 也拒绝，否则可能是
    我们错杀了合法写法（那会让用户的正确配置读不出来）。
    """
    src = INVALID[name]
    with pytest.raises(tomllib.TOMLDecodeError):
        tomllib.loads(src)
    with pytest.raises(tp.TomlError):
        tp.parse(src)


# --------------------------------------------------------------------------
# 错误信息
# --------------------------------------------------------------------------


def test_error_has_line_and_col() -> None:
    src = "[a]\nx = 1\ny = bad\n"
    with pytest.raises(tp.TomlError) as ei:
        tp.parse(src)
    err = ei.value
    assert err.line == 3, f"行号错了：{err.line}"
    assert err.col >= 1
    assert "bad" in err.msg
    # 错误消息要能直接给人看
    assert "第 3 行" in str(err)


def test_error_dict_shape() -> None:
    """`as_dict()` 给界面用，键名要稳定。"""
    with pytest.raises(tp.TomlError) as ei:
        tp.parse("a = 007")
    d = ei.value.as_dict()
    assert set(d) == {"line", "col", "message"}
    assert isinstance(d["line"], int)


# --------------------------------------------------------------------------
# 恢复模式（配置文件坏了时的救命路径）
# --------------------------------------------------------------------------


def test_recovery_keeps_good_lines() -> None:
    """坏一行，其它行必须保住 —— 这是本次改造的核心目的。"""
    src = (
        "[vault]\n"
        'path = "D:/v"\n'
        "\n"
        "[collect]\n"
        "batch_limit = 4\n"
        "oops = 007\n"          # ← 前导零，非法
        "min_chars = 150\n"
    )
    data, problems = tp.parse_with_recovery(src)

    assert data["vault"]["path"] == "D:/v"
    assert data["collect"]["batch_limit"] == 4
    assert data["collect"]["min_chars"] == 150
    assert len(problems) == 1
    assert problems[0]["line"] == 6


def test_recovery_reports_multiple_problems() -> None:
    src = "a = 007\nb = 008\nc = 1\n"
    data, problems = tp.parse_with_recovery(src)
    assert data == {"c": 1}
    assert len(problems) == 2
    assert [p["line"] for p in problems] == [1, 2]


def test_recovery_does_not_loop_on_multiline_garbage() -> None:
    """坏掉的多行结构不能让解析器打转（历史上会 100% CPU）。"""
    src = "a = [1,\n2,\n3,\nb = 1\n"
    data, problems = tp.parse_with_recovery(src)
    # 至少要终止，且能读到后面的 b
    assert "b" in data
    assert problems


def test_recovery_leaves_no_leftover_brackets() -> None:
    """恢复后残留的 `]` / `}` 不该再刷出第二条一样的错。"""
    src = "a = [1, bad]\n]\n}\nb = 2\n"
    data, problems = tp.parse_with_recovery(src)
    assert data.get("b") == 2
    # 只应有 1 条（就是 a 那行），残留括号被一起吃掉
    assert len(problems) == 1, problems


def test_recovery_on_clean_file_has_no_problems() -> None:
    data, problems = tp.parse_with_recovery("[a]\nx = 1\n")
    assert data == {"a": {"x": 1}}
    assert problems == []


def test_recovery_nested_sections() -> None:
    """恢复模式下 `[ai.embedding]` 也要正确展开成嵌套 dict。"""
    src = "[ai.embedding]\nmodel_dir = 'D:/m'\nbad = 007\n"
    data, problems = tp.parse_with_recovery(src)
    assert data["ai"]["embedding"]["model_dir"] == "D:/m"
    assert len(problems) == 1


# --------------------------------------------------------------------------
# 差分模糊测试
# --------------------------------------------------------------------------

_KEY_NAMES = ["a", "b", "x", "y", "collect", "ai", "embedding", "dup", "k1", "k_2"]
_SCALARS = [
    "1", "-2", "0", "3.14", "-0.5", "1e3", "true", "false",
    '"s"', "'lit'", '""', "1979-05-27", "07:32:00",
    "1979-05-27T07:32:00Z", "[1, 2]", "[]", '["a", "b"]',
    "{p = 1}", "{}", "0xFF", "1_000",
]


def _gen_doc(rng: random.Random) -> str:
    """生成一份随机但**合法**的 TOML 文档。

    有意覆盖：顶层键值、嵌套表头、数组表、点号键、多行数组、注释。
    不生成多行字符串（拼起来容易自己写错，固定用例里已覆盖）。
    """
    lines: list[str] = []
    used_tables: set[str] = set()
    used_keys: dict[str, set[str]] = {"": set()}

    def add_scalar(prefix: str) -> None:
        k = rng.choice(_KEY_NAMES)
        used = used_keys.setdefault(prefix, set())
        if k in used:
            return
        used.add(k)
        lines.append(f"{k} = {rng.choice(_SCALARS)}")

    for _ in range(rng.randint(1, 6)):
        add_scalar("")

    for _ in range(rng.randint(0, 4)):
        t = rng.choice(_KEY_NAMES)
        dotted = rng.random() < 0.3
        header = f"[{t}.{rng.choice(_KEY_NAMES)}]" if dotted else f"[{t}]"
        if header in used_tables:
            continue
        used_tables.add(header)
        lines.append(header)
        body_prefix = header.strip("[]")
        for _ in range(rng.randint(0, 3)):
            k = rng.choice(_KEY_NAMES)
            used = used_keys.setdefault(body_prefix, set())
            if k in used:
                continue
            used.add(k)
            if rng.random() < 0.15:
                # 多行数组
                lines.append(f"{k} = [")
                for _ in range(rng.randint(1, 3)):
                    lines.append(f"  {rng.choice(_SCALARS)},")
                lines.append("]")
            else:
                lines.append(f"{k} = {rng.choice(_SCALARS)}")

    for _ in range(rng.randint(0, 2)):
        t = rng.choice(["items", "arr", "fruit"])
        lines.append(f"[[{t}]]")
        for _ in range(rng.randint(1, 2)):
            k = rng.choice(_KEY_NAMES)
            lines.append(f"{k} = {rng.choice(_SCALARS)}")

    if rng.random() < 0.3:
        lines.insert(rng.randint(0, len(lines)), "# a comment")
    return "\n".join(lines) + "\n"


def test_fuzz_diff_against_tomllib() -> None:
    """200 份随机文档，两边必须逐条一致。

    这是最有价值的一层：固定用例只能覆盖"我想到的情况"，
    随机组合能撞出我没意识到的交互（表 + 点号键 + 数组表混排）。
    """
    rng = random.Random(20261126)
    mismatches: list[str] = []
    for i in range(200):
        src = _gen_doc(rng)
        try:
            ref = tomllib.loads(src)
        except Exception:
            # 生成器可能产出 tomllib 也嫌的（比如表头冲突），跳过
            continue
        try:
            got = tp.parse(src)
        except tp.TomlError as exc:
            mismatches.append(f"#{i} 我们拒绝了合法文档：{exc}\n{src}")
            continue
        if not _same(got, ref):
            mismatches.append(f"#{i} 结果不一致\nref={ref!r}\ngot={got!r}\n{src}")
    assert not mismatches, "\n\n".join(mismatches[:3])


def test_fuzz_recovery_never_crashes() -> None:
    """随机**破坏**合法文档，恢复模式必须总能返回（不抛、不死循环）。"""
    rng = random.Random(77)
    junk = string.printable
    for i in range(120):
        src = _gen_doc(rng)
        if not src:
            continue
        # 随机插/删/换几个字符
        chars = list(src)
        for _ in range(rng.randint(1, 5)):
            op = rng.choice(("insert", "delete", "replace"))
            if not chars:
                break
            idx = rng.randrange(len(chars))
            if op == "insert":
                chars.insert(idx, rng.choice(junk))
            elif op == "delete":
                chars.pop(idx)
            else:
                chars[idx] = rng.choice(junk)
        broken = "".join(chars)
        try:
            data, problems = tp.parse_with_recovery(broken)
        except Exception as exc:  # noqa: BLE001
            pytest.fail(f"#{i} 恢复模式抛异常：{exc}\n{broken!r}")
        assert isinstance(data, dict)
        assert isinstance(problems, list)


# --------------------------------------------------------------------------
# 类型保真（配置读出来的值要能直接用）
# --------------------------------------------------------------------------


def test_value_types_are_python_native() -> None:
    """读出来的必须是原生类型 —— 下游 `if cfg.x:` 依赖这个。

    字符串 `"false"` 是真值，这个坑在 v70aq 已经踩过一次。
    """
    data = tp.parse(
        "i = 1\nf = 2.5\nb = true\ns = \"x\"\n"
        "arr = [1, 2]\nd = 1979-05-27\nt = 07:32:00\n"
        "dtm = 1979-05-27T07:32:00Z\nit = {k = 1}\n"
    )
    assert isinstance(data["i"], int) and not isinstance(data["i"], bool)
    assert isinstance(data["f"], float)
    assert isinstance(data["b"], bool)
    assert isinstance(data["s"], str)
    assert isinstance(data["arr"], list)
    assert isinstance(data["d"], dt.date) and not isinstance(data["d"], dt.datetime)
    assert isinstance(data["t"], dt.time)
    assert isinstance(data["dtm"], dt.datetime)
    assert data["dtm"].tzinfo is not None
    assert isinstance(data["it"], dict)


def test_float_special_values() -> None:
    data = tp.parse("a = inf\nb = -inf\nc = nan")
    assert data["a"] == math.inf
    assert data["b"] == -math.inf
    assert math.isnan(data["c"])


def test_big_integers() -> None:
    """Python 的 int 是任意精度，tomllib 也照收 —— 我们对齐，不自己加限制。

    这条原本写成"超出 64 位要拒绝"，实测 tomllib 接受
    `9223372036854775808`。**不要凭空给解析器加规范里没有的限制**：
    多限制一条就多一种"用户写的合法配置读不出来"。
    """
    for src in ("a = 9223372036854775807", "a = 9223372036854775808"):
        assert tp.parse(src) == tomllib.loads(src)
    assert tp.parse("a = 9223372036854775808")["a"] == 2**63


# --------------------------------------------------------------------------
# 真实配置文件回归
# --------------------------------------------------------------------------


def test_parses_real_config_template() -> None:
    """仓库里的配置模板必须能解析，且和 tomllib 一致。

    这条最容易发现"我实现漏了模板里用到的某个语法"。
    """
    candidates = [
        BACKEND_DIR / "config" / "config.example.toml",
        BACKEND_DIR.parent / "config" / "config.toml",
    ]
    checked = 0
    for path in candidates:
        if not path.is_file():
            continue
        src = path.read_text(encoding="utf-8")
        ref = tomllib.loads(src)
        got = tp.parse(src)
        assert _same(got, ref), f"{path} 解析结果不一致"
        checked += 1
    if not checked:
        pytest.skip("没有可用的配置模板")
