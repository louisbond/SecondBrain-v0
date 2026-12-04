"""ASR 模型目录（移植自 VideoToNo 的 Whisper 模型选型面板）。

三张截图里最有用的信息是"每档模型的体积 + 中文推荐标注 + 是否已缓存"——
用户 CPU-only + 16GB + 大陆网络，选模型前必须知道要下多大，
不能像原来那样只有一个 `model_size: small` 让人盲选。

缓存状态只读探测：找到就标已缓存，找不到就标未缓存，
**绝不假装已下载、也不触发任何下载**（当前环境模型栈不可用）。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ASRModel:
    id: str
    label: str
    size_mb: int
    size_text: str
    recommended: bool = False
    chinese_only: bool = False
    hint: str = ""
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# 体积数值来自 VideoToNo 面板实测（MB），size_text 是给用户看的原文
#
# v0.13（2026-11-18 用户要求）：
#   「Whisper 模型太少了，至少七个，而且两百m以下的不考虑」
#   → 移掉 tiny(75MB) / base(142MB)，补上 large-v2 / distil-large-v3 / systran。
#   目录现在 9 档，最小的一档是 small(466MB)。
_MODEL_SPECS: tuple[tuple[str, str, int, str, bool, bool, str], ...] = (
    ("small", "small（中文更准确）", 466, "~466MB", False, False, "中文较准确"),
    ("medium", "medium（不推荐·中文不如下面两档）", 1500, "~1.5GB", False, False, "中文不如下面两档"),
    ("large-v3", "large-v3（不推荐·只有多语言视频才需要）", 3100, "~3.1GB", False, False, "仅多语言需要"),
    ("large-v2", "large-v2（不推荐·上一代大模型）", 3100, "~3.1GB", False, False, "v3 的上一代，精度接近"),
    ("turbo", "turbo（不推荐·中文有退化）", 1600, "~1.6GB", False, False, "中文有退化，适合多语言提速"),
    (
        "distil-large-v3",
        "distil-large-v3（不推荐·蒸馏版·体积减半）",
        1500,
        "~1.5GB",
        False,
        False,
        "蒸馏版，速度与体积折中，精度略降",
    ),
    (
        "systran",
        "systran（不推荐·多语言翻译专用）",
        2900,
        "~2.9GB",
        False,
        False,
        "Whisper 多语言版，兼顾翻译",
    ),
    ("belle-turbo-zh", "belle-turbo-zh（中文推荐·精度最好）", 800, "~0.8GB", True, False, "中文精度最好"),
    ("paraformer-zh", "paraformer-zh（中文推荐·最快最准）", 500, "~0.5GB", True, True, "中文最快最准，只支持中文"),
)

# 目录里合法的模型 id（保存时按这个校验）
MODEL_IDS: tuple[str, ...] = tuple(spec[0] for spec in _MODEL_SPECS)

# 目录里最小的档位（MB）。用户要求「200MB 以下不考虑」，
# 老配置里若写了已移出目录的小档（tiny / base），读取时回退到这个值。
MIN_SIZE_MB = 200
# 老配置回退目标：small —— 中文较准，且仍是常见默认值
DEFAULT_MODEL_ID = "small"


def list_models() -> list[ASRModel]:
    """返回全部 8 档模型（缓存状态默认 False）。"""
    return [
        ASRModel(
            id=mid, label=label, size_mb=size, size_text=size_text,
            recommended=recommended, chinese_only=chinese_only, hint=hint,
        )
        for mid, label, size, size_text, recommended, chinese_only, hint in _MODEL_SPECS
    ]


def get_model(model_id: str) -> ASRModel | None:
    for model in list_models():
        if model.id == model_id:
            return model
    return None


def normalize_model_id(model_id: str | None) -> str:
    """把配置里写的模型 id 归一到目录里的合法档位。

    老配置里可能留着已移出目录的小档（tiny 75MB / base 142MB）——
    用户明确要求「200MB 以下不考虑」，所以**不能**照着老值去 Hub 下载。
    这里统一回退到 `small`（中文较准，仍是最常见的默认）。

    传进来的值已经在目录里 → 原样返回。
    """
    mid = (model_id or "").strip()
    if mid in MODEL_IDS:
        return mid
    return DEFAULT_MODEL_ID


def _norm(name: str) -> str:
    """归一化模型目录名：忽略大小写、连字符、下划线。"""
    return name.lower().replace("-", "").replace("_", "")


def _looks_cached(model_id: str, cache_dir: Path | None, model_dir: Path | None) -> bool:
    """只读探测模型是否已缓存。

    `model_dir` 有**两种合法语义**，必须都认：
      1. 模型根目录：下面按档位分子目录（`.../models/small/model.bin`）；
      2. 直接指向某一档：打包版配置就是 `.../models/faster-whisper-small`，
         子项是 config.json / model.bin 这类文件。
    旧实现只认第 1 种，导致打包版明明有模型文件却显示「已缓存 0 档」。

    HuggingFace 缓存目录命名规律：models--<org>--<name>，同样取 id 匹配。
    找不到一律 False，不报错、不触发下载。
    """
    wanted = _norm(model_id)
    if model_dir is not None and model_dir.exists():
        # 语义 2：model_dir 自己就是这一档的模型目录
        if wanted in _norm(model_dir.name):
            return True
        # 语义 1：model_dir 是根目录，逐个子目录找
        for child in model_dir.iterdir():
            if child.is_dir() and wanted in _norm(child.name):
                return True
    if cache_dir is not None and cache_dir.exists():
        for child in cache_dir.iterdir():
            if child.is_dir() and wanted in _norm(child.name):
                return True
    return False


def build_catalog(
    cache_dir: Path | None = None, model_dir: Path | None = None
) -> ASRModelCatalog:
    """构造带缓存状态的目录。"""
    models = [
        ASRModel(
            id=m.id, label=m.label, size_mb=m.size_mb, size_text=m.size_text,
            recommended=m.recommended, chinese_only=m.chinese_only, hint=m.hint,
            cached=_looks_cached(m.id, cache_dir, model_dir),
        )
        for m in list_models()
    ]
    return ASRModelCatalog(models=models)


@dataclass(frozen=True)
class ASRModelCatalog:
    models: list[ASRModel]

    def to_dict(self) -> dict[str, Any]:
        return {"models": [m.to_dict() for m in self.models]}


def iter_recommended(models: Iterable[ASRModel]) -> list[ASRModel]:
    """给 UI 用的便捷函数：只取推荐档。"""
    return [m for m in models if m.recommended]


def component_status(
    *, engine_available: bool, model_dir: Path | None, cached_count: int, total: int
) -> dict[str, object]:
    """组件页里「转写模型」这一行的状态与说明。

    不能沿用 yt-dlp/ffmpeg 的「未找到可执行文件」语义 —— 转写模型不是可执行文件。
    这台机器上常见两种"看起来不可用"其实原因完全不同：
      · 引擎包没装（打包版排除了 faster_whisper）→ 说明白是引擎缺失；
      · 引擎在但模型没缓存 → 提示去选档位。
    两者都显示红色「未找到」，用户只会觉得"组件坏了"。
    """
    dir_ok = bool(model_dir and Path(model_dir).exists())
    if engine_available and cached_count:
        return {
            "ready": True,
            "state": "就绪",
            "detail": f"可选 {total} 档，已缓存 {cached_count} 档",
        }
    if not engine_available:
        return {
            "ready": False,
            "state": "引擎未安装",
            "detail": (
                f"当前版本未包含转写引擎（faster-whisper）；"
                f"模型文件{'已就位' if dir_ok else '未找到'}，"
                f"换用含模型栈的构建即可启用"
            ),
        }
    return {
        "ready": False,
        "state": "模型未缓存",
        "detail": f"可选 {total} 档，已缓存 {cached_count} 档 —— 点开下方选一档",
    }
