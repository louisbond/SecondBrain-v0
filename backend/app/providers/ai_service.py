"""AI 契约层：prompt 模板 + JSON 解析 + 重试。

对齐 v0.5.0 §6.2：
- Prompt 模板按内容类型自适应（short_video / article / long_course），
  模板存 `prompts/*.md` 可编辑；
- 期望 JSON：
  {"title_suggestion","summary","summary_type","tags","new_tags",
   "partitions","keywords","confidence"}
- 解析失败（JSON 破损/字段缺失）→ 自动重试 2 次（重试时附上错误说明）→ 仍失败落 ai_failed；
- new_tags 不自动入词表——核准页展示为"待定标签"，用户勾选确认才写入；
- LLM 输出中的任何字符串都不直接转换为库内笔记链接；keywords 仅作 embedding 辅助提示。
"""

from __future__ import annotations

import json
import random
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import get_config
from app.providers.ai_errors import classify, not_configured
from app.providers.ai_providers import ProviderError, get_router


def _sleep_backoff(attempt: int, *, rate_limited: bool = False) -> None:
    """重试前退避：2^attempt 秒 + 随机抖动（v58 / T2.7）。

    限流（429）端点等 3 倍。抖动避免多线程同时重试形成惊群。
    """
    delay = min(30.0, 2.0 ** attempt) + random.uniform(0, 1.0)
    if rate_limited:
        delay *= 3
    time.sleep(delay)

# 内容类型 → 摘要风格
SUMMARY_TYPE_BY_CONTENT: dict[str, str] = {
    "short_video": "bullets",
    "article": "structured",
    "long_course": "structured",
}

DEFAULT_PROMPT_TEMPLATE = """你是知识库助手。基于给定内容产出 JSON。

**只输出一个 JSON 对象，不要输出任何解释文字，不要用 markdown 代码块包裹。**

严格使用下面这组字段（类型必须一致）：

{{
  "title_suggestion": "不超过 30 字的中文标题",
  "summary": "摘要正文。bullets 风格：3-5 条要点，每条一行并以 '- ' 开头；structured 风格：按「核心观点：…」「论据：…」「我的启发：…」分段",
  "summary_type": "bullets 或 structured 之一",
  "tags": ["从给定标签词表中选的标签，最多 5 个；没有合适的就给空数组"],
  "new_tags": [{{"name": "词表外的新标签", "reason": "为什么词表里没有它"}}],
  "partitions": ["从给定分区词表中选的分区；没有就给空数组"],
  "new_partitions": [{{"name": "词表外的新分区", "reason": "为什么词表里没有它"}}],
  "keywords": ["3-6 个关键词"],
  "confidence": 0.85
}}

注意：
- summary 必须是**字符串**，不要嵌套对象或数组；
- tags / partitions 只能从下面给出的词表里选；
- 词表为空（或里面没有合适项）时，请至少给 1-3 个 new_tags，不要留空数组；
- 确实是词表外的新标签才放进 new_tags，并在 reason 里说明；
- 分区同理：词表里没有合适的分区时，放进 new_partitions（用户可在核准页勾选确认）。

内容类型：{content_type}
适用风格：{style_hint}

可用分区词表：{partitions_list}
可用标签词表：{tags_list}

内容：
{content}
"""

STYLE_HINTS = {
    "bullets": "短视频/图文 → summary_type=bullets（3-5 条要点 + 一句话总结）",
    "structured": "长文/课程 → summary_type=structured（核心观点 / 论据 / 我的启发 分区）",
}

# v61：归档建议专用精简提示词。
# 只做归类（标签/分区/关键词），不要求摘要——本地小模型生成摘要要 2-4 分钟，
# 而只给归类时输出只有几十个 token，实测从 ~250s 降到 ~40s。
QUICK_PROMPT_TEMPLATE = """你是知识库归档助手，只做归类，不要写摘要。

只输出一个 JSON 对象，不要任何解释文字，不要用 markdown 代码块包裹：

{{
  "tags": ["从标签词表里选的标签，最多 3 个；没有就空数组"],
  "new_tags": [{{"name": "词表外的新标签", "reason": "为什么词表里没有它"}}],
  "partitions": ["从分区词表里选的分区，最多 2 个；没有就空数组"],
  "new_partitions": [{{"name": "词表外的新分区", "reason": "为什么"}}],
  "keywords": ["3-6 个关键词"]
}}

规则：
- 词表里有的就直接选词表里的；词表为空或都不合适时，至少给 1-3 个 new_tags；
- 标题、专有名词、领域词优先。

可用分区词表：{partitions_list}
可用标签词表：{tags_list}

内容（节选，可能被截断）：
{content}
"""


# 解析结果的字数档位（用户可调）
MIN_CHARS_PRESETS: list[int] = [200, 500, 800, 1000, 1500, 2000, 3000, 5000]
DEFAULT_MIN_CHARS: int = 800

# 素材再短，摘要也不低于这个字数（低于 100 字基本没有信息量）
_MIN_SUMMARY_FLOOR: int = 100
# 摘要字数最多是素材的多少倍（超过就是模型在灌水）。
# 用 1.0 而不是 1.5：**摘要不该比原文长** —— 实测 AI 对 156 字素材给出 129 字
# 摘要（0.83 倍）是很自然的，1.5 倍会把目标抬到 234 字，白白触发重试。
_MAX_EXPANSION_RATIO: float = 1.0


