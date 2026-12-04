"""Vault 读写层：Markdown 是唯一真相源。

对齐 v0.5.0 §4.1–§4.4：
- A 层 `01_Inbox/`：原文全文 + 字幕 + 截图 + 来源
- B 层 `02_Processed/`：AI 摘要 + 个人手稿 + 受控标签 + 相关链接
- C 层 `03_Notes/`：创作笔记（单一类型，form 字段区分）

Frontmatter 采用手写 YAML 子集（避免引入 pyyaml 依赖），支持：
    key: value
    key: [a, b, c]
    key:
      - a
      - b
    key: |
      多行文本
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.tokenizer import normalize_tag

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)


# --------------------------------------------------------------------------
# Frontmatter 解析 / 序列化
# --------------------------------------------------------------------------

def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """解析 md 文件 → (frontmatter dict, 正文)。

    支持本项目实际用到的那一撮 YAML：标量、`[a, b]` 行内数组、
    `key:` + `- item` 块数组、布尔、以及 **`|` / `>` 块标量**。

    ⚠ 块标量必须支持（2026-11-16 修）：`dump_frontmatter()` 把含换行的字符串
    写成 `key: |`，而本函数原先只处理到"值以 | 开头 → 置空串"就结束了，
    后面的缩进行继续走普通分支：
      · 行内有 ASCII `:` → 被当成新 key，frontmatter 被污染；
      · 行首是 `- ` → 被当成数组项，多行摘要变成字符串列表。
    后果是**写进去的 AI 摘要 / 个人手稿读回来是空或列表**：
    阅读页两块空白；`fill_manuscript` 再把被污染的 frontmatter 写回去，
    摘要就被抹成 `ai_summary: []`（数据丢失）。写-读必须闭环。
    """
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    raw = m.group(1)
    body = text[m.end() :]
    data: dict[str, Any] = {}
    current_key: str | None = None

    # 块标量状态（`|` 保留换行，`>` 折行成空格）
    block_key: str | None = None
    block_lines: list[str] = []
    block_folded = False

    def _dedent(lines: list[str]) -> list[str]:
        """按非空行的**最小缩进**统一去掉前缀，保留块内自身的相对缩进。"""
        indents = [len(ln) - len(ln.lstrip()) for ln in lines if ln.strip()]
        cut = min(indents) if indents else 0
        return [ln[cut:] if ln.strip() else "" for ln in lines]

    def _flush_block() -> None:
        nonlocal block_key, block_lines, block_folded
        if block_key is None:
            return
        lines = _dedent(block_lines)
        if block_folded:
            # 折行：空行分段，段内单行连成一句
            paras: list[str] = []
            buf: list[str] = []
            for ln in lines:
                if ln.strip():
                    buf.append(ln.strip())
                elif buf:
                    paras.append(" ".join(buf))
                    buf = []
            if buf:
                paras.append(" ".join(buf))
            value = "\n".join(paras)
        else:
            value = "\n".join(lines)
        data[block_key] = value.rstrip("\n")
        block_key = None
        block_lines = []
        block_folded = False

    lines = raw.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]

        # 在块标量内部：缩进行与空行都归它，遇到顶格的新 key 才结束
        if block_key is not None:
            if not line.strip():
                block_lines.append("")
                i += 1
                continue
            if line[0] in (" ", "\t"):
                block_lines.append(line)
                i += 1
                continue
            _flush_block()
            continue  # 同一行回到循环顶部，按普通行再处理一次

        i += 1
        if not line.strip() or line.strip().startswith("#"):
            continue
        # 列表项
        if line.lstrip().startswith("- ") and current_key:
            value = line.lstrip()[2:].strip().strip('"').strip("'")
            existing = data.get(current_key)
            if not isinstance(existing, list):
                existing = []
            existing.append(value)
            data[current_key] = existing
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value == "":
            data[key] = []
            current_key = key
            continue
        current_key = key
        if value.startswith("["):
            inner = value.strip("[]").strip()
            if not inner:
                data[key] = []
            else:
                data[key] = [
                    v.strip().strip('"').strip("'") for v in inner.split(",") if v.strip()
                ]
        elif value in ("true", "false"):
            data[key] = value == "true"
        elif value[0] in ("|", ">"):
            # 块标量：`|` 保留换行，`>` 折行；`-` / `+` 只影响首尾空行，
            # 统一在 _flush_block 里 rstrip 掉（dump_frontmatter 不写尾部空行）
            block_key = key
            block_folded = value[0] == ">"
            block_lines = []
            data[key] = ""
        else:
            data[key] = value.strip('"').strip("'")
    _flush_block()
    return data, body


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if "\n" in text:
        return ""
    if text == "" or any(ch in text for ch in ":#[]{}\",'") or text.strip() != text:
        escaped = text.replace('"', '\\"')
        return f'"{escaped}"'
    return text


def dump_frontmatter(data: dict[str, Any]) -> str:
    """frontmatter dict → YAML 文本（含 --- 包裹）。"""
    lines = ["---"]
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, list):
            if not value:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in value:
                    lines.append(f"  - {_yaml_scalar(item)}")
        elif isinstance(value, str) and "\n" in value:
            lines.append(f"{key}: |")
            for ln in value.splitlines():
                lines.append(f"  {ln}")
        else:
            lines.append(f"{key}: {_yaml_scalar(value)}")
    lines.append("---")
    return "\n".join(lines)


def render_markdown(frontmatter: dict[str, Any], body: str) -> str:
    """组装完整 md 文件内容。"""
    return f"{dump_frontmatter(frontmatter)}\n{body.lstrip(chr(10))}"


# --------------------------------------------------------------------------
# 笔记读写
# --------------------------------------------------------------------------

def _as_text(value: Any) -> str:
    """frontmatter 里的取值 → 纯文本。

    历史数据兼容：块标量一度被误解析成字符串列表，`str(list)` 会得到
    `['第一行', '第二行']` 这种垃圾。这里用换行拼回去，至少内容还在。
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "\n".join(_as_text(v) for v in value if v is not None)
    return str(value)


