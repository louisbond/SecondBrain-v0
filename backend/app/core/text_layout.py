"""基础排版（v48）：把采集到的原始文字整理成可读正文。

**纯函数，不调模型** —— 采集回来的文字常见毛病是：多余空行、
硬换行把一句话拆碎、复制带进来的重复行、全角空格混排、
网页导航残留。这类问题用规则修最合适：快、免费、结果确定。

需要「按自己的要求重写」的，用排版提示词走模型那条路
（见 `app/services/layout_service.py`）。

单独成模块是为了能直接写单元测试 —— 排版结果错在哪一行，
必须是可复现、可断言的。
"""

from __future__ import annotations

import re
import unicodedata

# 网页抓取常见的噪声行（单独成行且很短，基本可判定是导航/版权/关注提示）
_NOISE_PATTERNS = [
    re.compile(r"^\s*(分享|转发|收藏|点赞|评论|关注|订阅|更多|展开|收起|举报|复制链接)\s*$"),
    # 注意：正则里不能用 \b —— 它只认 ASCII 单词字符，
    # 「长按识别二维码」里的「按识」不是词边界，\b 永远不成立（v48 单测踩过）。
    re.compile(r"^\s*(扫码|长按|识别二维码|打开[^\n]{0,20}app|点击[^\n]{0,20}链接).*$"),
    re.compile(r"^\s*(版权|©|未经授权|侵权|如有侵权)"),
    re.compile(r"^\s*(关注|粉丝|获赞|播放|点赞|收藏)\s*[:：]\s*\d"),
]

# 连续三个以上空行压成两个
_MULTI_BLANK = re.compile(r"\n{3,}")
# 行尾空白
_TRAILING_WS = re.compile(r"[ \t　]+$", re.MULTILINE)
# 中文之间的多余空格（中文标点前后）
_CJK_SPACE = re.compile(r"(?<=[一-鿿，。！？；：、「」『』（）《》])[ \t]+")
# 英文/数字之间的多余空格
_MULTI_SPACE = re.compile(r"[ \t]{2,}")
# 单个换行 + 缩进（硬换行残留）
_HARD_BREAK = re.compile(r"(?<=[^\n])\n[ \t　]+(?=\S)")


def _is_noise(line: str) -> bool:
    """判断一行是否是抓取噪声。"""
    s = line.strip()
    if not s:
        return False
    if len(s) > 40:
        return False
    return any(p.match(s) for p in _NOISE_PATTERNS)


def basic_layout(text: str) -> str:
    """基础排版：去掉抓取噪声、压多余空行、清理空格、合并硬换行。

    规则（顺序有意义）：
      1. 统一换行符；
      2. 去掉整行噪声（分享/扫码/版权…）；
      3. 连续重复行去重（同一句被复制两遍的常见情况）；
      4. 合并硬换行：中文句子里被拆断的行接回去；
      5. 清理行尾空白与中文间多余空格；
      6. 连续空行压成最多两个（段落之间留一个空行）。
    """
    if not text or not text.strip():
        return ""

    # 1) 统一换行
    s = text.replace("\r\n", "\n").replace("\r", "\n")

    # 2) 去噪声行
    lines = [ln for ln in s.split("\n") if not _is_noise(ln)]

    # 3) 连续重复行去重
    deduped: list[str] = []
    for ln in lines:
        stripped = ln.strip()
        if deduped and stripped and deduped[-1].strip() == stripped:
            continue
        deduped.append(ln)
    s = "\n".join(deduped)

    # 4) 合并硬换行：上一行没有句末标点且下一行不是空行 → 接上一行
    out: list[str] = []
    for ln in s.split("\n"):
        if out:
            prev = out[-1].rstrip()
            cur = ln.strip()
            # 上一行以句末标点结尾、或者当前行是空行 → 不合并
            ends_sentence = bool(prev) and prev[-1] in "。！？；：.!?;:"
            is_heading = prev.startswith("#")
            if prev and cur and not ends_sentence and not is_heading:
                # 合并（去掉原换行，保留一个空格或直接相接）
                sep = "" if (prev[-1].isascii() and cur[0].isascii()) else ""
                out[-1] = prev + sep + cur
                continue
        out.append(ln)
    s = "\n".join(out)

    # 5) 清理空格
    s = _TRAILING_WS.sub("", s)
    s = _CJK_SPACE.sub("", s)
    s = _MULTI_SPACE.sub(" ", s)

    # 6) 压空行
    s = _MULTI_BLANK.sub("\n\n", s)

    # 全角空格统一成普通空格
    s = s.replace("　", " ")

    return s.strip()


def normalize_text(text: str) -> str:
    """更保守的规范化：只统一字符形态，不动段落结构。

    用于「我只是想去掉全角/多余空白」这种轻需求。
    """
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text.replace("\r\n", "\n").replace("\r", "\n"))
    s = _TRAILING_WS.sub("", s)
    s = _MULTI_BLANK.sub("\n\n", s)
    return s.strip()


def diff_summary(before: str, after: str) -> dict[str, int]:
    """排版前后的变化统计（给界面显示「改了 N 行」）。"""
    b = before.split("\n") if before else []
    a = after.split("\n") if after else []
    return {
        "before_lines": len(b),
        "after_lines": len(a),
        "before_chars": len(before or ""),
        "after_chars": len(after or ""),
    }
