"""中文分词与 FTS5 双列载荷。

对齐 v0.5.0 §3.2 / §4.5：
- FTS5 `unicode61` 对中文只按 Unicode 字符切分，"第一性原理" 会被当成一个整词，
  搜 "原理" 命中不了。因此写入时额外构造 `fts_payload(...)`：
    jieba 精确词 + bigram_cjk 全量二元组
  两份结果 OR 起来 → 两字词 / 子串均可命中。
- 查询侧使用同样的对称策略（`build_match_query`）。
- jieba 缺失时自动降级为纯 bigram，并在响应里显式带上 `search_mode=bigram` 告警。
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from app.core.transcript import strip_timestamps

_JIEBA_LOCK = threading.Lock()
_JIEBA_STATE: dict[str, object] = {"available": False, "module": None, "error": None}

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_WORD_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+|[A-Za-z0-9]+")
# FTS5 查询需要转义的字符
_FTS_SPECIAL = re.compile(r'[":()\*\^\-+]')


def _init_jieba() -> None:
    """延迟加载 jieba；失败则永久降级 bigram。"""
    with _JIEBA_LOCK:
        if _JIEBA_STATE["available"]:
            return
        try:
            import jieba  # type: ignore

            # jieba 首次加载会打印日志，静音之
            jieba.setLogLevel(60)
            _JIEBA_STATE["module"] = jieba
            _JIEBA_STATE["available"] = True
        except Exception as exc:  # noqa: BLE001
            _JIEBA_STATE["available"] = False
            _JIEBA_STATE["error"] = str(exc)


def jieba_available() -> bool:
    _init_jieba()
    return bool(_JIEBA_STATE["available"])


def search_mode() -> str:
    """当前分词模式：jieba_bigram 或 bigram。"""
    return "jieba_bigram" if jieba_available() else "bigram"


def jieba_error() -> str | None:
    _init_jieba()
    err = _JIEBA_STATE.get("error")
    return str(err) if err else None


def bigrams(text: str) -> list[str]:
    """CJK 连续片段的二元组切分。"""
    out: list[str] = []
    for run in _WORD_RE.findall(text):
        if _CJK_RE.match(run):
            if len(run) == 1:
                out.append(run)
            else:
                out.extend(run[i : i + 2] for i in range(len(run) - 1))
    return out


def tokenize(text: str) -> list[str]:
    """分词：jieba 词 + bigram（去重保序）。"""
    if not text:
        return []
    text = text.strip()
    if not text:
        return []

    seen: set[str] = set()
    tokens: list[str] = []

    def _push(tok: str) -> None:
        tok = tok.strip()
        if tok and tok not in seen:
            seen.add(tok)
            tokens.append(tok)

    if jieba_available():
        module = _JIEBA_STATE["module"]
        assert module is not None
        for word in module.cut(text):  # type: ignore[attr-defined]
            if _CJK_RE.search(word) or re.match(r"^[A-Za-z0-9]+$", word):
                _push(word)
    # bigram 始终附加（保证子串命中），与 jieba 结果取并集
    for bg in bigrams(text):
        _push(bg)
    return tokens


#: 单字 token（中文 / 数字 / 字母）不参与 OR 匹配（v70ad，v70ai 扩展）。
#:
#: 为什么必须过滤 —— 用户 2026-11-25 实测：
#:   搜「zzz不存在的词qqq」，返回了 8 条毫不相关的结果
#:   （「老板翻台」「一句话结论」…）。
#:
#: 根因：jieba 把查询切成了
#:   ['zzz','不','存在','的','词','qqq','不存','在的','的词']
#: 再拼成 `"不"* OR "的"* OR "词"* …` —— 而单字「的」做了前缀匹配，
#: **几乎命中全库所有文档**。于是"搜不到"变成"返回一堆垃圾"，
#: 比返回 0 条更糟（用户会以为搜索坏了）。
#:
#: v70ai 扩展：**单字数字同样有毒**。实测「我的3位」生成
#: `"3"* OR "我的"*` —— `"3"*` 会命中所有含 3 的文档，与「的」是同一个 bug。
#: 单字母（英文缩写、变量名）同理，一并过滤。
#:
#: 规则：长度为 1 的 token 不单独参与 OR。
#: 但**用户只输入一个字时必须保留**，否则单字搜索直接失效
#: （见 `build_match_plan` 的兜底）。
_NOISE_SINGLE_RE = re.compile(r"^[\u4e00-\u9fff\u3400-\u4dbf0-9A-Za-z]$")


def _is_noise_token(tok: str) -> bool:
    """是否「单字噪声」——单个中文/数字/字母，做前缀匹配等于全库匹配。"""
    return bool(_NOISE_SINGLE_RE.match(tok))


@dataclass(frozen=True)
class MatchPlan:
    """两级 MATCH 表达式：先严格（AND），不够再放宽（OR）。

    v70ai。为什么需要两级：

    | 查询 | 纯 OR（旧） | 纯 AND | 实测取舍 |
    |---|---|---|---|
    | 老板翻台 | 3 条（含无关的「这是我的3位」）| 1 条精准 | AND 更好 |
    | 我的3位 | 2 条 | 0 条 | 需要降级兜底 |
    | zzz不存在的词qqq | 1 条噪声 | 0 条 | AND 更好 |

    所以不能只用一种：**先 AND 求精准，完全没命中再 OR 兜底**。

    注意兜底条件是「AND 命中 0 条」，不是「少于 3 条」——
    实测（真实库）「这是我」AND 命中 1 条精准、OR 命中 3 条含无关，
    若按「少于 3 就降级」会把精准结果换掉，等于抵消本改动。
    """

    strict: str
    loose: str
    tokens: tuple[str, ...]

    @property
    def same(self) -> bool:
        """两级是否相同（单 token 时两者一样，无需重查）。"""
        return self.strict == self.loose


def _escape_token(tok: str) -> str:
    """token → FTS5 的前缀匹配项（双引号包住，避免被当运算符）。"""
    return f'"{_FTS_SPECIAL.sub(" ", tok).strip()}"*'


def build_match_plan(text: str, mode: str | None = None) -> MatchPlan:
    """构造两级 MATCH 表达式。

    单字噪声（中文/数字/字母）会被过滤，但**用户只输入一个字时保留** ——
    否则单字搜索直接失效。
    """
    text = (text or "").strip()
    if not text:
        return MatchPlan(strict="", loose="", tokens=())

    mode = mode or search_mode()
    tokens = tokenize(text) if mode == "jieba_bigram" else bigrams(text)

    effective = [t for t in tokens if not _is_noise_token(t)]
    if effective:
        tokens = effective
    if not tokens:
        tokens = [text]

    escaped: list[str] = []
    for tok in tokens:
        item = _escape_token(tok)
        # 清洗后可能只剩 `""*`（全是特殊字符），跳过
        if item == '""*':
            continue
        if item not in escaped:      # 去重，AND 里重复无意义
            escaped.append(item)

    if not escaped:
        return MatchPlan(strict="", loose="", tokens=())

    return MatchPlan(
        strict=" AND ".join(escaped),
        loose=" OR ".join(escaped),
        tokens=tuple(tokens),
    )


def build_match_query(text: str, mode: str | None = None) -> str:
    """向后兼容入口：返回放宽版（OR）表达式。

    老调用点（`core/fts.py`、`notes_service`）语义不变；
    需要 AND 优先的调用方请用 `build_match_plan`。
    """
    """构造 FTS5 MATCH 表达式。

    对每个有效 token 生成 `"token"*` 形式——前缀匹配保证输入 "第一" 能命中 "第一性原理"，
    同时双引号包住避免被当作 FTS5 运算符。

    v70ad：**过滤中文单字 token**，理由见 `_SINGLE_CJK_MAX` 上方的注释。
    注意只在"还有别的 token"时才过滤 —— 如果用户就输入一个字（比如搜「鹏」），
    那这个字就是他唯一的意图，必须保留，否则搜索直接失效。
    """
    return build_match_plan(text, mode).loose


def fts_payload(text: str) -> str:
    """写入 FTS5 的载荷文本：token 以空格连接。

    注意：FTS5 unicode61 分词器会把空格作为 token 边界，因此用空格连接的 token
    会被切成独立词条，查询侧 `token*` 前缀匹配即可命中。

    v70ai（批次 3）：先剥掉行首 `- [mm:ss]` 时间码。实测 `[00:00]` 会被分词成
    `00`/`08`/`35` 这类纯数字 token，让「搜 00」命中所有视频笔记。剥离放这里
    而不是各调用点，是因为索引、重建、增量更新都会经过本函数，漏一处就漏全部。
    """
    if not text:
        return ""
    return " ".join(tokenize(strip_timestamps(text)))


def build_fts_payload(fields: dict[str, str]) -> str:
    """把多个字段合并为一个 FTS 载荷（标题权重更高 → 重复一次）。"""
    chunks: list[str] = []
    for key, weight in (("title", 3), ("tags", 2), ("summary", 2), ("manuscript", 1), ("body", 1)):
        value = fields.get(key)
        if not value:
            continue
        payload = fts_payload(value)
        if payload:
            chunks.extend([payload] * weight)
    return " ".join(chunks)


def normalize_tag(name: str) -> str:
    """标签归一化：去空白、全角转半角、大小写统一（仅 ASCII 字母）。"""
    if not name:
        return ""
    value = name.strip()
    # 全角字符转半角
    value = "".join(
        chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch for ch in value
    )
    value = value.replace("　", " ")
    value = re.sub(r"\s+", " ", value).strip()
    # ASCII 统一小写（中文无影响）
    value = re.sub(r"[A-Z]", lambda m: m.group(0).lower(), value)
    return value