def _effective_min_chars(wanted: int, source_len: int) -> int:
    """按素材实际长度收敛目标字数。

    素材只有几十字（比如抖音只抓到一句文案）时，要求 800 字摘要是不可能的 ——
    模型会反复重试，每次都差一点，最后超时失败（实测 73 字素材重试 3 次花了 5 分多钟）。
    所以目标字数取「用户要的」和「素材撑得住的」里较小的那个，但不低于 100 字。
    """
    try:
        want = int(wanted)
    except (TypeError, ValueError):
        want = DEFAULT_MIN_CHARS
    if want <= 0:
        want = DEFAULT_MIN_CHARS
    if source_len <= 0:
        return want
    capped = int(source_len * _MAX_EXPANSION_RATIO)
    if capped < _MIN_SUMMARY_FLOOR:
        capped = _MIN_SUMMARY_FLOOR
    return min(want, capped)


# ---------------------------------------------------------------- 本地模板排版
# 模板章节标题行：markdown 标题（#~######）或中文书名号式标题行（【xxx】）
_TEMPLATE_HEADING_RE = re.compile(r"^(#{1,6}\s+.+|【[^】]{1,40}】)\s*$")


def _split_template_sections(template_body: str) -> list[tuple[str, str]]:
    """把模板正文切成 [(章节标题, 该章的写作要求)]。

    只认两类标题行：`#` 开头的 markdown 标题、`【…】` 整行（一行可以
    连续多个【】）；标题之间的非标题行视为该章的「写作要求」。
    模板开头（第一章之前）的引言丢弃——本地排版用不上。
    没有任何可识别标题时返回 []（模板是散文式结构，无骨架可排）。
    标题**保留原文**（含 # 前缀），排版产物才能维持 markdown 层级。
    """
    sections: list[tuple[str, str]] = []
    cur_title: str | None = None
    cur_notes: list[str] = []
    for raw_line in (template_body or "").splitlines():
        line = raw_line.strip()
        titles = _heading_titles(line)
        if titles:
            for t in titles:
                if cur_title is not None:
                    sections.append((cur_title, "\n".join(cur_notes)))
                cur_title = t
                cur_notes = []
        elif cur_title is not None:
            cur_notes.append(line)
    if cur_title is not None:
        sections.append((cur_title, "\n".join(cur_notes)))
    return sections


def _heading_titles(line: str) -> list[str]:
    """从一行里取出标题；返回 [] 表示这不是标题行。

    - `# 标题`：一行一个（markdown）；
    - `【标题】`：一行可以连续多个（中文模板常见「【要点】【总结】」挤一行），
      但整行必须**只**由【】标题和空白构成——`【要点】要求：xxx` 不算标题，
      归入上一章的写作要求。
    """
    if not line:
        return []
    if line.startswith("#"):
        return [line] if _TEMPLATE_HEADING_RE.match(line) else []
    if not line.startswith("【"):
        return []
    if _TEMPLATE_HEADING_RE.match(line):
        return [line]
    if re.fullmatch(r"(?:\s*【[^】]{1,40}】)+", line):
        return re.findall(r"【[^】]{1,40}】", line)
    return []


def local_template_layout(template_body: str, text: str) -> dict[str, Any]:
    """无大模型的模板排版（/api/workbench/parse 的 mode=local）。

    背景：模板化解析的「排版」此前**完全由大模型执行**——模板正文只是
    拼进提示词的指令（见 _build_template_prompt），去掉大模型后模板就
    成了纯摆设。CPU-only / 未配 AI 的环境需要一条不依赖模型的路径。

    行为（诚实标注为机械排版，不是智能改写）：
    - 解析模板的章节标题骨架，把原文自然段**依序均分**进各章；
    - 模板里每章的写作要求以引用块（>）保留在章节内，方便用户照着补写；
    - 模板没有可识别章节 → 无骨架可排，原文原样返回（matched_by=local_raw）；
    - 不做字数校验、不改写、不摘要——那是大模型的活。

    返回结构与 analyze_with_template 同构：ok/content/chars/attempts/
    matched_by/template。产物**不落 ai_summary**（否则会污染「AI 参与率」
    口径），只返回前端展示。
    """
    body = (text or "").strip()
    base = {
        "ok": False,
        "content": "",
        "chars": 0,
        "attempts": 0,
        "error": "",
        "matched_by": "local",
        "template": None,
    }
    if not body:
        return {**base, "error": "没有可排版的内容"}

    sections = _split_template_sections(template_body)
    if not sections:
        # 散文式模板：无章节骨架，机械排版无从下手 → 原样返回
        return {
            **base,
            "ok": True,
            "content": body,
            "chars": len(body),
            "matched_by": "local_raw",
        }

    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    k = len(sections)
    n = len(paras)
    # 均分：前 (n % k) 章各多 1 段；一段都没有时各章留空
    counts = [n // k + (1 if i < n % k else 0) for i in range(k)]

    out_lines: list[str] = []
    idx = 0
    for (title, notes), cnt in zip(sections, counts, strict=True):
        out_lines.append(title)
        out_lines.append("")
        if notes:
            for note_line in notes.splitlines():
                if note_line.strip():
                    out_lines.append(f"> {note_line.strip()}")
            out_lines.append("")
        chunk = paras[idx : idx + cnt]
        idx += cnt
        out_lines.extend(chunk)
        if chunk:
            out_lines.append("")

    content = "\n".join(out_lines).rstrip() + "\n"
    return {
        **base,
        "ok": True,
        "content": content,
        "chars": len(content),
        "matched_by": "local_layout",
    }


@dataclass
class AIResult:
    """一次 AI 调用的结构化结果。"""

    ok: bool
    title_suggestion: str = ""
    summary: str = ""
    summary_type: str = "bullets"
    tags: list[str] = field(default_factory=list)
    new_tags: list[dict[str, str]] = field(default_factory=list)
    new_partitions: list[dict[str, str]] = field(default_factory=list)
    partitions: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    confidence: float = 0.0
    error: str | None = None
    # v57：错误分类（中文用户文案 + 原始错误分开存，界面折叠展示原始错误）
    error_code: str = ""
    error_raw: str = ""
    attempts: int = 0
    provider: str = ""
    raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "title_suggestion": self.title_suggestion,
            "summary": self.summary,
            "summary_type": self.summary_type,
            "tags": self.tags,
            "new_tags": self.new_tags,
            "new_partitions": self.new_partitions,
            "partitions": self.partitions,
            "keywords": self.keywords,
            "confidence": self.confidence,
            "error": self.error,
            "error_code": self.error_code,
            "error_raw": self.error_raw,
            "attempts": self.attempts,
            "provider": self.provider,
        }


