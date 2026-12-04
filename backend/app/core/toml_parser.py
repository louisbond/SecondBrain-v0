"""完整 TOML 1.0 解析器 —— 配置文件的**正式**读取路径（v70ar）。

## 为什么自己写一个

Python 3.11+ 有 `tomllib`，为什么还要自己实现？

**因为 `tomllib` 只会说"这个文件坏了"，然后什么都不给你。**
配置文件错一个字节（Windows 路径里的反斜杠转义、同一段写了两遍
`model_dir`），`tomllib` 抛一个异常，程序就只能整份回退默认值 ——
用户所有设置静默失效（2026-11-26 的真实事故）。

自己实现的真正收益不是"更正确"（`tomllib` 是参照实现），而是
**能在语法错误处继续往下读**：一份 200 行的配置错了 1 行，
剩下 199 行照样生效。

## 它不再只是"文件坏了时的兜底"

上一版是个一百行的逐行扫字符串的应急补丁，只在 `except` 分支里跑 ——
也就是说，**写错了永远没人发现**。现在它是主路径：

| 模式 | 行为 |
|---|---|
| `auto`（默认） | 用本模块解析；若 `tomllib` 可用则**同时**解析并比对，差异记一笔问题，结果以 `tomllib` 为准 |
| `builtin` | 只用本模块（差分测试 / 排查用） |
| `tomllib` | 只用标准库（老行为） |

由环境变量 `SECOND_BRAIN_TOML_PARSER` 选择。

`auto` 让本模块**每次加载都真的在跑**，而不是躺在 `except` 里等人踩雷；
同时用 `tomllib` 当裁判 —— 任何解析差异都会变成一条可见的记录，
而不是静默的错误结果。

## 支持范围（TOML 1.0 全集）

- 键：bare / 基本字符串 / 字面量字符串 / 点号分隔
- 表：`[table]`、`[[array of tables]]`、隐式与显式定义、重复定义检测
- 字符串：四种（基本、多行基本、字面量、多行字面量），含全部转义与
  多行行尾续行
- 数字：十进制 / `0x` / `0o` / `0b`（含下划线分隔）、浮点（小数、指数、
  `inf` / `nan`）
- 布尔：`true` / `false`
- 日期时间：offset date-time、local date-time、local date、local time
- 数组：多行、尾逗号、嵌套、元素间注释
- 内联表：含点号键、闭合（不能再被 `[header]` 扩展）

## 错误信息

`TomlError` 带 1-based 的 `line` / `col`，以及可读的中文说明。
恢复模式下每个错误记成 `{line, col, message}`，供界面显示。
"""

from __future__ import annotations

import bisect
import datetime as _dt
import math
import re
from dataclasses import dataclass
from typing import Any, NoReturn

__all__ = [
    "TomlError",
    "parse",
    "parse_with_recovery",
]

#: 允许出现在 bare key 里的字符（TOML 只认 ASCII）
_BARE_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
)

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

#: 十进制整数：不允许前导零（`007` 非法），下划线只能夹在数字之间
_INT_DEC_RE = re.compile(r"^[+-]?(?:0|[1-9](?:_?[0-9])*)$")

#: 浮点：`1.5` / `1e9` / `1.5e-9`，整数部分同样不允许前导零
_FLOAT_RE = re.compile(
    r"^[+-]?(?:"
    r"(?:0|[1-9](?:_?[0-9])*)\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?"
    r"|(?:0|[1-9](?:_?[0-9])*)[eE][+-]?[0-9](?:_?[0-9])*"
    r")$"
)

#: 时间部分（秒必填 —— TOML 1.0 的要求，1.1 才放宽）
_TIME_BODY = r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
_DATE_BODY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_OFFSET = r"(?:[Zz]|[+-][0-9]{2}:[0-9]{2})"

_DATETIME_RE = re.compile(rf"^{_DATE_BODY}[Tt ]{_TIME_BODY}{_OFFSET}?$")
_DATE_RE = re.compile(rf"^{_DATE_BODY}$")
_TIME_RE = re.compile(rf"^{_TIME_BODY}$")

_SIMPLE_ESCAPES = {
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "f": "\f",
    "r": "\r",
    '"': '"',
    "\\": "\\",
}


