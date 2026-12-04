"""A 层 md 的结构模型（批次 6 第 3 步）。

## 为什么要这一层

采集阶段的原素材 md 结构是固定的：

```
# 原始内容：{title}

![[xxx.mp3]]            ← 可选，音频内嵌

## 字幕/正文全文         ← 主正文（可能是带时间轴的列表）
{transcript}

## 画面文字（OCR）        ← 可选，另一条写路径的产物
{ocr}

## 来源
{url}
```

在这之前，**有 9 处代码各自用字符串切片拼这段结构**：

```python
head, _, tail = body.partition("## 字幕/正文全文")
content, _, source_part = tail.partition("## 来源")
```

每一处都自己决定"哪里是正文、哪里是来源、要不要保留 OCR 段"。
后果是批次 3 已经踩过的：OCR 补字把时间轴换成纯文本、重试 ASR 把 OCR
段删掉、重试 OCR 叠两份 —— 全都是静默的，因为拼错了也还是一份"看起来
正常"的 markdown。

这一层把它们统一成：**读到结构里改，再整体渲染回去**。
段落标记只在这里出现一次。

## 与 `core/transcript.py` 的分工

| 模块 | 管什么 |
|---|---|
| `core/transcript.py` | 单个 `## 段` 的拼接/删除（`splice_section` / `drop_section`）+ 时间轴渲染 |
| 本模块 | **整份文档**的结构：标题、音频内嵌、三段正文、来源，以及"渲染回文本" |

`transcript.py` 是"在一个已有 body 上就地改一段"，本模块是"把 body
拆成字段、改字段、重新渲染"。后者能保证渲染结果和读取语义始终一致 ——
前者只能保证"我改的那一段对"。

## 兼容性优先

`render()` 的输出必须和改造前的格式**逐字节一致**，否则会把用户
已有的 md 全部改写一遍（diff 噪音、Obsidian 链接可能失效）。
`tests/test_v70as_inbox_doc.py` 用真实产物做基准锁住这一点。

## 未知段落怎么办

用户在 Obsidian 里可能自己加了 `## 我的笔记` 之类。这些**必须原样保留**，
不能因为不认识就丢掉 —— 那是用户的内容。`extra` 字段按原顺序保存，
渲染时原样接在 OCR 段之后、`## 来源` 之前。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "HEADING_MAIN",
    "HEADING_OCR",
    "HEADING_LEGACY_ASR",
    "HEADING_SOURCE",
    "AInboxDoc",
    "parse_body",
]

#: 主正文段的标题。老条目可能叫 `## ASR 转写全文`（无字幕段的视频），
#: 读取时两者等价，渲染时统一写前者。
HEADING_MAIN = "字幕/正文全文"
HEADING_LEGACY_ASR = "ASR 转写全文"
HEADING_OCR = "画面文字（OCR）"
HEADING_SOURCE = "来源"

#: 主正文还没取到时的占位说明。
#:
#: ## 为什么必须有（用户实测，2026-11-27）
#:
#: `data/cache/review/2026-11-27-原来世间只有一门学科.md` 全文 358 字节，
#: `## 字幕/正文全文` 下面是**空的** —— 因为采集时走了 `need_transcript`
#: 分支（正文留空等转写），而转写 job 永远没结束，md 就永久停在空正文。
#: 用户打开笔记只看到一个标题和一个空段落，既不知道在等什么、
#: 也不知道该不该重试。
#:
#: 本文件里 OCR 段早就做到了"空段落不渲染"，主正文段漏了 ——
#: 于是每份等转写的文档都多一个孤零零的 `## 字幕/正文全文`。
#: 现在统一：主正文为空时写一句说明，而不是留一个空标题。
PLACEHOLDER_PENDING = (
    "（尚未取到字幕/正文）\n\n"
    "> 本条还在读取中，完成后会自动写入这里。\n"
    "> 如果长时间没有内容，可以在任务栏点「重试」，或手动补正文。"
)

#: 音频内嵌行：Obsidian 的 `![[xxx.mp3]]`
_EMBED_RE = re.compile(r"^!\[\[[^\]]+\]\]\s*$")


#: 已知的"占位正文"文案（我们自己写进去的、不含任何用户内容）。
#:
#: ## 为什么需要这张表
#
# 「正文非空」不等于「采集到了内容」。采集链路上有三处会写占位：
#   · `items.py` 上传后先写「（等待本地视频转写）」，等 ASR 覆盖；
#   · `bilibili.py` 拿不到字幕时写「（本视频确实没有字幕，正文仅为简介）」；
#   · 本模块 `PLACEHOLDER_PENDING`（转写还没完成的说明）。
#
# 如果只判 `text.strip()`，这些占位会被当成"有正文"，于是
# `_update_inbox_body` 把 md 标成 `extracted` —— 而实际什么都没采到。
# 运维在 item 7 上踩到的就是这一类（md 说 extracted、正文 0 字符）。
_PLACEHOLDER_TEXTS = (
    "（等待本地视频转写）",
    "(等待本地视频转写)",
    "（本视频确实没有字幕，正文仅为简介）",
    "(本视频确实没有字幕，正文仅为简介）",
    "（未获取到字幕：B 站要求登录态才返回字幕列表）",
    # 本模块 `PLACEHOLDER_PENDING` 的**首句**。完整版带 `>` 说明行，
    # 由下面 `body == PLACEHOLDER_PENDING.strip()` 单独判；这里补首句是为了
    # 兜住"只取了首句"或"说明行被用户删掉"的情况。
    "（尚未取到字幕/正文）",
)

#: 正文短于这个长度且没有实质字符时，视为没有内容。
#:
#: 为什么还要一道长度兜底：占位文案会随版本变化（改一个字就漏判），
#: 而"10 个字符的正文"几乎不可能是真实转写结果 —— 实测最短的真实
#: 短视频转写都有几百字。两道判据叠加才稳。
_MIN_REAL_CHARS = 40


#: 比对占位文案时要抹掉的字符：各种括号 + 空白。
#:
#: 为什么需要：占位是我们自己写的句子，但括号会被写成
#: `（）` / `()` / `(）` 混用（实测真出现过），空白也可能多一个。
#: 穷举组合会漏，归一化再比才稳。
_FLATTEN_RE = re.compile(r"[（）()\[\]【】\s]+")


def _flatten(text: str) -> str:
    """去掉括号与空白，用于占位文案的等价比对。"""
    return _FLATTEN_RE.sub("", text or "")


def is_placeholder_text(text: str) -> bool:
    """这段正文是不是"占位/无实质内容"（不是真的采集到了东西）。

    两道判据（与 `rescue_items_from_md.py` 的抢救脚本保持一致）：

    1. **命中已知占位文案** —— 精确匹配（去掉首尾空白后）。
       占位是我们自己写的固定句子，能精确列出来就不该用模糊匹配。
    2. **兜底：太短且没有实质字符** —— 占位文案会随版本变化，
       改一个字就漏判；而真实的转写/抓取结果不会只有寥寥几字。

    注意判据 2 的阈值取 40：实测最短的真实转写（几十秒短视频）也有几百字，
    40 已经非常宽松，不会误伤。

    ## 与 `scripts/rescue_items_from_md.py` 的关系：**别合并**

    那个救援脚本里也有一个 `is_placeholder()`，逻辑相似但**语义不同**，
    而且必须不同：

    | 输入 | 本函数 | 救援脚本 |
    |---|---|---|
    | `""`（空正文） | True | **False**（单独按"空正文"处理） |
    | `"（等待本地视频转写）"` | True | True |

    救援脚本要区分"占位符"和"空正文"：占位符**跳过不插**（从没转写成功，
    插进去是空壳），空正文**保留记录但 status 压回 queued**（采集真跑过，
    只是没拿到内容）。如果让它复用本函数，后者会被当成前者跳过 ——
    用户本来能"重新采集"的条目会凭空消失。

    另外那个脚本刻意**零 app 依赖**（`grep -c "from app"` 的结果是 0）：
    它就是要在 app 起不来（库坏了、导入报错）时用的，绑上 app 包恰恰会在
    最需要它的时候导入失败。

    所以这是**有意的两份实现**，代价是文案改动要同步两处。看到重复想"统一"
    之前，先读这段。
    """
    body = (text or "").strip()
    if not body:
        return True
    # 去掉占位说明里的注释行再比（`PLACEHOLDER_PENDING` 带 `>` 说明行）
    if body == PLACEHOLDER_PENDING.strip():
        return True
    # 归一化后比对：括号有全角/半角/混用几种写法（实测「(等待本地视频转写）」
    # 这种混搭真出现过），穷举组合会漏。去掉所有括号与空白再比。
    flat = _flatten(body)
    for known in _PLACEHOLDER_TEXTS:
        if flat == _flatten(known):
            return True
    # 兜底：太短 + 没有实质字符（只有标点/括号也算没有）
    if len(body) >= _MIN_REAL_CHARS:
        return False
    # 短到不像真实内容，且（没有实质字符 或 里面夹着已知占位）→ 判为占位
    return bool(
        not re.search(r"[\w\u4e00-\u9fff]", body)
        or any(_flatten(known) in flat for known in _PLACEHOLDER_TEXTS)
    )


def _heading_re(heading: str) -> re.Pattern[str]:
    return re.compile(rf"(?m)^##[ \t]+{re.escape(heading)}[ \t]*$")


def _split_sections(body: str) -> tuple[str, list[tuple[str, str]]]:
    """把 body 拆成 `(第一个二级标题之前的文本, [(标题, 内容), ...])`。

    用正则找 `## x` 行头而不是 `split("## ")`：标题里可能有空格、
    全角括号，而 `## ` 也可能出现在正文行内（比如引用别人的话）。
    只认**行首**的二级标题。
    """
    matches = list(re.finditer(r"(?m)^##[ \t]+(\S[^\n]*?)[ \t]*$", body))
    if not matches:
        return body, []
    head = body[: matches[0].start()]
    sections: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections.append((m.group(1).strip(), body[m.end() : end]))
    return head, sections


@dataclass
class AInboxDoc:
    """A 层原素材的结构化表示。

    字段顺序就是渲染顺序（`audio` 在正文之前，`source` 在最后）。
    """

    #: `# 原始内容：{title}` 里的 title（不含前缀）
    title: str = ""
    #: 音频内嵌行，形如 `![[2026-11-26-标题.mp3]]`；空串 = 没有音频
    audio_embed: str = ""
    #: `## 字幕/正文全文` 的内容（不含标题行）
    transcript: str = ""
    #: `## 画面文字（OCR）` 的内容；空串 = 没有这一段
    ocr: str = ""
    #: `## 来源` 的内容（一般是一行 URL）
    source: str = ""
    #: 原文里到底有没有 `## 来源` 这一段（哪怕是空的）。
    #:
    #: 渲染不能凭 `source` 为空就省略整段 —— 那样会改变已有文件的形状
    #: （用户 diff 时会看到"少了一段"）。同时也不能凭它为空就硬加一段
    #: （残缺文档不该凭空多出空标题）。所以单独记一个"有没有"。
    has_source: bool = True
    #: 不认识的段落，按原顺序保留（用户自己加的 `## 我的笔记` 之类）
    extra: list[tuple[str, str]] = field(default_factory=list)

    # -- 读取 ---------------------------------------------------------
    @classmethod
    def parse(cls, body: str) -> AInboxDoc:
        """把 md 正文拆成结构。**任何形状的输入都不能抛异常**。

        md 是用户可以直接编辑的，可能被 Obsidian 改过、可能缺段、
        可能有额外段。解析失败等于"打开笔记就崩"，所以这里全程容错：
        认不出的内容进 `extra`，认不出的标题当正文。
        """
        head, sections = _split_sections(body)

        doc = cls()
        # 标题：`# 原始内容：xxx`
        for line in head.splitlines():
            if line.startswith("# "):
                raw = line[2:].strip()
                doc.title = raw.split("：", 1)[1] if "：" in raw else raw
                break
        # 音频内嵌可能在标题下方，也可能被旧代码塞进第一个二级段之前
        for line in head.splitlines():
            if _EMBED_RE.match(line.strip()):
                doc.audio_embed = line.strip()
                break

        doc.has_source = False
        main_seen = False
        for heading, content in sections:
            if heading in (HEADING_MAIN, HEADING_LEGACY_ASR):
                # 同一份文档里两个正文段（旧数据）→ 后者优先，
                # 但不能把前者的内容丢掉：拼在一起，用户至少能看到全部。
                if main_seen and doc.transcript.strip():
                    doc.transcript = doc.transcript.rstrip("\n") + "\n\n" + content.strip("\n")
                else:
                    doc.transcript = content.strip("\n")
                main_seen = True
                # 占位说明不是正文 —— 读回成空串。
                #
                # 不做这一步有两个后果，都会静默出事：
                #   · 用户看到/搜到的"正文"是那句「尚未取到字幕/正文」，
                #     拿它算字数、做 AI 摘要、生成向量全是噪声；
                #   · 占位会被当成真实内容，转写成功后 `with_transcript`
                #     覆盖是覆盖了，但任何"正文非空就跳过重建"的判断
                #     从此都错（占位让正文看起来永远非空）。
                if doc.transcript.strip() == PLACEHOLDER_PENDING.strip():
                    doc.transcript = ""
            elif heading == HEADING_OCR:
                doc.ocr = content.strip("\n")
            elif heading == HEADING_SOURCE:
                doc.source = content.strip("\n")
                doc.has_source = True
            else:
                doc.extra.append((heading, content.strip("\n")))
        return doc

    # -- 修改 ---------------------------------------------------------
    def with_transcript(self, text: str) -> AInboxDoc:
        """换主正文。**不动** OCR 段和额外段。"""
        self.transcript = (text or "").strip("\n")
        return self

    def with_ocr(self, text: str) -> AInboxDoc:
        """换 OCR 段。**不动**主正文（这就是批次 3 那个 bug 的修法）。"""
        self.ocr = (text or "").strip("\n")
        return self

    def ensure_audio(self, embed: str) -> AInboxDoc:
        """没有音频内嵌时补上；已有就不动（不重复叠）。"""
        if embed and not self.audio_embed:
            self.audio_embed = embed.strip()
        return self

    # -- 渲染 ---------------------------------------------------------
    def render(self) -> str:
        """渲染成 md 正文。输出格式与改造前**逐字节一致**。

        空段落不渲染（`## 画面文字（OCR）` 没有内容时整段不出现），
        否则每份文档都会多一个空标题。
        """
        parts: list[str] = []
        title = self.title or "未命名"
        parts.append(f"# 原始内容：{title}")

        if self.audio_embed:
            parts.append(self.audio_embed)

        transcript = self.transcript.strip("\n")
        # 空正文不留空标题（证据 E）。
        #
        # 原来是无条件 `## {HEADING_MAIN}\n{transcript}`，正文为空时
        # 留下一个孤零零的 `## 字幕/正文全文` —— 用户打开笔记看到的是
        # 「一个标题 + 一个空段落」，既不知道在等什么也不知道能不能重试。
        # 本文件的注释早就写了"空段落不渲染"，OCR 段做到了，主正文段漏了。
        #
        # ## 为什么用占位而不是整段不渲染
        #
        # 主正文段是这份文档的**主体**，整段消失会让 md 结构变形
        # （`## 来源` 直接顶到标题下面），而且"没有这一段"和"这一段是空的"
        # 在用户眼里没区别，但后者能给出下一步该做什么。
        # 占位文案进 `parse()` 时会被还原成空串（见上面的处理），
        # 所以 parse→render 仍然幂等。
        parts.append(
            f"## {HEADING_MAIN}\n{transcript or PLACEHOLDER_PENDING}".rstrip("\n")
        )

        ocr = self.ocr.strip("\n")
        if ocr:
            parts.append(f"## {HEADING_OCR}\n{ocr}")

        for heading, content in self.extra:
            parts.append(f"## {heading}\n{content.strip(chr(10))}")

        source = self.source.strip("\n")
        # 原文档有 `## 来源` 段就保留（哪怕是空的），没有就不凭空造一个 ——
        # 前者避免"改了标题，文件里少了一段"的 diff 噪音，
        # 后者避免残缺文档凭空多出空标题。
        if self.has_source or source:
            parts.append(f"## {HEADING_SOURCE}\n{source}".rstrip("\n"))

        return "\n\n".join(parts) + "\n"


def parse_body(body: str) -> AInboxDoc:
    """`AInboxDoc.parse` 的函数式入口（便于链式调用与测试）。"""
    return AInboxDoc.parse(body)


def audio_embed_for(audio_path: str | None) -> str:
    """音频绝对路径 → 内嵌行。空路径返回空串。"""
    if not audio_path:
        return ""
    return f"![[{Path(audio_path).name}]]"


def default_frontmatter(
    *,
    url: str,
    platform: str,
    extractor: str,
    asr: bool,
    screenshots: list[str] | None,
    staged: bool,
    captured_at: str,
    audio_file: str = "",
) -> dict[str, Any]:
    """新建原素材时的标准 frontmatter。

    抽出来是因为有两个地方会"从零建一份"（`_write_inbox` 和
    `promote_inbox` 的兜底分支），两边必须一致 —— 否则同一个条目
    走不同路径进来的 frontmatter 不一样，排查时非常迷惑。
    """
    fm: dict[str, Any] = {
        "type": "inbox",
        "source_url": url,
        "platform": platform,
        "captured_at": captured_at,
        "extractor": extractor,
        "asr": bool(asr),
        "status": "extracted",
        "screenshots": screenshots or [],
    }
    if staged:
        # 标记留在缓存区，方便 rebuild / 排错时区分「真 A 层」与「待审」
        fm["staged"] = True
    if audio_file:
        fm["audio_file"] = audio_file
    return fm


#: 每**分钟**音频/视频该有多少字，低于它就认为内容可能不完整。
#:
#: 取值依据（实测样本，中文口播）：
#:   · 正常语速口播：250~400 字/分钟
#:   · 慢速/停顿多：180~250
#:   · 本项阈值 60 —— 比正常慢 3~6 倍才触发，**只抓严重残缺**
#:     （比如 20 分钟视频只拿到 377 字 ≈ 19 字/分钟）。
#:
#: 为什么不取 150：字幕接口返回的"部分字幕"通常也有 100+ 字/分钟，
#: 定太高会把"字幕略少"误报成"内容残缺"，用户会开始忽略这个标记。
#: 宁可少报，也别让它变成狼来了。
_MIN_CHARS_PER_MINUTE = 60

#: 短于这个时长就不判了 —— 十几秒的短视频本来就没几个字。
_MIN_DURATION_MS = 60_000


def incomplete_reason(text: str, duration_ms: int | None) -> str:
    """正文相对音频时长**明显太少**时，返回一句原因；否则返回空串。

    ## 为什么需要这个标记（用户 2026-11-28）

    原话：「内容提取不完整的要有记号作为提示」。

    真实场景：B 站字幕接口对同一视频会返回 0 / 377 / 2592 字三种结果。
    377 字那次不是空（`is_placeholder_text` 判不出来），但相对 13 分钟的
    视频只有 29 字/分钟 —— 实际漏了 85% 的内容。用户拿到这样一条笔记，
    界面没有任何提示，只能自己点开发现"怎么这么短"。

    ## 判据

    `字数 / 时长分钟 < _MIN_CHARS_PER_MINUTE(60)` 就算不完整。

    只看**时长已知**的情况（`duration_ms > _MIN_DURATION_MS`）：
    拿不到时长就不判 —— 编一个结论比不给结论更糟。

    :param text: 正文（调用方应传清洗后的纯文本）
    :param duration_ms: 音视频总时长，毫秒；0/None 表示未知
    :returns: 中文提示；空串表示正常或无法判定
    """
    body = (text or "").strip()
    if not body:
        return ""
    dur = int(duration_ms or 0)
    if dur < _MIN_DURATION_MS:
        return ""
    minutes = dur / 60_000
    cpm = len(body) / minutes if minutes > 0 else 0
    if cpm >= _MIN_CHARS_PER_MINUTE:
        return ""
    return (
        f"内容可能不完整：{minutes:.1f} 分钟的音视频只取到 {len(body)} 字"
        f"（约 {cpm:.0f} 字/分钟，正常口播 250 字/分钟以上）。"
        f"建议点「重新采集」或改用「强制转写」。"
    )
