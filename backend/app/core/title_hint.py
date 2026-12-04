"""从文件名 / 正文里推断一个**人能看懂**的标题（v70c）。

## 为什么需要这个

用户 2026-11-23 报：「文件采集完了，审阅中根本显示不出任务标题和内容」。

查库之后真相是：标题字段存的是 `3de65a1abd713232bf40d81caceccf94`
—— 32 位十六进制。原因不是程序"忘了取标题"，而是**源文件名本身就是哈希**：

  · 用户从浏览器/手机里保存的视频，很多平台默认命名就是内容哈希
    （`<hash>.mp4`），拖进来时 `file.name` 就是这个哈希；
  · 前端把 `file.name` 原样传给后端，后端 `title = stem` 忠实保存。

程序没错，但界面上「审阅区」一排哈希胶囊等于没有标题 —— 用户无从判断
哪条是哪条。所以这里做**展示层兜底**：标题像哈希时，从正文里摘一句当标题。

## 判定规则（宁可漏判，不可误改）

只把「纯哈希」当成待替换，用户自己起的名字一律不动：

  · 32 位十六进制（md5）           → `3de65a1abd...`
  · 40 位（sha1）/ 64 位（sha256） → 同理
  · 上面这些后面跟扩展名           → `3de65a....mp4`
  · 8 位以上的连续十六进制且无空格 → 常见于平台导出的短哈希

**不做**的事：不改数据库里的 title。原文标题是溯源信息，
改了就查不到原始文件名了；这里只供界面展示。
"""

from __future__ import annotations

import re

#: 纯哈希：整串只由十六进制字符组成（可有扩展名）。长度下限 8，
#: 上限不设 —— sha256 是 64 位，更长的一律按哈希处理。
_HEX_RE = re.compile(r"^[0-9a-fA-F]{8,}$")

#: **被截断的**哈希（`3de65a1a...` / `3de65a1a…`）：去掉尾部省略号后
#: 全是十六进制，长度下限降到 3（`ab…` 这类用户缩写不该被判成哈希）。
_TRUNC_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")

#: 正文里要跳过的行：音频/图片嵌入、标题行、标记行。
_SKIP_LINE_RE = re.compile(
    r"^\s*(?:!\[\[|!\[|<|#|>|\||-{3,}|```|~~~|\[\[)"  # 嵌入/标题/引用/表格/分隔/代码/双链
)

#: 转写尚未完成时正文里的占位句。**必须跳过** —— 否则哈希标题的条目
#: 会拿这句当标题，审阅区就出现一排「(等待本地视频转写)」胶囊
#: （v70d 实际发生：用户看到 4 个胶囊全是这句话，等于还是没标题）。
_PLACEHOLDER_RE = re.compile(r"^[（(【\[]*\s*等待本地视频转写\s*[）)】\]]*$")


def looks_like_hash(name: str) -> bool:
    """名字是否只是一个哈希（含 `<hash>.<ext>` 形式）。

    >>> looks_like_hash("3de65a1abd713232bf40d81caceccf94")
    True
    >>> looks_like_hash("3de65a1abd713232bf40d81caceccf94.mp4")
    True
    >>> looks_like_hash("如何做鸽子汤")
    False
    """
    stem = (name or "").strip()
    if not stem:
        return False
    # 去掉扩展名：只认最后一段，且扩展名不能长得像哈希（避免把
    # `abc12345.6789abcd` 这类整体是哈希的串误剥一半）
    if "." in stem:
        base, _, ext = stem.rpartition(".")
        if base and not _HEX_RE.match(ext):
            stem = base
    # 界面上被截断的哈希（`3de65a1a...` / `3de65a1a…`）也算哈希。
    #
    # v70ax：原来 `...` 会被当成扩展名剥掉，剩下 `3de65a1a` 只有 8 位，
    # 而 _HEX_RE 要求 8 位以上——刚好通过，所以能判对；
    # 但 `3de…`（只剩 3 位）就会判否，于是展示层把一个省略号哈希
    # 当成"用户起的好名字"原样返回。
    #
    # 判据：去掉尾部省略号后，剩下的**全是十六进制**且至少 3 位就算哈希。
    # 不再要求 ≥8 —— "被截断"本身就说明它曾经很长。
    # 下限 3 是为了不误伤 `ab…` 这种用户缩写。
    trunc = stem.rstrip(".…").rstrip()
    if trunc != stem and len(trunc) >= 3 and _TRUNC_HEX_RE.match(trunc):
        return True
    return bool(_HEX_RE.match(stem))


def _first_meaningful_line(text: str) -> str:
    """取正文里第一行有意义的文字。

    跳过：音频嵌入（`![[x.mp3]]`）、标题行（`# 原始内容：xxx`）、
    引用、表格、代码围栏、双链、空行。这些都是"壳"，不是内容。
    """
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if _SKIP_LINE_RE.match(line):
            continue
        # 转写占位句不是内容（v70d：曾导致审阅区一排「(等待本地视频转写)」）
        if _PLACEHOLDER_RE.match(line):
            continue
        # 纯标点/符号的行也跳过
        if not re.search(r"[\w\u4e00-\u9fff]", line):
            continue
        return line
    return ""