@dataclass
class Note:
    """一条 B/C 层笔记（内存表示）。"""

    path: Path
    level: str                     # processed / note
    title: str = ""
    form: str = ""
    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""

    @property
    def rel_path(self) -> str:
        return self.path.as_posix()

    @property
    def summary(self) -> str:
        return _as_text(self.frontmatter.get("ai_summary"))

    @property
    def manuscript(self) -> str:
        return _as_text(self.frontmatter.get("personal_summary"))

    @property
    def tags(self) -> list[str]:
        return list(self.frontmatter.get("tags") or [])

    @property
    def partitions(self) -> list[str]:
        return list(self.frontmatter.get("partitions") or [])

    @property
    def digested(self) -> bool:
        return bool(self.frontmatter.get("digested"))

    @property
    def personal_summary_empty(self) -> bool:
        return not self.manuscript.strip()


def read_note(path: Path) -> Note | None:
    """读取 md 笔记，解析 frontmatter。"""
    path = Path(path)
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return None
    fm, body = parse_frontmatter(text)
    level = str(fm.get("type") or "")
    if level == "processed":
        level = "processed"
    elif level == "note":
        level = "note"
    else:
        level = "note"
    return Note(
        path=path,
        level=level,
        title=str(fm.get("title") or path.stem),
        form=str(fm.get("form") or ""),
        frontmatter=fm,
        body=body,
    )