def detect_content_type(text: str, title: str = "") -> str:
    """内容类型判定（影响摘要风格）。"""
    length = len(text or "")
    if length < 1200:
        return "short_video"
    if length < 8000:
        return "article"
    return "long_course"


def load_prompt_template() -> str:
    """从 prompts/ 目录读取模板（不存在则用内置默认）。"""
    cfg = get_config()
    path = cfg.prompts_dir / "extract.txt"
    try:
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    return DEFAULT_PROMPT_TEMPLATE


def save_prompt_template(text: str) -> Path:
    """保存 prompt 模板（模板可编辑，§6.2）。"""
    cfg = get_config()
    cfg.prompts_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.prompts_dir / "extract.txt"
    path.write_text(text, encoding="utf-8")
    return path


def _extract_json_block(raw: str) -> dict[str, Any] | None:
    """从模型输出中提取 JSON 对象。

    模型常在 JSON 前后带解释文字或 ```json 包裹，这里做多级提取。
    """
    if not raw:
        return None
    text = raw.strip()

    # 1) ```json ... ``` 包裹
    fence = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()

    # 2) 直接解析
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 3) 提取最外层大括号块
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = text[start : i + 1]
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    break
    return None


def _coerce_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            if isinstance(item, str):
                if item.strip():
                    out.append(item.strip())
            elif isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                if name:
                    out.append(name)
        return out
    return []