def title_hint(
    title: str,
    body: str = "",
    source_name: str = "",
    status: str = "",
    duration_ms: int | None = None,
) -> str:
    """给界面用的展示标题：能读就用原值，读不了就从正文摘一句。

    优先级：
      1. 原 title 不是哈希 → 原样返回（用户自己起的名字最准）
      2. source_name 不是哈希 → 用它（原始文件名比哈希有意义）
      3. 正文首句 → 截到 40 字
      4. 都不行 → 「（转写中 <区分符>）」，区分符按信息量挑：
         可读文件名 > 时长 > 哈希前 8 位

    :param title: 数据库里的 title
    :param body: 正文（md 内容或 raw_text）
    :param source_name: 原始文件名
    :param status: 条目状态（决定兜底措辞：转写中 / 采集失败 / 未命名）
    :param duration_ms: 媒体时长（转写中还没正文时的区分依据之一）
    """
    name = (title or "").strip()
    # 1) 原本就可读
    if name and not looks_like_hash(name):
        return name

    # 2) 原始文件名可读
    #
    # **不是哈希还不够**（v70ax）：`x.mp4` / `1.mp4` / `录屏.mp4` 这类
    # 过短的文件名会让标题变成 `x`，比正文首句还没信息量。
    # 所以要求去扩展名后至少 4 个字符 —— 低于这个长度宁可往后走正文首句。
    src = (source_name or "").strip()
    if src and not looks_like_hash(src):
        stem = src.rsplit(".", 1)[0] if "." in src else src
        if len(stem.strip()) >= 4:
            return stem.strip()[:60]

    # 3) 正文首句
    line = _first_meaningful_line(body)
    if line:
        # 去掉 markdown 强调符号，避免标题里出现 ** 之类的残渣
        clean = re.sub(r"[*_`~]{1,3}", "", line).strip()
        if clean:
            return clean[:40] + ("…" if len(clean) > 40 else "")

    # 4) 兜底
    #
    # 只剩哈希说明「文件名是哈希 + 正文还是占位」——
    # 这时显示完整哈希对用户毫无信息量，但**完全一样也不行**：
    # 4 条同名条目就分不清是哪条（v70d 实测：审阅区一排
    # 「(等待本地视频转写)」胶囊）。
    #
    # **不动 DB 的 title**：转写完有真实正文后，title_hint 会走第 3 步。
    #
    # v70g：措辞要跟随状态。以前一律叫「转写中」，导致**已经失败**的条目
    # 也显示"转写中"（用户看到「转写中 0000」以为还在跑，其实早失败了）。
    #
    # v70ax（用户 2026-11-27）：「只有第一个转写的有文件名」——
    # 实测 3 条同时转写时显示「转写中 aeca / 0219 / cf94」，
    # 每个都只有 4 位十六进制，用户完全分不清谁是谁、也不知道是什么内容。
    #
    # 现在按**信息量从高到低**挑一个区分符：
    #   ① source_name 可读 → 用它（"录屏2026-11-27.mp4" 一眼就知道是什么）
    #   ② 时长 → 「12:34 的视频」比 4 位哈希有用得多
    #   ③ 完整哈希前 8 位（不是后 4 位：后 4 位是内容哈希的尾部，
    #      在前缀上更容易撞；而且前 8 位与用户在资源管理器里看到的一致）
    if name:
        readable_src = ""
        src_name = (source_name or "").strip()
        if src_name:
            stem_src = src_name.rsplit(".", 1)[0] if "." in src_name else src_name
            # 只有**不是哈希**才有信息量；哈希文件名别再拿来用
            if stem_src.strip() and not looks_like_hash(stem_src):
                readable_src = stem_src.strip()[:40]

        label = "采集失败" if status in ("extract_failed", "ai_failed") else "转写中"

        tail = _discriminator(name, readable_src, duration_ms)
        return f"（{label} {tail}）"
    return "（未命名）"


def _discriminator(name: str, readable_src: str, duration_ms: int | None) -> str:
    """给"还没标题"的条目挑一个**能区分且有用**的标识。

    优先级见 `title_hint` 第 4 步的注释。三者都没有时退回哈希前 8 位。
    """
    # ① 可读的原始文件名最有用
    if readable_src:
        return readable_src

    # ② 时长：」12:34 的视频「比一串十六进制直观
    if duration_ms and duration_ms > 0:
        total = int(duration_ms) // 1000
        hh, rem = divmod(total, 3600)
        mm, ss = divmod(rem, 60)
        return f"{hh}:{mm:02d}:{ss:02d}" if hh else f"{mm}:{ss:02d}"

    # ③ 完整哈希前 8 位。
    #
    # 为什么是**前** 8 位而不是后 4 位：用户如果在资源管理器里看到
    # `3de65a1abd71...mp4`，前 8 位能对上；后 4 位对不上任何他看得见的东西。
    # 8 位也够区分 —— 内容哈希前 8 位撞车在实际库里几乎不可能。
    clean = name.replace(".", "").strip()
    return clean[:8] if len(clean) >= 8 else clean or "未命名"