def write_note(path: Path, frontmatter: dict[str, Any], body: str) -> Path:
    """写入 md 笔记（父目录自动创建）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(frontmatter, body), encoding="utf-8")
    return path


def write_note_atomic(
    path: Path, frontmatter: dict[str, Any], body: str
) -> Path:
    """原子写入 md 笔记：先写同目录临时文件，再 `os.replace` 换上去。

    ## 为什么非原子写很危险

    `path.write_text(...)` 的行为是**先截断再写**。中间任何一次失败
    （断电、磁盘满、杀毒软件锁住文件、用户开着 Obsidian 同步）都会留下
    一个**空文件或半截文件** —— 而 A 层 md 是"唯一真相源"
    （`rebuild_items_from_inbox` 就靠它重建条目）。

    这类故障的症状极难定位：条目还在、数据库里 `raw_text` 还有内容、
    但打开原文是空的；或者 rebuild 之后内容变短了。**没有任何报错**。

    `os.replace` 在 Windows 上映射到 `MoveFileEx(MOVEFILE_REPLACE_EXISTING)`，
    是原子的：要么旧文件完整，要么新文件完整，不会出现中间态。

    临时文件放在**同目录**（不是系统 temp）：跨盘 rename 不是原子操作，
    会退化成复制+删除，就失去了意义。

    ## 性能：本函数**没有问题**，别再被"2 秒"带偏

    > 有一段时间注释里写着"慢在 rename、杀软挂钩了 rename"。
    > **那个结论是错的，已被实测推翻。** 留在这里当反面教材。

    2026-11-27 在 AI 助手执行沙箱里做的分层实测
    （**下表是"慢档"的快照**，写操作的耗时随时间在 1ms~4s 之间波动，
    见下面"间歇性"那一节 —— 不要把表里的数字当成常态）：

    | 操作 | TEMP | D 盘 |
    |---|---|---|
    | `open(r).read()` | **0.4 ms** | 2008 ms |
    | `os.stat` / `exists` / `listdir` | **0.1 ms** | — |
    | **任何写入**（10 字节 ~ 2 MB） | **2002~2011 ms**（T1 时刻） | ~2008 ms |

    三条结论：
    1. **只有"写"会慢，读/stat/listdir 始终正常**（TEMP 里 0.1~0.4 ms）。
       所以不可能是"整个盘慢"、"驱动退化"或"文件系统有问题"。
    2. **慢的时候与文件大小无关**（10 字节和 2 MB 一样）—— 磁盘性能问题
       必然随数据量增长，这个不随，所以是**按次**的拦截而不是吞吐问题。
    3. 用户自己终端实测：写 20 MB = **0.06 秒**。Procmon 抓 963846 个事件，
       **0 个慢操作** → **这 2 秒只存在于助手执行沙箱，用户机器上没有。**
       所以：**不需要优化，更不要建议用户重启或加杀软白名单**
       （历史教训：白卸过腾讯管家、白加过火绒白名单、白重启过，一次都没解决）。

    → 与 `os.replace` 这个选择**无关**（裸 `write_text` 同样会慢），
      所以不要为此改原子写策略。

    ### 「慢」是**间歇性**的，不是固定的 —— 同一个操作能差 4000 倍

    这是最容易被误判的一点。2026-11-27 同一天、同一台机器、同一份脚本：

    | 时刻 | 写 2000 字节 |
    |---|---|
    | T1 | **2005 ms** |
    | T2 | **1.3 ~ 2.8 ms**（连 2 MB 都只要 2.8 ms） |
    | T3 | **4026 ms**（连续 12 次全部 4 秒） |

    **差 1500~3000 倍，而且无法预测。** 读则始终 0.3~1.2 ms 不受影响。

    结论：**任何"固定 N 秒"的说法都是错的，包括上面那张表**
    —— 它只代表写下它的那一刻。

    **所以：本函数不需要任何优化。** 不要为了让它"变快"去换成 `copy2`
    或放弃原子写 —— 那会在用户机器上把真正的保护拆掉，去换一个
    用户本来就感受不到的"提升"。

    ### 别拿单次读数当定论（这是我踩过的坑，写下来防重犯）

    我最初测到「`write_text` 1.6ms + `os.replace` 2000ms」，就断定
    "慢在 rename、杀软挂钩了 rename"，还写进了本文件。**这个结论是错的。**

    错在哪：我只在 TEMP 里测，从没在 D 盘测过**读**。补测后：

    | | 写 2000 字节 | 读 2000 字节 |
    |---|---|---|
    | TEMP | 2007 ms | **0.4 ms** |
    | D 盘 | 2002 ms | **2002 ms** ← 读本身就要 2 秒 |

    所以"慢在 rename"站不住 —— 慢的是**这一侧的 IO 路径整体**，
    只是我那次恰好把耗时归到了 replace 这一步。

    **规矩**：要判断某一步慢不慢，必须在**同一时刻**测对照组
    （TEMP vs 目标盘、读 vs 写、本函数 vs 裸调用）。
    只测一条路径得出的因果结论，八成是错的。

    ### 更危险的一条：`shutil.copy2` 快 400 倍，但不许换

    实测 `写 tmp + copy2 到目标` 只要 **4.8 ms**（vs `os.replace` 2013 ms）。
    看到这个差距很容易动心，但 `copy2` **不是原子的**：实测写 3MB 的同时
    起读线程，能读到目标文件的中间态 38 次。

    而本函数的全部价值就是这个原子性（见上面的说明）。换成 copy2 等于
    拿"快 2 秒"换"断电/杀软锁文件时写坏 md"——那正是本项目踩过的坑。

    **结论：接受这个开销。** 一次采集链路写 2 次 md（占位 + 转写写回），
    慢档时约 4 秒、正常档约 4 毫秒 —— 无论哪档相对 3 分钟转写都可忽略。
    只有批量操作（救援脚本、reindex、backfill）才会放大成分钟级，
    那些场景该做的是**给进度提示**（"每条约需数秒，视磁盘状态"），
    不是换掉原子写。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = render_markdown(frontmatter, body)
    # 临时文件名带 pid，避免多线程/多进程同时写同一份时互相覆盖
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        # 失败时清掉临时文件，别在 vault 里留垃圾
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def sanitize_filename(name: str, max_len: int = 60) -> str:
    """文件名安全化：去掉非法字符，限制长度，折叠点号串。

    非法字符（含 `/` `\\` `:` `*` `?` `"` `<` `>` `|`）会被直接去掉，
    因此 `../../etc/passwd` 会退化成 `......etcpasswd`——路径穿越被阻断，
    但残留的点号串既难看也可能被某些工具误判为相对路径，这里一并折叠。
    """
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "", name or "").strip()
    name = re.sub(r"\s+", " ", name)
    # 折叠连续的点（保留单个点，如 "v1.2"）
    name = re.sub(r"\.{2,}", ".", name)
    name = name.strip(". ")
    if not name:
        name = "untitled"
    if len(name) > max_len:
        name = name[:max_len].rstrip()
    return name