def _coerce_new_tags(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                out.append({"name": name, "reason": str(item.get("reason") or "")})
        elif isinstance(item, str) and item.strip():
            out.append({"name": item.strip(), "reason": ""})
    return out


# 只有 summary 是**真正必需**的——没有摘要这条 AI 结果就没意义。
#
# tags / partitions 不是必需的：模型可能只给摘要不给分类（尤其是
# workbuddy/ark 这类链，见过「缺少必需字段：partitions」把整条任务打失败）。
# 分类是**辅助信息**：用户在加工区可以自己勾选分区和标签，
# 缺了就当"没建议"，不该让整条任务失败。
#
# 坑：早先 REQUIRED_FIELDS = ("summary", "tags", "partitions")，
# 模型少给一个键 → 整条 ai_failed → 采集任务卡在失败态。
REQUIRED_FIELDS = ("summary",)
# 缺失时补空值而不是报错
OPTIONAL_FIELDS = ("tags", "partitions", "new_tags", "new_partitions", "keywords")

# 模型偶尔把 summary 返回成嵌套对象（如 {"bullets": [...], "one_liner": "..."}），
# 甚至把要点直接放在顶层。这些都要规整成**文本**，否则 str(dict) 的 Python repr
# 会被写进 B 层 md（真相源）。
_SUMMARY_LIST_KEYS = ("bullets", "points", "items", "要点", "关键点")
_SUMMARY_LINE_KEYS = ("one_liner", "oneline", "one_line", "一句话总结", "一句话")


def _normalize_summary(value: Any) -> str:
    """把各种形状的 summary 规整成 markdown 文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        lines = [str(v).strip() for v in value if str(v).strip()]
        return "\n".join(
            ln if ln.startswith(("-", "*", "#")) else f"- {ln}" for ln in lines
        )
    if isinstance(value, dict):
        parts: list[str] = []
        for key in _SUMMARY_LIST_KEYS:
            items = value.get(key)
            if isinstance(items, list):
                parts.extend(f"- {str(it).strip()}" for it in items if str(it).strip())
                break
        for key in _SUMMARY_LINE_KEYS:
            line = value.get(key)
            if line:
                parts.append(f"一句话总结：{str(line).strip()}")
                break
        if not parts:
            # 兜底：把其它键值按 "键：值" 渲染
            for k, v in value.items():
                if isinstance(v, str) and v.strip():
                    parts.append(f"{k}：{v.strip()}")
                elif isinstance(v, list):
                    parts.extend(f"- {str(x).strip()}" for x in v if str(x).strip())
        return "\n".join(parts)
    return str(value).strip()


def _extract_summary(payload: dict[str, Any]) -> str:
    """从 payload 里取摘要文本（容忍顶层 bullets / one_liner 的写法）。"""
    if "summary" in payload:
        return _normalize_summary(payload.get("summary"))
    for key in _SUMMARY_LIST_KEYS + _SUMMARY_LINE_KEYS:
        if key in payload:
            return _normalize_summary({key: payload.get(key)})
    return ""


def parse_ai_payload(raw: str, expected_type: str) -> tuple[AIResult | None, str | None]:
    """解析模型输出。返回 (结果, 错误说明)。"""
    payload = _extract_json_block(raw)
    if payload is None:
        return None, "输出不是合法 JSON"

    # summary 可能被模型写成对象/数组，甚至直接给顶层 bullets/one_liner
    summary = _extract_summary(payload)
    if not summary:
        return None, "summary 字段为空"

    payload = dict(payload)
    payload["summary"] = summary
    missing = [f for f in REQUIRED_FIELDS if f not in payload]
    if missing:
        return None, f"缺少必需字段：{', '.join(missing)}"

    # 可选字段缺失 → 补空值（"没建议" ≠ "失败"）
    for f in OPTIONAL_FIELDS:
        payload.setdefault(f, [])

    result = AIResult(
        ok=True,
        title_suggestion=str(payload.get("title_suggestion") or "").strip(),
        summary=summary,
        summary_type=str(payload.get("summary_type") or expected_type).strip(),
        tags=_coerce_list(payload.get("tags")),
        new_tags=_coerce_new_tags(payload.get("new_tags")),
        new_partitions=_coerce_new_tags(payload.get("new_partitions")),
        partitions=_coerce_list(payload.get("partitions")),
        keywords=_coerce_list(payload.get("keywords")),
        confidence=_coerce_confidence(payload.get("confidence")),
        raw=raw,
    )
    if result.summary_type not in ("bullets", "structured"):
        result.summary_type = expected_type
    return result, None


def _coerce_confidence(value: Any) -> float:
    try:
        conf = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, conf))


class AIService:
    """AI 契约服务。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self.router = get_router()
        self._router_fallback_hook = False

    # -- 进度上报（v71x）--------------------------------------------------
    @contextmanager
    def _with_activity(
        self, label: str, kind: str = "extract", est_chars: int = 0
    ):
        """在一次 AI 调用外包一层进度登记。

        用户 2026-11-30：「只有创作走 API，其余走本地 ollama，**时间长点
        没关系（但得让人看到进度）**」。

        本机实测：35 token 要 19.5 秒，3000 字素材的打标签要 90-160 秒。
        没有进度，用户看到的就是"点了没反应然后超时"。

        ## 为什么放在 service 层而不是各路由

        调 AI 的地方有：标签建议、归档建议、智能检索、报表、排版、总结。
        逐个路由加 `ai_activity.start/finish` 必然漏（本项目"加在分支上
        只加一条"已经栽过三次）。包在这里，所有调用点自动都有。

        ## 只对本地链路登记

        云端 API 通常几秒返回，弹一条"AI 处理中"反而闪得眼花。
        所以只有 provider 是 ollama 才登记 —— 与用户的措辞一致
        （"其余走本地 ollama，时间长点没关系"）。
        """
        local = self._provider(kind) == "ollama"
        if not local:
            yield
            return

        from app.core import ai_activity

        # ETA：本机 CPU 约 4.5 tok/s，中文 1 字 ≈ 1.5 token，加上 prompt 处理
        out_tokens = max(60, int(est_chars * 1.5)) if est_chars else 120
        est_s = out_tokens / 4.5 + 8
        ai_activity.start(label, stage="本地模型推理中", est_s=est_s)
        try:
            yield
        finally:
            ai_activity.finish()

    # -- 词表 -------------------------------------------------------------
    def _load_vocab(self) -> tuple[list[str], list[str]]:
        """读取受控词表（分区 + 标签），注入 prompt。

        分区给 **path**（"成长树/思维逻辑"）而不是 name——
        分区是树，name 在不同父级下可能重复，path 才唯一，
        且前端按 path 存（选父分区即含子树）。
        """
        from app.core.db import get_db

        db = get_db()
        partitions = [
            str(r["path"] or r["name"])
            for r in db.query(
                "SELECT name, path FROM partitions ORDER BY level, path"
            )
        ]
        tags = [str(r["name"]) for r in db.query("SELECT name FROM tags ORDER BY name")]
        return partitions, tags

    def _provider_cfg(self, kind: str = ""):
        """某条链生效 provider 的配置段。

        v73：默认两条链都走 API（用户 2026-12-03 确认豆包档案可用），
        在提取链写 `provider_extract = "ollama"` 可切回本地。
        provider 的唯一真相源是 `resolve_chain_provider()`，这里只按它的
        结果选配置段 —— 与 `_provider()` / `_model()` 三处必须同步。
        """
        cfg = get_config()
        return (
            cfg.ai.ollama
            if self._provider(kind or "create") == "ollama"
            else cfg.ai.openai_compat
        )

    def _provider(self, kind: str) -> str:
        """这条链用哪个 provider —— 委托到唯一真相源。

        三处（provider_cfg / provider / model）必须同步，否则会出现
        "拿本地模型名请求云端 API → 404"这类难查故障。
        """
        from app.core.config import resolve_chain_provider

        return resolve_chain_provider(self.cfg, kind)

    def _think(self, kind: str) -> bool | None:
        """思考开关：跟随该链 provider 的配置段，设置页/就地控件可调。

        只对 ollama 端点真正生效（provider 层对 OpenAI 端点自动忽略 ——
        API 模型的思考由模型名决定，如 qwen3.8-flash 自带 reasoning_content）。
        现调现读 —— 设置保存走 store.reload()，这里拿到的总是最新值。
        """
        try:
            o = self._provider_cfg(kind)
            return bool(o.think_create if kind == "create" else o.think_extract)
        except Exception:  # noqa: BLE001 - 配置读失败按默认兜底
            return kind == "create"

    def _effort(self, kind: str) -> str | None:
        """思考强度（v46）：off/low/medium/high/xhigh/max。

        读取顺序：分链 `effort_<kind>` → 全局 `ai.reasoning_effort` → None。
        ollama 端点在 provider 层映射成 think 布尔（低/关），API 端点直接
        作为 `reasoning_effort` 传下去。
        返回 None 表示「不指定」—— 让端点用它自己的默认，避免给不认这个字段
        的端点塞参数导致 400。
        """
        try:
            o = self._provider_cfg(kind)
            per = str(
                (o.effort_create if kind == "create" else o.effort_extract) or ""
            ).strip()
            val = per or str(getattr(self.cfg.ai, "reasoning_effort", "") or "").strip()
            return val or None
        except Exception:  # noqa: BLE001
            return None

    def _model(self, kind: str) -> str | None:
        """分链路模型 —— **必须和 `_provider()` 成对**（v73）。

        v71v 踩过的坑：只改 provider 不改 model，会拿本地模型名
        `qwen3.5-9b` 去请求云端 API → 404，报错只说"模型不存在"，
        看起来像 API 密钥配错了。反过来同理。

        现在按该链**实际生效的 provider** 取模型：API 链从接口档案取，
        ollama 链取 `ai.ollama.model_extract`（这个字面量有测试守着）。
        """
        try:
            if self._provider(kind) == "ollama":
                o = get_config().ai.ollama
                return str(o.model_extract or "").strip() or None
            from app.core.ai_profiles import provider_settings

            return str(provider_settings()["model"] or "").strip() or None
        except Exception:  # noqa: BLE001
            return None

    def _budget(self, kind: str) -> int | None:
        """这条链单次生成的 token 预算（v71k）。

        **为什么必须按链区分**：本地 ollama 同时承载短输出与长输出两类任务。
        · 短输出（打标签 / 检索词 / 周报叙述）：一个几百字的 JSON，
          实测出 40~250 token 就够。不设上限时模型会一路自问自答
          （3600 字素材实测 90~160 秒），而前端普通 POST 只有 30 秒超时 ——
          用户看到的就是"本地模型异常 / 一直转圈"。
        · 长输出（AI 摘要）：800 字摘要约 1200 token，压到 512 会被拦腰截断。

        所以这里只返回**短任务**的预算；要长输出的调用点自己传预算或不传。
        返回 None 表示不限制（让端点自己决定）。
        """
        try:
            o = self._provider_cfg(kind)
            val = int(getattr(o, "num_predict_extract", 0) or 0)
            return val if val > 0 else None
        except Exception:  # noqa: BLE001
            return None

    def complete_text(
        self,
        instruction: str,
        text: str,
        kind: str = "extract",
        timeout: float | None = None,
        provider_override: str | None = None,
        model_override: str | None = None,
    ) -> str:
        """按一段指令处理文本，返回处理结果（v48：排版提示词走这条）。

        与 `analyze` / `analyze_with_template` 的区别：那两个要**结构化产出**
        （分区、标签、摘要），这个只要**一段处理后的文字**。

        走哪条链由 kind 决定：排版是提取链的活（快、省），用 'extract'。

        v56：`provider_override` / `model_override` 让调用方强制指定端点，
        用于「排版必须走本地 ollama、不许回退 API」—— 普通调用不传，行为不变。
        """
        body = (text or "").strip()
        if not body:
            return ""
        prompt = f"{instruction}\n\n【原文】\n{body}"
        return self.router.complete(
            prompt,
            timeout=timeout,
            think=self._think(kind) if provider_override is None else None,
            effort=self._effort(kind) if provider_override is None else None,
            model=model_override if model_override is not None else self._model(kind),
            provider=provider_override if provider_override is not None else self._provider(kind),
            # v71k：完整正文输入 + 只要一段处理后的文字 → 必须给足预算，
            # 否则原文被改写一半就断（排版稿截断比慢更糟）。
            max_tokens=None,
        )

    def estimate_create_seconds(self, min_chars: int, kind: str = "create") -> int:
        """估一次创作要多久（顶栏进度条的 ETA 用）。

        经验公式（纯 CPU）：Qwen3.5-9B Q4 约 4.5 tok/s；中文 1 字 ≈ 1.5 token；
        开思考时模型还要多产出约 2 倍目标字数的思考 token。
        实测校准：800 字开思考约 13 分钟，500 字关闭思考约 3 分钟。
        """
        chars = max(200, int(min_chars or 800))
        out_tokens = chars * 1.5
        api = (self._provider(kind) or "ollama") != "ollama"
        if api:
            # 云端 API 生成速度比本机 CPU 快一个量级（约 30–60 tok/s），
            # 用本地公式会给出 13 分钟这种离谱的 ETA。
            return int(out_tokens / 30 + 10)
        think_tokens = out_tokens * 2.0 if self._think(kind) else 0
        return int((out_tokens + think_tokens) / 4.5 + 15)

    # -- 快速归档建议（v61） ---------------------------------------------
    def analyze_quick(self, text: str, title: str = "", max_chars: int = 3000) -> AIResult:
        """只做标签/分区/关键词建议，不生成摘要。

        走 extract 链（本机 ollama），输出量小、耗时远低于 analyze()。
        调用方拿到的是同一个 AIResult，tags/new_tags/partitions 语义一致。
        """
        partitions, tags = self._load_vocab()
        src = (text or "").strip()
        if title:
            src = f"标题：{title}\n\n{src}"
        prompt = QUICK_PROMPT_TEMPLATE.format(
            partitions_list="、".join(partitions) if partitions else "（空，请给 new_partitions）",
            tags_list="、".join(tags) if tags else "（空，请给 new_tags）",
            content=src[:max_chars],
        )
        try:
            # v71x：包进度 —— 本地打标签实测 90-160 秒，没进度等于"点了没反应"
            with self._with_activity("生成标签建议", "extract", len(src[:max_chars])):
                raw = self.router.complete(
                    prompt,
                    think=False,
                    model=self._model("extract"),
                    provider=self._provider("extract"),
                    # v71k：打标签只要一个短 JSON，显式压住生成长度。
                    # 不压时 ollama 会让模型一路写下去，实测 3600 字素材 90~160 秒，
                    # 而前端普通 POST 只有 30 秒超时 —— 那正是"本地模型异常"的真相。
                    max_tokens=self._budget("extract"),
                )
        except ProviderError as exc:
            info = classify(exc)
            return AIResult(
                ok=False,
                error=info["message"],
                error_code=info["code"],
                error_raw=info["raw"],
                provider=self.router.current_name,
            )
        except Exception as exc:  # noqa: BLE001
            info = classify(exc)
            return AIResult(
                ok=False,
                error=info["message"],
                error_code=info["code"],
                error_raw=info["raw"],
                provider=self.router.current_name,
            )
        payload = _extract_json_block(raw)
        if payload is None:
            info = classify("输出不是合法 JSON")
            return AIResult(
                ok=False,
                error=info["message"],
                error_code=info["code"],
                error_raw=raw,
                provider=self.router.current_name,
            )
        result = AIResult(
            ok=True,
            tags=_coerce_list(payload.get("tags")),
            new_tags=_coerce_new_tags(payload.get("new_tags")),
            new_partitions=_coerce_new_tags(payload.get("new_partitions")),
            partitions=_coerce_list(payload.get("partitions")),
            keywords=_coerce_list(payload.get("keywords")),
            raw=raw,
            provider=self.router.current_name,
        )
        self._enforce_vocab(result, partitions, tags)
        return result

    # -- 主流程 -----------------------------------------------------------
    def analyze(
        self,
        text: str,
        title: str = "",
        content_type: str | None = None,
        max_attempts: int = 3,
    ) -> AIResult:
        """执行 AI 契约调用（失败自动重试 2 次）。"""
        ctype = content_type or detect_content_type(text, title)
        expected_type = SUMMARY_TYPE_BY_CONTENT.get(ctype, "bullets")
        template = load_prompt_template()
        partitions, tags = self._load_vocab()

        # v71x：本地链路要能看到进度（用户：「时间长点没关系，但得让人
        # 看到进度」）。用显式 start/finish 而不是 with —— 循环里有多处
        # return，with 会在第一次 return 就结束计时，重试阶段就没进度了。
        _act = self._provider("extract") == "ollama"
        if _act:
            from app.core import ai_activity

            _est = max(60, int(len(text) * 1.5)) / 4.5 + 10
            ai_activity.start("AI 总结", stage="本地模型推理中", est_s=_est)
        try:
            return self._analyze_loop(
                text, template, ctype, expected_type, partitions, tags,
                max_attempts,
            )
        finally:
            if _act:
                ai_activity.finish()

    def _analyze_loop(
        self,
        text: str,
        template: str,
        ctype: str,
        expected_type: str,
        partitions: list[str],
        tags: list[str],
        max_attempts: int,
    ) -> AIResult:
        last_error = ""
        raw = ""
        for attempt in range(1, max_attempts + 1):
            prompt = self._build_prompt(
                template, text, ctype, expected_type, partitions, tags, last_error
            )
            try:
                # 提取链路（链接/音视频/标签）：关思考，省 2/3 时间。
                # max_tokens **不给**（v71k）：这里要产出完整摘要，
                # 800 字摘要约 1200 token，压到 512 会被拦腰截断。
                raw = self.router.complete(
                    prompt,
                    think=self._think("extract"),
                    effort=self._effort("extract"),
                    model=self._model("extract"),
                    provider=self._provider("extract"),
                    max_tokens=None,
                )
            except ProviderError as exc:
                last_error = f"Provider 调用失败：{exc}"
                # v58 / T2.7：原来立即 continue 重试 —— 对 429 限流端点
                # 会连打 3 次，越限流越打。加指数退避 + 抖动。
                if attempt < max_attempts:
                    _sleep_backoff(attempt, rate_limited=bool(getattr(exc, "rate_limited", False)))
                continue
            except Exception as exc:  # noqa: BLE001
                last_error = f"未知错误：{exc}"
                if attempt < max_attempts:
                    _sleep_backoff(attempt)
                continue

            result, error = parse_ai_payload(raw, expected_type)
            if result is not None:
                result.attempts = attempt
                result.provider = self.router.current_name
                # 契约校验：tags/partitions 必须在受控词表内（AI 只能选词表内的值）
                self._enforce_vocab(result, partitions, tags)
                return result

            last_error = error or "解析失败"
            if attempt < max_attempts:
                # 重试时附上错误说明（§6.2）
                continue

        info = classify(last_error)
        return AIResult(
            ok=False,
            error=info["message"],
            error_code=info["code"],
            error_raw=info["raw"],
            attempts=max_attempts,
            provider=self.router.current_name,
            raw=raw,
        )

    def _build_prompt(
        self,
        template: str,
        text: str,
        content_type: str,
        expected_type: str,
        partitions: list[str],
        tags: list[str],
        error_hint: str,
    ) -> str:
        # 内容过长时截断（保留头部与尾部，中间摘要）
        body = text or ""
        max_chars = 12000
        if len(body) > max_chars:
            head = body[: int(max_chars * 0.7)]
            tail = body[-int(max_chars * 0.2) :]
            body = f"{head}\n\n……（中间内容已截断）……\n\n{tail}"

        prompt = template.format(
            content_type=content_type,
            style_hint=STYLE_HINTS.get(expected_type, STYLE_HINTS["bullets"]),
            partitions_list="、".join(partitions) if partitions else "（暂无，请全部放入 new_partitions）",
            tags_list="、".join(tags) if tags else "（暂无，请全部放入 new_tags）",
            content=body,
        )
        if error_hint:
            prompt += (
                f"\n\n【上一次输出解析失败：{error_hint}】"
                "\n请严格只输出一个合法 JSON 对象，不要包含任何解释文字或 markdown 代码块。"
            )
        return prompt

    # -- 模板化解析（工作区）------------------------------------------------
    def analyze_with_template(
        self,
        text: str,
        template_id: int | None = None,
        min_chars: int = DEFAULT_MIN_CHARS,
        max_attempts: int = 3,
        long_timeout: float = 1800.0,
    ) -> dict[str, Any]:
        """按模板生成解析结果。

        - 未指定模板时先让 AI **自动匹配**最合适的模板；
        - 生成结果强制校验 **不少于 min_chars 字**，不足则带着"不足多少字"的提示
          **重新生成**（最多 max_attempts 次）。

        返回 dict：ok / template / content / chars / attempts / error / matched_by
        """
        from app.services.template_service import get_template_service

        text = (text or "").strip()
        if not text:
            return {
                "ok": False,
                "error": "没有可解析的内容",
                "attempts": 0,
                "chars": 0,
                "content": "",
                "template": None,
            }

        # v57：创作链只走外接 API。没配接口就直接告诉用户去配 ——
        # 不要先跑模板匹配，更不要静默降级到本地模型（用户明确不要本地写作）。
        from app.core.ai_profiles import provider_settings

        ps = provider_settings()
        if not ps.get("configured") or not str(ps.get("model") or "").strip():
            info = not_configured()
            return {
                "ok": False,
                "error": info["message"],
                "error_code": info["code"],
                "error_raw": "",
                "attempts": 0,
                "chars": 0,
                "content": "",
                "template": None,
            }

        tpl_svc = get_template_service()
        templates = tpl_svc.list()
        if not templates:
            tpl_svc.seed_defaults()
            templates = tpl_svc.list()

        chosen: dict[str, Any] | None = None
        matched_by = "manual"
        if template_id:
            chosen = tpl_svc.get(int(template_id))
            if chosen is None:
                return {
                    "ok": False,
                    "error": f"模板不存在（id={template_id}）",
                    "attempts": 0,
                    "chars": 0,
                    "content": "",
                    "template": None,
                }
        else:
            # AI 自动匹配模板
            match = self._match_template(text, templates)
            if not match.get("ok"):
                return {
                    "ok": False,
                    "error": match.get("error") or "模板匹配失败",
                    "attempts": match.get("attempts", 0),
                    "chars": 0,
                    "content": "",
                    "template": None,
                }
            chosen = match["template"]
            matched_by = "ai"

        assert chosen is not None

        # **目标字数要按素材实际长度自适应**。
        #
        # 以前直接用前端传来的 min_chars（默认 800）。但素材可能只有几十字
        # （比如抖音只抓到一句文案）—— AI 根本写不出 800 字，于是**重试 3 次**，
        # 每次约 110 秒（开思考的 API 模型），总共 5 分多钟，最后还是失败。
        # 用户看到的就是「AI 总结反反复复」。
        #
        # 规则：目标字数不超过素材长度的 1.5 倍，且不低于 120 字。
        #   · 73 字素材 → 目标 120 字 → 一次就能生成
        #   · 3000 字口播稿 → 目标仍是用户要的 800 字（不受影响）
        effective_min = _effective_min_chars(min_chars, len(text))
        # 目标字数被下调过（比如素材只有 73 字，却要 800 字摘要）——
        # 把实际值回给前端，让它告诉用户「已按素材长度下调」，
        # 而不是让用户对着 800 字的要求干等。
        adjusted = effective_min < min_chars

        # **短素材最多只重试一轮**。
        # 目标已经下调到素材撑得住的量了，再重试也写不出更多字 ——
        # 实测短素材的 AI 输出稳定在 95–170 字区间，
        # 反复重试只是白等（一次约 110 秒）。留一次容错就够了。
        attempts_limit = max_attempts if not adjusted else min(max_attempts, 2)

        # 接受下限在进入循环前算好：以前放在循环体里，
        # 每次尝试都抛 ProviderError 时循环直接结束，
        # 末尾拼错误信息引用 accept_min → UnboundLocalError（500）。
        lenient = adjusted or len(text) < effective_min * 3
        accept_min = int(effective_min * 0.6) if lenient else effective_min

        last_error = ""
        raw = ""
        # v57：最后一次尝试是**接口调用失败**时的原始错误（用于错误分类）。
        # 字数不足不是接口故障，不能用「连不上接口」的中文提示误导用户。
        fatal = ""
        for attempt in range(1, attempts_limit + 1):
            prompt = self._build_template_prompt(
                chosen["body"],
                text,
                effective_min,
                last_error,
            )
            try:
                # 创作链路（模板化生成）：保留思考，质量优先。
                # v57：**不许降级到本地 ollama** —— 用户要的是外接 API 的写作质量，
                # 悄悄换成 9B 本地模型生成的内容更糟，不如直接报错让用户修配置。
                raw = self.router.complete(
                    prompt,
                    timeout=long_timeout,
                    think=self._think("create"),
                    effort=self._effort("create"),
                    model=self._model("create"),
                    provider=self._provider("create"),
                    fallback_to_ollama=False,
                )
            except ProviderError as exc:
                fatal = str(exc)
                last_error = f"Provider 调用失败：{exc}"
                continue
            except Exception as exc:  # noqa: BLE001
                fatal = str(exc)
                last_error = f"未知错误：{exc}"
                continue

            content = (raw or "").strip()
            fatal = ""
            # 字数窗口：**接受区间和报错文案必须用同一个上限**。
            # 原来 hard_max=110%、accept_max=115%，于是 112% 的输出会被接受，
            # 但错误信息却告诉模型"要求 X–110% 字" —— 自相矛盾，
            # 模型反复按错误的区间调整，永远对不上。
            #
            # 下限：宽松到 60%。
            # 理由是**AI 的输出长度由内容本身决定，不是提示词要求多少就给多少**：
            # 实测 2060 字的原文，AI 稳定只写 534 字（0.26 倍）；
            # 如果按"800 字"死磕，重试 3 次也写不出来（实测耗 5 分多钟后仍失败）。
            # 所以只要达到目标的 60% 就收（800 → 480 字，够长）；
            # 明显不足（< 60%）才值得重试一次。
            #
            # 什么时候宽松：
            #   · 目标被下调过（短素材）—— 目标本来就降下来了
            #   · 原文撑不住这么多字（原文 < 目标的 3 倍）—— 素材就这么多，
            #     要求写的字数超过素材本身没有意义
            # 否则（原文充足）用严格下限，保持"不少于 N 字"这个承诺。
            # 只卡下限：用户要的是「不少于 N 字」，写多了不该判失败。
            # 以前上限 125% 会把 1000 字目标下 1500 字的合格输出判成不合格，
            # 于是连重试 3 次、最后报「始终不足 1000 字」——文案还自相矛盾。
            if len(content) >= accept_min:
                return {
                    "ok": True,
                    "template": chosen,
                    "content": content,
                    "chars": len(content),
                    "attempts": attempt,
                    "matched_by": matched_by,
                    "error": None,
                    "min_chars": effective_min,
                    "adjusted": adjusted,
                }

            last_error = (
                f"上一次输出只有 {len(content)} 字，低于要求的 {accept_min} 字"
                f"（还差 {accept_min - len(content)} 字）"
            )

        # v57：接口故障 → 中文分类提示（并附原始错误供折叠查看）；
        # 字数不足 → 保留原来的中文说明（这不是故障，只是模型写短了）。
        fail_info = classify(fatal) if fatal else None
        err_msg = (
            str(fail_info["message"])
            if fail_info
            else f"生成的内容始终不足 {accept_min} 字（{attempts_limit} 次尝试）：{last_error}"
        )
        return {
            "ok": False,
            "template": chosen,
            "content": (raw or "").strip(),
            "chars": len((raw or "").strip()),
            "attempts": attempts_limit,
            "matched_by": matched_by,
            "min_chars": effective_min,
            "adjusted": adjusted,
            "error": err_msg,
            "error_code": str(fail_info["code"]) if fail_info else "too_short",
            "error_raw": str(fail_info["raw"]) if fail_info else "",
        }

    def _match_template(
        self, text: str, templates: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """让 AI 从模板清单里挑一个最合适的。"""
        catalog = "\n".join(
            f"{t['id']}. {t['name']}——{t.get('description') or ''}"
            for t in templates
        )
        body = text[:4000]
        prompt = (
            "下面是待解析内容的内容预览：\n"
            f"{body}\n\n"
            "下面是可选的解析模板：\n"
            f"{catalog}\n\n"
            "请只输出一个 JSON 对象：{\"template_id\": <模板编号>, \"reason\": \"一句话理由\"}。"
            "选最贴合这段内容结构的模板。"
        )
        last_error = ""
        for attempt in range(1, 3):
            try:
                raw = self.router.complete(
                    prompt,
                    timeout=120.0,
                    think=self._think("create"),
                    effort=self._effort("create"),
                    model=self._model("create"),
                    provider=self._provider("create"),
                    fallback_to_ollama=False,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                continue
            payload = _extract_json_block(raw)
            if payload:
                try:
                    raw_tid = payload.get("template_id")
                    tid = int(raw_tid) if raw_tid is not None else -1
                except (TypeError, ValueError):
                    tid = -1
                match = next((t for t in templates if int(t["id"]) == tid), None)
                if match is not None:
                    return {
                        "ok": True,
                        "template": match,
                        "reason": str(payload.get("reason") or ""),
                        "attempts": attempt,
                    }
                last_error = f"模型选了不存在的模板 id={tid}"
            else:
                last_error = "模板匹配输出不是合法 JSON"
        return {"ok": False, "error": last_error, "attempts": 2}

    def _build_template_prompt(
        self,
        template_body: str,
        text: str,
        min_chars: int,
        error_hint: str,
    ) -> str:
        body = text or ""
        max_chars = 12000
        if len(body) > max_chars:
            head = body[: int(max_chars * 0.7)]
            tail = body[-int(max_chars * 0.2) :]
            body = f"{head}\n\n……（中间内容已截断）……\n\n{tail}"

        max_chars = int(min_chars * 1.10)
        prompt = (
            "你是知识库助手。请**严格按照下面的模板结构**，把给出的内容整理成解析结果。\n\n"
            "【模板】\n"
            f"{template_body}\n\n"
            "【原始内容】\n"
            f"{body}\n\n"
            "【硬性要求】\n"
            f"1. 输出正文**控制在 {min_chars}–{max_chars} 字之间**：少于 {min_chars} 字会被退回，"
            f"超过 {max_chars} 字太多也会被退回重写；\n"
            "2. 只输出解析结果正文，不要输出前言、后记或「以下是解析结果」之类的话；\n"
            "3. 可以使用 markdown 小标题和列表，但不要包裹在代码块里。"
        )
        if error_hint:
            prompt += (
                f"\n\n【上一次输出不合格：{error_hint}】"
                f"请重新生成，把正文严格控制在 {min_chars}–{max_chars} 字之间。"
            )
        return prompt

    @staticmethod
    def _enforce_vocab(result: AIResult, partitions: list[str], tags: list[str]) -> None:
        """词表外取值移入 new_tags / new_partitions（AI 只能从词表选）。"""
        if not partitions and result.partitions:
            # 分区词表为空 → AI 给的分区全是建议值，转入 new_partitions
            for name in result.partitions:
                result.new_partitions.append({"name": name, "reason": "分区词表为空"})
            result.partitions = []
        if partitions:
            allowed = {p.lower() for p in partitions}
            keep: list[str] = []
            for name in result.partitions:
                if name.lower() in allowed:
                    keep.append(name)
                else:
                    result.new_partitions.append({"name": name, "reason": "词表外分区"})
            result.partitions = keep

        if tags:
            allowed = {t.lower() for t in tags}
            keep = []
            for name in result.tags:
                if name.lower() in allowed:
                    keep.append(name)
                else:
                    result.new_tags.append({"name": name, "reason": "词表外标签"})
            result.tags = keep


_ai: AIService | None = None


def get_ai_service() -> AIService:
    global _ai
    if _ai is None:
        _ai = AIService()
    return _ai