class TomlError(ValueError):
    """解析失败。`line` / `col` 从 1 开始，方便直接指给用户看。"""

    def __init__(self, message: str, line: int = 1, col: int = 1) -> None:
        super().__init__(f"第 {line} 行第 {col} 列：{message}")
        self.msg = message
        self.line = line
        self.col = col

    def as_dict(self) -> dict[str, Any]:
        return {"line": self.line, "col": self.col, "message": self.msg}


@dataclass
class _Parser:
    text: str

    def __post_init__(self) -> None:
        self.n = len(self.text)
        self.pos = 0
        # 行首偏移，用于把 pos 换算成 行/列
        self._starts = [0]
        for i, ch in enumerate(self.text):
            if ch == "\n":
                self._starts.append(i + 1)
        self.problems: list[dict[str, Any]] = []
        self.root: dict[str, Any] = {}
        self.current: dict[str, Any] = self.root
        #: `[header]` 显式定义过的表（不能重复定义）
        self._explicit: set[int] = set()
        #: 点号键隐式建出来的表（不能被 `[header]` 再打开）
        self._dotted: set[int] = set()
        #: 内联表 / 字面量：完全封闭，谁都不能再往里写
        self._sealed: set[int] = set()

    # -- 入口 ---------------------------------------------------------
    def run(self, recover: bool) -> dict[str, Any]:
        while True:
            self._skip_doc_ws()
            if self.pos >= self.n:
                break
            before = self.pos
            try:
                if self._peek() == "[":
                    self._parse_header()
                else:
                    self._parse_kv()
            except TomlError as exc:
                if not recover:
                    raise
                self.problems.append(exc.as_dict())
                self._skip_bad_statement(before)
        return self.root

    # -- 基础工具 -----------------------------------------------------
    def _peek(self, k: int = 0) -> str:
        i = self.pos + k
        return self.text[i] if i < self.n else ""

    def _fail(self, msg: str) -> NoReturn:
        """报错并抛出。标注 `NoReturn` 是为了让类型检查知道这行之后
        不会继续执行 —— 否则它认为函数可能"没返回值"而在每个分支报错。"""
        line = bisect.bisect_right(self._starts, self.pos)
        col = self.pos - self._starts[line - 1] + 1
        raise TomlError(msg, line, col)

    def _skip_spaces(self) -> None:
        while self.pos < self.n and self.text[self.pos] in " \t":
            self.pos += 1

    def _skip_comment(self) -> None:
        if self.pos < self.n and self.text[self.pos] == "#":
            while self.pos < self.n and self.text[self.pos] != "\n":
                self.pos += 1

    def _skip_newline(self) -> None:
        if self.text.startswith("\r\n", self.pos):
            self.pos += 2
        elif self.pos < self.n and self.text[self.pos] in "\r\n":
            self.pos += 1

    def _skip_doc_ws(self) -> None:
        """跳过空白、注释、换行（文档层级）。"""
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
            elif ch == "#":
                self._skip_comment()
            else:
                return

    def _end_of_line(self) -> None:
        self._skip_spaces()
        self._skip_comment()
        self._skip_newline()

    def _skip_bad_statement(self, start: int) -> None:
        """恢复模式：跳过出错的那条语句，从下一行继续。

        遇到坏掉的多行结构（残留的 `]` / `}` / `,`）一并吃掉，
        否则下一轮会立刻再报一次同样的错，把问题列表刷满。
        """
        self.pos = start
        while self.pos < self.n and self.text[self.pos] != "\n":
            self.pos += 1
        if self.pos < self.n:
            self.pos += 1
        while True:
            j = self.pos
            while j < self.n and self.text[j] in " \t":
                j += 1
            if j < self.n and self.text[j] in "]},":
                self.pos = j
                while self.pos < self.n and self.text[self.pos] != "\n":
                    self.pos += 1
                if self.pos < self.n:
                    self.pos += 1
            else:
                return

    # -- 键 -----------------------------------------------------------
    def _parse_key(self) -> tuple[str, ...]:
        parts: list[str] = []
        while True:
            self._skip_spaces()
            ch = self._peek()
            if ch == '"':
                parts.append(self._parse_basic_string())
            elif ch == "'":
                parts.append(self._parse_literal_string())
            else:
                start = self.pos
                while self.pos < self.n and self.text[self.pos] in _BARE_CHARS:
                    self.pos += 1
                if self.pos == start:
                    self._fail("期望一个键名")
                parts.append(self.text[start : self.pos])
            self._skip_spaces()
            if self._peek() == ".":
                self.pos += 1
                continue
            return tuple(parts)

    # -- 表头 ---------------------------------------------------------
    def _parse_header(self) -> None:
        if self.text.startswith("[[", self.pos):
            self.pos += 2
            key = self._parse_key()
            self._skip_spaces()
            if not self.text.startswith("]]", self.pos):
                self._fail("数组表头缺少 ]]")
            self.pos += 2
            self._end_of_line()
            self._open_array_table(key)
            return

        self.pos += 1
        key = self._parse_key()
        self._skip_spaces()
        if self._peek() != "]":
            self._fail("表头缺少 ]")
        self.pos += 1
        self._end_of_line()
        self._open_table(key)

    def _descend(self, table: dict[str, Any], part: str) -> dict[str, Any]:
        """表头路径上的中间段：不存在就建，存在就往下走。"""
        nxt = table.get(part)
        if nxt is None:
            nxt = {}
            table[part] = nxt
            return nxt
        if isinstance(nxt, dict):
            if id(nxt) in self._sealed:
                self._fail(f"{part} 是内联表，不能再往里写")
            return nxt
        if isinstance(nxt, list):
            if not nxt or not isinstance(nxt[-1], dict):
                self._fail(f"{part} 是数组值，不能当表用")
            return nxt[-1]
        self._fail(f"{part} 已经是一个值，不能当表用")

    def _open_table(self, key: tuple[str, ...]) -> None:
        table = self.root
        for part in key[:-1]:
            table = self._descend(table, part)
        last = key[-1]
        path = ".".join(key)
        existing = table.get(last)
        if existing is None:
            new: dict[str, Any] = {}
            table[last] = new
            table = new
        elif isinstance(existing, dict):
            if id(existing) in self._sealed:
                self._fail(f"[{path}] 是内联表，不能重新定义")
            if id(existing) in self._explicit:
                self._fail(f"[{path}] 重复定义")
            if id(existing) in self._dotted:
                self._fail(f"[{path}] 已由点号键定义，不能再用表头定义")
            table = existing
        else:
            self._fail(f"[{path}] 与已有的值冲突")
        self._explicit.add(id(table))
        self.current = table

    def _open_array_table(self, key: tuple[str, ...]) -> None:
        table = self.root
        for part in key[:-1]:
            table = self._descend(table, part)
        last = key[-1]
        path = ".".join(key)
        existing = table.get(last)
        if existing is None:
            arr: list[Any] = []
            table[last] = arr
        elif isinstance(existing, list):
            arr = existing
        else:
            self._fail(f"[[{path}]] 与已有的值冲突")
        new: dict[str, Any] = {}
        arr.append(new)
        self.current = new

    # -- 键值 ---------------------------------------------------------
    def _parse_kv(self) -> None:
        key = self._parse_key()
        self._skip_spaces()
        if self._peek() != "=":
            self._fail("键后面期望 =")
        self.pos += 1
        self._skip_spaces()
        value = self._parse_value()
        self._end_of_line()
        self._assign(self.current, key, value)

    def _assign(
        self, table: dict[str, Any], key: tuple[str, ...], value: Any
    ) -> None:
        for part in key[:-1]:
            nxt = table.get(part)
            if nxt is None:
                nxt = {}
                table[part] = nxt
                # 点号键建出的中间表：能被后续点号键继续扩展，
                # 但不能被 `[header]` 重新打开
                self._dotted.add(id(nxt))
            elif isinstance(nxt, dict):
                if id(nxt) in self._sealed:
                    self._fail(f"{part} 是内联表，不能再往里写")
            else:
                self._fail(f"{part} 已经是一个值")
            table = nxt
        last = key[-1]
        if last in table:
            self._fail(f"键 {last} 重复定义")
        table[last] = value

    # -- 值 -----------------------------------------------------------
    def _parse_value(self) -> Any:
        ch = self._peek()
        if ch == '"':
            if self.text.startswith('"""', self.pos):
                return self._parse_basic_multiline()
            return self._parse_basic_string()
        if ch == "'":
            if self.text.startswith("'''", self.pos):
                return self._parse_literal_multiline()
            return self._parse_literal_string()
        if ch == "[":
            return self._parse_array()
        if ch == "{":
            return self._parse_inline_table()
        if not ch:
            self._fail("期望一个值，但已经到文件末尾")
        return self._parse_bare()

    def _parse_bare(self) -> Any:
        start = self.pos
        while self.pos < self.n and self.text[self.pos] not in " \t\r\n,]}#":
            self.pos += 1
        tok = self.text[start : self.pos]
        if not tok:
            self._fail("期望一个值")

        # 日期与时间之间允许用空格分隔（`1979-05-27 07:32:00`）
        if _DATE_RE.match(tok) and self._peek() in (" ", "\t"):
            save = self.pos
            j = self.pos
            while j < self.n and self.text[j] in " \t":
                j += 1
            k = j
            while k < self.n and self.text[k] not in " \t\r\n,]}#":
                k += 1
            cand = f"{tok} {self.text[j:k]}"
            if _DATETIME_RE.match(cand):
                self.pos = k
                tok = cand
            else:
                self.pos = save

        return self._stock(tok)

    def _stock(self, tok: str) -> Any:
        """把裸 token 归类成 bool / 数字 / 日期时间。"""
        if tok == "true":
            return True
        if tok == "false":
            return False
        if tok in ("inf", "+inf"):
            return math.inf
        if tok == "-inf":
            return -math.inf
        if tok in ("nan", "+nan"):
            return math.nan
        if tok == "-nan":
            return -math.nan

        temporal = _temporal(tok)
        if temporal is not None:
            return temporal

        body = tok
        sign = 1
        if body[:1] in ("+", "-"):
            if body[0] == "-":
                sign = -1
            body = body[1:]
        base = {"0x": 16, "0o": 8, "0b": 2}.get(body[:2].lower())
        if base is not None:
            digits = body[2:].replace("_", "")
            if not digits:
                self._fail(f"{tok!r} 缺少数字")
            try:
                return sign * int(digits, base)
            except ValueError:
                self._fail(f"{tok!r} 不是合法数字")

        if _INT_DEC_RE.match(tok):
            return int(tok.replace("_", ""))
        if _FLOAT_RE.match(tok):
            return float(tok.replace("_", ""))
        self._fail(f"无法识别的值 {tok!r}（字符串需要加引号）")

    # -- 字符串 -------------------------------------------------------
    def _parse_basic_string(self) -> str:
        self.pos += 1  # "
        out: list[str] = []
        while True:
            if self.pos >= self.n:
                self._fail("字符串没有闭合")
            ch = self.text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(out)
            if ch in "\r\n":
                self._fail("单行字符串里不能换行（要换行请用三引号）")
            if ch == "\\":
                out.append(self._escape())
                continue
            out.append(ch)
            self.pos += 1

    def _parse_basic_multiline(self) -> str:
        self.pos += 3  # """
        # 紧跟开始定界符的换行要吃掉
        self._skip_newline()
        out: list[str] = []
        while True:
            if self.pos >= self.n:
                self._fail("多行字符串没有闭合")
            if self.text.startswith('"""', self.pos):
                # 内容里允许出现 1~2 个连续引号，归属内容
                extra = 0
                while (
                    extra < 2
                    and self.pos + 3 + extra < self.n
                    and self.text[self.pos + 3 + extra] == '"'
                ):
                    extra += 1
                out.append('"' * extra)
                self.pos += 3 + extra
                return "".join(out)
            ch = self.text[self.pos]
            if ch == "\\":
                # 行尾续行：反斜杠 + 空白 + 换行 → 吃掉后面所有空白
                j = self.pos + 1
                while j < self.n and self.text[j] in " \t":
                    j += 1
                if j < self.n and self.text[j] in "\r\n":
                    self.pos = j
                    while self.pos < self.n and self.text[self.pos] in " \t\r\n":
                        self.pos += 1
                    continue
                out.append(self._escape())
                continue
            out.append(ch)
            self.pos += 1

    def _parse_literal_string(self) -> str:
        self.pos += 1  # '
        start = self.pos
        while True:
            if self.pos >= self.n:
                self._fail("字符串没有闭合")
            ch = self.text[self.pos]
            if ch == "'":
                value = self.text[start : self.pos]
                self.pos += 1
                return value
            if ch in "\r\n":
                self._fail("单行字符串里不能换行")
            self.pos += 1

    def _parse_literal_multiline(self) -> str:
        self.pos += 3  # '''
        self._skip_newline()
        start = self.pos
        while True:
            if self.pos >= self.n:
                self._fail("多行字符串没有闭合")
            if self.text.startswith("'''", self.pos):
                extra = 0
                while (
                    extra < 2
                    and self.pos + 3 + extra < self.n
                    and self.text[self.pos + 3 + extra] == "'"
                ):
                    extra += 1
                value = self.text[start : self.pos] + "'" * extra
                self.pos += 3 + extra
                return value
            self.pos += 1

    def _escape(self) -> str:
        self.pos += 1  # backslash
        if self.pos >= self.n:
            self._fail("转义符后面没有内容")
        ch = self.text[self.pos]
        if ch in _SIMPLE_ESCAPES:
            self.pos += 1
            return _SIMPLE_ESCAPES[ch]
        if ch == "u":
            self.pos += 1
            return chr(self._read_hex(4))
        if ch == "U":
            self.pos += 1
            return chr(self._read_hex(8))
        self._fail(f"无效的转义 \\{ch}")

    def _read_hex(self, count: int) -> int:
        chunk = self.text[self.pos : self.pos + count]
        if len(chunk) != count or any(c not in _HEX_DIGITS for c in chunk):
            self._fail(f"\\u / \\U 后面要跟 {count} 位十六进制")
        self.pos += count
        return int(chunk, 16)

    # -- 数组 / 内联表 ------------------------------------------------
    def _parse_array(self) -> list[Any]:
        self.pos += 1  # [
        out: list[Any] = []
        while True:
            self._skip_doc_ws()
            if self._peek() == "]":
                self.pos += 1
                return out
            if self.pos >= self.n:
                self._fail("数组没有闭合")

            raw = self._parse_value()
            out.append(raw)
            self._skip_doc_ws()
            ch = self._peek()
            if ch == ",":
                self.pos += 1
                continue
            if ch == "]":
                self.pos += 1
                return out
            self._fail("数组里期望 , 或 ]")

    def _parse_inline_table(self) -> dict[str, Any]:
        self.pos += 1  # {
        out: dict[str, Any] = {}
        self._skip_spaces()
        if self._peek() == "}":
            self.pos += 1
            self._sealed.add(id(out))
            return out
        while True:
            self._skip_spaces()
            key = self._parse_key()
            self._skip_spaces()
            if self._peek() != "=":
                self._fail("内联表里键后面期望 =")
            self.pos += 1
            self._skip_spaces()
            value = self._parse_value()
            self._assign(out, key, value)
            self._skip_spaces()
            ch = self._peek()
            if ch == ",":
                self.pos += 1
                continue
            if ch == "}":
                self.pos += 1
                self._sealed.add(id(out))
                return out
            if ch in "\r\n":
                self._fail("内联表不能跨行")
            self._fail("内联表里期望 , 或 }")


