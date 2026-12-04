"""嵌入模型目录（v69i）。

用户要求「设置-组件能切换的组件都加到这」—— 嵌入模型必须能选，
因为它是智能检索相关性的直接来源：换模型 = 换检索质量。

## 为什么这个目录要写清楚"维度"

不同 bge 模型的输出维度不同（512 / 768 / 1024）。**维度不同的向量
混在同一个库里算余弦相似度不会报错**，只会给出无意义的分数 ——
表现为"检索结果莫名其妙但不报错"，极难自查。

所以：
  · 每个档位都标 `dim`；
  · 切换时后端会**清空旧向量**（见 /api/settings/embedding/model）。
    清空是必须的，不是保守做法。

## 体积说明

`bge-small-zh-v1.5` 的 int8 ONNX 是 24MB（本机正在用的就是它），
而 bge-m3 的完整权重是 GB 级。用户是 CPU-only + 16GB + 大陆网络，
选之前必须知道要下多大。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EmbeddingModel:
    id: str
    label: str
    dim: int
    size_mb: int
    size_text: str
    recommended: bool = False
    hint: str = ""
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# 体积与维度来自各模型官方说明；size_text 是给用户看的原文
_MODEL_SPECS: tuple[tuple[str, str, int, int, str, bool, str], ...] = (
    (
        "bge-small-zh-v1.5",
        "bge-small-zh-v1.5（推荐·中文·体积最小）",
        512,
        24,
        "~24MB (int8)",
        True,
        "中文语义效果好，int8 量化后仅 24MB，CPU 单条 10ms 级",
    ),
    (
        "bge-base-zh-v1.5",
        "bge-base-zh-v1.5（中文·精度更高）",
        768,
        110,
        "~110MB",
        False,
        "比 small 精度略高，体积 4 倍多，CPU 慢约 2 倍",
    ),
    (
        "bge-large-zh-v1.5",
        "bge-large-zh-v1.5（中文·精度最高）",
        1024,
        330,
        "~330MB",
        False,
        "中文精度最好，但 CPU 上单条约 50ms，批量建库很慢",
    ),
    (
        "bge-m3",
        "bge-m3（多语言·支持长文本）",
        1024,
        2200,
        "~2.2GB",
        False,
        "多语言 + 8192 token 长文本；体积大，16GB 内存机器要留意",
    ),
    (
        "text2vec-base-chinese",
        "text2vec-base-chinese（中文·老牌）",
        768,
        400,
        "~400MB",
        False,
        "早期中文模型，效果已被 bge 系列超过，仅作兼容选项",
    ),
)

MODEL_IDS: tuple[str, ...] = tuple(s[0] for s in _MODEL_SPECS)


def _cached_dirs(model_dir: Path | None) -> set[str]:
    """探测本机已缓存哪些模型。

    **必须支持两种目录布局** —— 实测踩过（v69i）：

      布局 A（父目录）：`<model_dir>/<model_id>/config.json`
          models/
            bge-small-zh-v1.5/
            bge-base-zh-v1.5/

      布局 B（直接指向模型本体）：`<model_dir>/config.json`
          models/bge-small-zh/          ← 本项目实际就是这个

    一开始只判布局 A，于是**当前正在用的模型也显示"需下载"** ——
    明明 `model_quantized.onnx` 就在那儿，界面却让用户去下。
    用户看到"当前在用却说没缓存"只会认为软件有 bug（事实也是）。

    判定标准是"这个目录里有没有模型文件"，而不是"目录名对不对"：
    有 `config.json` 或任意 `*.onnx` 就算落地了。
    """
    out: set[str] = set()
    if model_dir is None:
        return out
    base = Path(model_dir)
    if not base.exists():
        return out

    def looks_like_model(d: Path) -> bool:
        """一个目录像不像"真的模型本体"。"""
        if not d.is_dir():
            return False
        if (d / "config.json").exists():
            return True
        return any(d.glob("*.onnx")) or any(d.glob("*.bin")) or any(d.glob("*.safetensors"))

    # 布局 B：model_dir 本身就是模型本体 → 只可能是"当前配置的那一档"
    if looks_like_model(base):
        # 目录名可能被用户改成任意名字（本项目就是 bge-small-zh），
        # 所以不能靠名字匹配，改为读 config.json 里的 _name_or_path 或
        # 退回"把当前配置的型号标为已缓存"（由调用方传入 current）。
        # 这里只标一个特殊键，由 build_catalog 结合 current 处理。
        out.add("__self__")
        return out

    # 布局 A：model_dir 下按 model_id 分子目录
    for mid in MODEL_IDS:
        child = base / mid
        if looks_like_model(child):
            out.add(mid)
    return out


def build_catalog(
    model_dir: Path | None = None, current: str | None = None
) -> list[EmbeddingModel]:
    """构建可选档位（带缓存标记）。

    缓存探测只读目录，**绝不触发下载** —— 与 ASR 目录同一原则：
    用户点开面板不该意外开始下 2GB 文件。

    `current`：当前配置使用的模型 id。当 model_dir 直接指向模型本体
    （见 `_cached_dirs` 的布局 B 说明）时，只能确定"当前这一档"是落地的，
    所以用它把对应档位标记为已缓存 —— 否则会出现
    「当前在用却显示需下载」的矛盾。
    """
    cached = _cached_dirs(model_dir)
    if "__self__" in cached and current:
        cached.discard("__self__")
        cached.add(current)
    cached.discard("__self__")
    return [
        EmbeddingModel(
            id=mid,
            label=label,
            dim=dim,
            size_mb=size_mb,
            size_text=size_text,
            recommended=rec,
            hint=hint,
            cached=mid in cached,
        )
        for mid, label, dim, size_mb, size_text, rec, hint in _MODEL_SPECS
    ]
