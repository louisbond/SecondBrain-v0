"""排版提示词服务（v48）。

**排版提示词 ≠ 解析模板**：

  · 解析模板（parse_templates）—— 加工区用，告诉 AI「按什么**结构**产出总结」。
  · 排版提示词（layout_prompts）—— 采集区用，告诉模型「把采集到的**原始文字**
    整理成什么样」：只整理格式与可读性，不做内容提炼。

两者数据表、作用场景、调用链都不同，所以单独一套。

v56 起：内置项什么都不做 —— 不调模型、不做规则清理。
v58 起改名为「无」，语义是「不排版」：不产生 layout_text（用户 2026-11-20 要求）。

用户自己加的排版提示词才走模型，且强制走本地 ollama（见 apply）。
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.db import get_db
from app.core.vault import now_iso

_logger = logging.getLogger(__name__)

# 内置的「无」：不排版（不产生 layout_text，id=0 是约定）
#
# v58（2026-11-20 用户实测要求）：「原始」这个名字会让人以为它会把原文
# 抄一遍当排版结果 —— 实际旧实现确实这么干了（layout_text 被写成 raw_text），
# 于是在审阅区同时出现「原文详情」和「排版结果」两个一模一样的框。
# 现在改名为「无」，语义就是「不排版」：不调模型、不写 layout_text。
BASIC_LAYOUT_NAME = "无"

BASIC_LAYOUT_BODY = ""  # 无 = 不做任何处理

# v60（2026-11-20 用户要求「有列表的排版改为排版模板，并加一个模板进该列表」）：
# 除内置「无」之外再给一个开箱可用的模板。id=-1 是约定值，builtin=True
# （不可改名/删除），但 apply 时会真的走本地模型排版 —— 与「无」的区别就在这里。
STRUCTURED_LAYOUT_ID = -1

STRUCTURED_LAYOUT_NAME = "结构化整理"

STRUCTURED_LAYOUT_BODY = (
    "把下面的原始文字整理成结构清晰的 Markdown 笔记，只做格式与可读性整理，"
    "不增删事实、不做内容提炼：\n"
    "1. 用一句话小标题概括这段内容；\n"
    "2. 按语义拆成若干段，每段前加简短的小标题（## 级别）；\n"
    "3. 保留原有的顺序、数字、专有名词和链接，不要改写结论；\n"
    "4. 删掉口语填充词、重复句、以及明显的语音识别错别字；\n"
    "5. 直接输出整理后的正文，不要解释你做了什么。"
)

# v61（2026-11-20 用户要求「自定义排版超时 300s→600s 或加规则排版秒级兜底」）：
# 两个都做 —— 超时放宽到 600s；再给一个**不需要模型**的「规则排版」，
# 纯本地规则整理（段落化、去多余空行、按句断行），秒级返回，
# 用户既可以在模板列表里主动选它，也可以把它当作模型排版慢时的替代。
RULE_LAYOUT_ID = -2

RULE_LAYOUT_NAME = "规则排版"

RULE_LAYOUT_BODY = (
    "（不需要模型，按固定规则整理）去掉多余空行与行尾空格，"
    "把过长的段落按句号/问号/感叹号拆成短段，保留全部原文内容。"
)

# v63（2026-11-20 用户要求「再加 2 档规则模板」）：在「规则排版」之外再给两档
# 纯规则模板 —— 全部不调模型、秒级返回，区别只在「怎么排」：
#   -3 要点清单 → 每句一条，适合语音转写那种没有段落感的口语稿，扫读快；
#   -4 分节整理 → 按自然段分节，首句短就提成小节标题，适合长文 / 访谈。
# 两档都遵守同一个底线：**不增删原文内容**，只调整分行与标题层级。
RULE_LIST_LAYOUT_ID = -3

RULE_LIST_LAYOUT_NAME = "要点清单"

RULE_LIST_LAYOUT_BODY = (
    "（不需要模型）把每句话拆成一条要点，去掉多余空行；"
    "原文一字不改，只在每条前面加「- 」。"
)

RULE_SECTION_LAYOUT_ID = -4

RULE_SECTION_LAYOUT_NAME = "分节整理"

RULE_SECTION_LAYOUT_BODY = (
    "（不需要模型）按自然段分节，首句较短时提成小节标题；"
    "原文一字不改，只调整分段与标题。"
)

#: 内置规则模板（有序）：(id, 名称, 说明)。list() 里按这个顺序紧跟「无」之后插入。
RULE_TEMPLATES: tuple[tuple[int, str, str], ...] = (
    (RULE_LAYOUT_ID, RULE_LAYOUT_NAME, RULE_LAYOUT_BODY),
    (RULE_LIST_LAYOUT_ID, RULE_LIST_LAYOUT_NAME, RULE_LIST_LAYOUT_BODY),
    (RULE_SECTION_LAYOUT_ID, RULE_SECTION_LAYOUT_NAME, RULE_SECTION_LAYOUT_BODY),
)

#: 所有内置规则模板 id（-2 / -3 / -4），apply 时按 id 选具体规则函数。
RULE_LAYOUT_IDS: tuple[int, ...] = tuple(t[0] for t in RULE_TEMPLATES)

#: 自定义排版等本地模型的最长时间（v61：300s → 600s）
LAYOUT_TIMEOUT = 600.0


class LayoutPromptService:
    """排版提示词的增删改查 + 应用排版。"""

    # ---------------- 列表 ----------------
    def list(self) -> list[dict[str, Any]]:
        """全部排版提示词（内置的「无」永远在第一位）。"""
        rows = self._db().query(
            "SELECT id, name, body, builtin, created_at FROM layout_prompts "
            "ORDER BY builtin DESC, id ASC"
        )
        out = [
            {
                "id": int(r[0]),
                "name": str(r[1]),
                "body": str(r[2] or ""),
                "builtin": bool(r[3]),
                "created_at": str(r[4] or ""),
            }
            for r in rows
        ]
        if not any(x["name"] == BASIC_LAYOUT_NAME for x in out):
            out.insert(
                0,
                {
                    "id": 0,
                    "name": BASIC_LAYOUT_NAME,
                    "body": BASIC_LAYOUT_BODY,
                    "builtin": True,
                    "created_at": "",
                },
            )
        # v62：不再提供「结构化整理」——本机 CPU 跑 9B 排版要几十秒到几分钟，
        # 用户明确要求「不让本地大模型参与排版，自定义规则排版即可」。
        # v61/v63：内置规则模板（-2 规则排版 / -3 要点清单 / -4 分节整理）
        # 全部不调模型、秒级返回，紧跟「无」之后按顺序插入。
        missing = [
            (rid, rname, rbody)
            for rid, rname, rbody in RULE_TEMPLATES
            if not any(str(x["id"]) == str(rid) for x in out)
        ]
        if missing:
            base = 1 if out and str(out[0].get("id")) == "0" else 0
            for offset, (rid, rname, rbody) in enumerate(missing):
                out.insert(
                    base + offset,
                    {
                        "id": rid,
                        "name": rname,
                        "body": rbody,
                        "builtin": True,
                        "created_at": "",
                    },
                )
        return out

    def get(self, prompt_id: int) -> dict[str, Any] | None:
        """按 id 取一条。id=0「无」、-2「规则排版」、-1「结构化整理」都是内置。"""
        if int(prompt_id) == 0:
            for x in self.list():
                if x["id"] == 0:
                    return x
            return None
        if int(prompt_id) in (STRUCTURED_LAYOUT_ID, *RULE_LAYOUT_IDS):
            for x in self.list():
                if int(x["id"]) == int(prompt_id):
                    return x
            return None
        rows = self._db().query(
            "SELECT id, name, body, builtin, created_at FROM layout_prompts WHERE id = ?",
            (int(prompt_id),),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "id": int(r[0]),
            "name": str(r[1]),
            "body": str(r[2] or ""),
            "builtin": bool(r[3]),
            "created_at": str(r[4] or ""),
        }

    def get_by_name(self, name: str) -> dict[str, Any] | None:
        for x in self.list():
            if x["name"] == name:
                return x
        return None

    # ---------------- 增删改 ----------------
    def create(self, name: str, body: str = "") -> dict[str, Any]:
        """新增一条排版提示词。名字唯一。"""
        nm = (name or "").strip()
        if not nm:
            raise ValueError("名字不能为空")
        if self.get_by_name(nm) is not None:
            raise ValueError(f"已经有叫「{nm}」的排版提示词了")
        now = now_iso()
        new_id = self._db().write(
            lambda conn: conn.execute(
                "INSERT INTO layout_prompts(name, body, builtin, created_at, updated_at) "
                "VALUES(?, ?, 0, ?, ?)",
                (nm, body or "", now, now),
            ).lastrowid
        )
        item = self.get(int(new_id or 0))
        return item or {"id": int(new_id or 0), "name": nm, "body": body or ""}

    def update(self, prompt_id: int, name: str | None = None, body: str | None = None) -> bool:
        """改一条排版提示词。内置的不可改。"""
        pid = int(prompt_id)
        if pid == 0:
            return False
        cur = self.get(pid)
        if cur is None or cur.get("builtin"):
            return False
        nm = name.strip() if name else cur["name"]
        bd = body if body is not None else cur["body"]
        self._db().write(
            lambda conn: conn.execute(
                "UPDATE layout_prompts SET name = ?, body = ?, updated_at = ? WHERE id = ?",
                (nm, bd, now_iso(), pid),
            )
        )
        return True

    def delete(self, prompt_id: int) -> bool:
        """删一条。内置的「无」不可删。"""
        pid = int(prompt_id)
        if pid == 0:
            return False
        cur = self.get(pid)
        if cur is None or cur.get("builtin"):
            return False
        self._db().write(
            lambda conn: conn.execute("DELETE FROM layout_prompts WHERE id = ?", (pid,))
        )
        return True

    # ---------------- 应用 ----------------
    def apply(
        self,
        text: str,
        prompt_id: int = 0,
        item_id: int | None = None,
    ) -> dict[str, Any]:
        """对一段文字应用排版（v56）。

        返回 `{ok, text, mode, prompt, stats}`：
          · mode='none' —— 内置「无」：不排版，不调模型；`item_id` 给了还会
            把该条目已有的 layout_text 清空（回到「没有排版结果」的状态）
          · mode='ai'   —— 自定义提示词：**强制本地 ollama**，失败明确报错、不回退 API

        `item_id` 给了的话，排版结果同时写回该条目的 layout_text。
        """
        from app.core.text_layout import diff_summary

        src = text or ""
        prompt = self.get(int(prompt_id)) if prompt_id is not None else None

        if prompt is None or (prompt.get("builtin") and int(prompt.get("id") or 0) >= 0):
            # 内置「无」：不排版。用户选了「无」就是在说「这条不要排版结果」，
            # 所以还要把之前可能排过的 layout_text 清掉 —— 否则审阅区会继续
            # 显示一份旧的排版稿，和「无」的语义自相矛盾。
            out = src
            mode = "none"
            used = {
                "id": 0,
                "name": BASIC_LAYOUT_NAME,
                "body": BASIC_LAYOUT_BODY,
                "builtin": True,
            }
            if item_id is not None:
                try:
                    self._db().write(
                        lambda conn: conn.execute(
                            "UPDATE items SET layout_text = NULL WHERE id = ?", (int(item_id),)
                        )
                    )
                except Exception:  # noqa: BLE001 - 清空失败不该让调用方报错
                    pass
        else:
            prompt_id_num = int(prompt.get("id") or 0)
            if prompt_id_num == RULE_LIST_LAYOUT_ID:
                # v63：要点清单 —— 每句一条
                out = self._rule_list(src)
                mode = "rule"
                used = prompt
            elif prompt_id_num == RULE_SECTION_LAYOUT_ID:
                # v63：分节整理 —— 按自然段分节、首句提成小节标题
                out = self._rule_sections(src)
                mode = "rule"
                used = prompt
            else:
                # -2 规则排版；以及旧的自定义提示词模板（v62 起一律按规则处理，
                # 模板 body 只作说明保留，不再调用本地大模型）。
                out = self._rule_layout(src)
                mode = "rule"
                used = prompt

        # 只有真的排过版（mode='ai' 或规则排版 'rule'）才写 layout_text。
        # 「无」在上面的分支里已经清空过，这里再写一遍就等于又把原文抄进去了。
        if item_id is not None and out and mode == "rule":
            persisted = True
            try:
                self._db().write(
                    lambda conn: conn.execute(
                        "UPDATE items SET layout_text = ? WHERE id = ?", (out, int(item_id))
                    )
                )
            except Exception as exc:  # noqa: BLE001
                # v58 / T1.11：原来 pass，接口还报 ok=True ——
                # 用户以为排版结果存了，实际没落库，刷新就没了。
                persisted = False
                _logger.error("排版结果写库失败（item=%s）：%s", item_id, exc, exc_info=True)

        return {
            "ok": True,
            "text": out,
            "mode": mode,
            # v58：调用方可据此判断结果是否真的持久化
            "persisted": persisted if item_id is not None and out and mode == "rule" else True,
            "prompt": {"id": used.get("id"), "name": used.get("name")},
            "stats": diff_summary(src, out),
        }

    # ---------------- 内部 ----------------
    @staticmethod
    def _rule_layout(text: str) -> str:
        """规则排版（v61）：不调模型，按固定规则整理格式。

        目标是把「一大坨」口语转写整理成可读的段落，但**一个字都不删改**：
        只做空白归一、按句断行、去掉空行扎堆。
        """
        import re

        src = (text or "").replace("\r\n", "\n").replace("\r", "\n")
        if not src.strip():
            return ""
        lines: list[str] = []
        for raw in src.split("\n"):
            line = raw.strip()
            if not line:
                # 连续空行压成一个
                if lines and lines[-1] != "":
                    lines.append("")
                continue
            # 过长的行按句末标点拆段（保留标点，不增删字符）
            while len(line) > 120:
                cut = -1
                for mark in ("。", "！", "？", "；", ".", "!", "?", ";"):
                    idx = line.rfind(mark, 0, 120)
                    if idx > 20:
                        cut = max(cut, idx + 1)
                if cut <= 0:
                    cut = 80
                lines.append(line[:cut].rstrip())
                line = line[cut:].strip()
                if not line:
                    break
            if line:
                lines.append(line)
        out = "\n".join(lines).strip()
        # 段落之间留一个空行，正文更透气
        out = re.sub(r"\n{2,}", "\n\n", out)
        return out

    @staticmethod
    def _rule_list(text: str) -> str:
        """要点清单（v63）：每句一条，原文一字不改，只加「- 」前缀。

        适合语音转写那种「一大段没有段落感」的稿子 —— 扫读时一眼一条。
        """
        import re

        src = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not src:
            return ""
        items: list[str] = []
        # 先按空行分段，段内的软换行拉直，再按句末标点拆句（标点保留在原句后）
        for para in re.split(r"\n\s*\n", src):
            flat = re.sub(r"\s*\n\s*", "", para).strip()
            if not flat:
                continue
            for piece in re.split(r"(?<=[。！？；!?;])", flat):
                piece = piece.strip()
                if piece:
                    items.append(f"- {piece}")
        return "\n".join(items)

    @staticmethod
    def _rule_sections(text: str) -> str:
        """分节整理（v63）：按自然段分节，首句短就提成小节标题。

        原文一字不改 —— 只把「首句」提到 `##` 标题位；首句太长或不像标题时
        用「## 第 N 节」兜底，正文原样跟随。
        """
        import re

        src = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not src:
            return ""
        paras = [p.strip() for p in re.split(r"\n\s*\n", src) if p.strip()]
        if len(paras) <= 1:
            # 只有一段：按句拆成多节，避免整块糊在一起
            flat = re.sub(r"\s*\n\s*", "", src)
            paras = [p.strip() for p in re.split(r"(?<=[。！？])", flat) if p.strip()]
        blocks: list[str] = []
        for idx, para in enumerate(paras, start=1):
            head = ""
            rest = para
            m = re.match(r"^([^。！？!?]{4,24}[。！？!?])([\s\S]*)$", para)
            if m:
                head = m.group(1).rstrip("。！？!?").strip()
                rest = m.group(2).strip()
            if head and rest:
                blocks.append(f"## {head}\n\n{rest}")
            else:
                blocks.append(f"## 第 {idx} 节\n\n{para}")
        return "\n\n".join(blocks)

    @staticmethod
    def _db():
        return get_db()


_service: LayoutPromptService | None = None


def get_layout_prompt_service() -> LayoutPromptService:
    global _service
    if _service is None:
        _service = LayoutPromptService()
    return _service