def _temporal(tok: str) -> Any:
    """识别四种日期时间；不是就返回 None。"""
    if _DATE_RE.match(tok):
        try:
            return _dt.date.fromisoformat(tok)
        except ValueError:
            return None
    if _TIME_RE.match(tok):
        try:
            return _dt.time.fromisoformat(tok)
        except ValueError:
            return None
    if not _DATETIME_RE.match(tok):
        return None
    # `fromisoformat` 认 `T` 和空格，但 `Z` 要 3.11+ 且大小写敏感；
    # 统一成 `T` + `+00:00` 最稳。
    normalized = tok.replace("t", "T")
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    try:
        return _dt.datetime.fromisoformat(normalized)
    except ValueError:
        return None


def parse(text: str) -> dict[str, Any]:
    """严格解析。语法错误抛 `TomlError`（带行列号）。"""
    return _Parser(text.lstrip("\ufeff")).run(recover=False)


def parse_with_recovery(text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """尽力解析：坏掉的语句跳过，其余照读。

    返回 `(数据, 问题列表)`，问题项形如
    `{"line": 19, "col": 73, "message": "..."}`。

    这是"配置文件坏了但用户还有救"的那条路：一份 200 行的配置错了 1 行，
    剩下 199 行仍然生效，而不是整份回退默认值。
    """
    parser = _Parser(text.lstrip("\ufeff"))
    data = parser.run(recover=True)
    return data, parser.problems