def unique_path(directory: Path, stem: str, suffix: str = ".md") -> Path:
    """在目录内生成不冲突的文件名（追加 -2 / -3 …）。"""
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / f"{stem}{suffix}"
    if not candidate.exists():
        return candidate
    index = 2
    while True:
        candidate = directory / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def now_iso() -> str:
    """本地时间 ISO 格式（无时区标记，与文档示例一致）。"""
    return datetime.now().replace(microsecond=0).isoformat()


def slugify_tag(name: str) -> str:
    return normalize_tag(name)


# --------------------------------------------------------------------------
# 链接解析
# --------------------------------------------------------------------------

WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]")


def parse_wikilinks(text: str) -> list[str]:
    """从文本中提取 [[...]] 链接目标（不含 #anchor 与 |alias）。"""
    if not text:
        return []
    out: list[str] = []
    for raw in WIKILINK_RE.findall(text):
        target = raw.strip()
        if target:
            out.append(target)
    return out


def link_target_to_relpath(target: str, vault_path: Path, level_hint: str = "") -> str:
    """把 [[目标]] 解析成 vault 内相对路径（posix）。

    解析顺序（越靠前越精确）：
    1. 目标本身是 vault 内的相对路径 → 直接用；
    2. 按**文件名精确匹配**（用户写 [[03_Notes/xxx.md]]）；
    3. 按**文件名后缀匹配**（用户写 [[标题]]，文件叫 2026-11-01-标题.md）；
    4. 按 **frontmatter title 匹配**（最宽容，也最符合"用标题引用"的直觉）；
    5. 兜底：按层目录拼路径。

    第 3、4 步是必需的——工具生成的 B/C 层文件名带日期前缀
    （`2026-11-01-什么是第一性原理.md`），而用户手写引用时几乎总是写标题。
    """
    target = target.strip().replace("\\", "/")
    if target.endswith(".md"):
        candidate = vault_path / target
        if candidate.exists():
            return candidate.as_posix()

    stem = Path(target).stem

    # 2) 文件名精确匹配
    direct = vault_path / f"{stem}.md"
    if direct.exists():
        return direct.as_posix()

    # 3) 文件名后缀匹配（去掉日期前缀，如 2026-11-01-标题.md）
    #    必须以分隔符开头才匹配，避免 "笔记" 命中 "手写测试笔记" 这类误伤
    try:
        suffix_matches = [
            p
            for p in vault_path.rglob("*.md")
            if p.stem.endswith(f"-{stem}") or p.stem.endswith(f"_{stem}")
        ]
    except OSError:
        suffix_matches = []
    if suffix_matches:
        return _pick_best(suffix_matches, vault_path)

    # 4) frontmatter title 匹配
    try:
        title_matches = []
        for path in vault_path.rglob("*.md"):
            if path.stem == stem:
                title_matches.append(path)
                continue
            try:
                fm, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            if str(fm.get("title") or "").strip() == stem:
                title_matches.append(path)
    except OSError:
        title_matches = []
    if title_matches:
        return _pick_best(title_matches, vault_path)

    # 5) 兜底：按层目录拼路径
    if level_hint:
        return f"{level_hint}/{stem}.md"
    return f"{stem}.md"


def _pick_best(matches: list[Path], vault_path: Path) -> str:
    """多个候选时优先 B/C 层（排除 A 层与归档）。"""

    def _score(p: Path) -> tuple[int, str]:
        s = 0
        try:
            parts = p.relative_to(vault_path).parts
        except ValueError:
            parts = ()
        if parts and parts[0] in ("02_Processed", "03_Notes"):
            s -= 2
        if parts and parts[0] == "99_Archive":
            s += 5
        if parts and parts[0] == "01_Inbox":
            s += 3
        return (s, p.as_posix())

    return sorted(matches, key=_score)[0].as_posix()
