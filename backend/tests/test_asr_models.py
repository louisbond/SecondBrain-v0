"""ASR 模型目录测试（移植自 VideoToNo 的模型选型面板）。

场景：用户要在设置里看到全部可选模型，带体积和中文推荐标注，
并且如实显示哪些已缓存（当前环境模型栈不可用，绝不能假装已下载）。

v0.13（2026-11-18 用户要求）：
  「Whisper 模型太少了，至少七个，而且两百m以下的不考虑」
  → 目录扩到 9 档，全部 ≥200MB；tiny(75MB) / base(142MB) 被移除。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core.asr_models import (  # noqa: E402
    ASRModelCatalog,
    build_catalog,
    get_model,
    list_models,
)

# 用户定的下限：200MB 以下不考虑
MIN_SIZE_MB = 200
# 用户定的下限：至少七个
MIN_MODEL_COUNT = 7


def test_catalog_has_at_least_seven_models():
    """至少七档（用户要求）。"""
    ids = [m.id for m in list_models()]
    assert len(ids) >= MIN_MODEL_COUNT, f"只有 {len(ids)} 档：{ids}"


def test_catalog_excludes_models_under_200mb():
    """200MB 以下不考虑（用户要求）—— 目录里不该有 tiny / base 这类小档。"""
    small = [m for m in list_models() if m.size_mb < MIN_SIZE_MB]
    assert not small, f"这些档低于 {MIN_SIZE_MB}MB：{[(m.id, m.size_mb) for m in small]}"
    # 明确点名：这两个是最典型的「太小」档，必须已经不在目录里
    assert get_model("tiny") is None
    assert get_model("base") is None


def test_catalog_contains_expected_models():
    """保留下来的档 + 新增的三档，都要在目录里。"""
    ids = [m.id for m in list_models()]
    for expected in [
        "small", "medium", "large-v3", "turbo",
        "belle-turbo-zh", "paraformer-zh",
        "large-v2", "distil-large-v3", "systran",
    ]:
        assert expected in ids, f"目录里少了 {expected}"


def test_new_model_ids_accepted_by_api():
    """新增的 id 必须也在 API 的 Literal 白名单里，否则保存会 422。"""
    from app.api.routes.settings import AsrModelRequest

    allowed = set(AsrModelRequest.model_fields["model_size"].annotation.__args__)
    for m in list_models():
        assert m.id in allowed, f"{m.id} 不在 API 白名单里（保存会 422）"


def test_catalog_annotations():
    paraformer = get_model("paraformer-zh")
    assert paraformer is not None
    assert paraformer.recommended is True
    assert paraformer.chinese_only is True
    assert "0.5" in paraformer.size_text

    belle = get_model("belle-turbo-zh")
    assert belle is not None
    assert belle.recommended is True

    # 现在最小的一档也该是 small（466MB），不能再有 75MB 的 tiny
    smallest = min(list_models(), key=lambda m: m.size_mb)
    assert smallest.id == "small"
    assert smallest.size_mb >= MIN_SIZE_MB


def test_get_model_unknown_returns_none():
    assert get_model("nonexistent") is None


def test_cached_detection(tmp_path: Path):
    # 先造缓存，再 build —— 探测是构造时的一次性只读快照
    (tmp_path / "models--Systran--faster-whisper-small").mkdir()
    catalog = build_catalog(cache_dir=tmp_path, model_dir=None)
    small = next(m for m in catalog.models if m.id == "small")
    assert small.cached is True
    medium = next(m for m in catalog.models if m.id == "medium")
    assert medium.cached is False


def test_model_dir_override(tmp_path: Path):
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    (model_dir / "paraformer-zh").mkdir()
    catalog = build_catalog(cache_dir=tmp_path / "cache", model_dir=model_dir)
    paraformer = next(m for m in catalog.models if m.id == "paraformer-zh")
    assert paraformer.cached is True


def test_catalog_as_dict():
    catalog = build_catalog(cache_dir=Path("/nonexistent"), model_dir=None)
    data = catalog.to_dict()
    assert "models" in data
    assert len(data["models"]) == len(list_models())
    assert all("cached" in m for m in data["models"])
    assert all("size_text" in m for m in data["models"])


def test_legacy_model_size_falls_back_to_small(tmp_path: Path, monkeypatch):
    """老配置里写了 tiny / base（已移出目录）→ 读取时回退到 small，不能崩。

    场景：用户升级后 config.toml 里还留着 `model_size = "tiny"`。
    现在 tiny 不在目录里了，若不兜底，`WhisperModel("tiny")` 会去 Hub
    下一个 75MB 的模型 —— 而那正是用户明确不想要的档位。

    用 monkeypatch 改环境变量：pytest 会在用例结束后自动还原。
    裸 os.environ + try/finally 也行，但这里必须保证**一定还原** ——
    SECOND_BRAIN_HOME 一旦残留，后面的用例会读到临时目录（ConfigStore
    还是全局单例，缓存不会自己刷新），整片测试跟着崩。
    """
    from app.core.config import ASRConfig, ConfigStore

    home = tmp_path
    monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
    monkeypatch.setenv("SECOND_BRAIN_CONFIG", str(home / "config" / "config.toml"))
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "vault").mkdir(exist_ok=True)
    (home / "data").mkdir(exist_ok=True)
    (home / "config" / "config.toml").write_text(
        '[asr]\nmodel_size = "tiny"\n', encoding="utf-8"
    )
    cfg = ConfigStore().get()
    assert cfg.asr.model_size == "small", (
        f"老配置里的 tiny 没有回退，实际读到 {cfg.asr.model_size}"
    )

    # 默认值本身也要是合法档位
    assert ASRConfig().model_size == "small"


def test_model_dir_pointing_directly_at_a_model_is_cached(tmp_path: Path):
    """model_dir 直接指向具体模型目录时也要识别为已缓存。

    打包版 config.toml 里 `model_dir = ".../data/models/faster-whisper-small"`，
    而 _looks_cached 原实现只遍历它的**子目录**找 model_id，
    实际子项是 config.json / model.bin 这些文件 —— 于是永远 False，
    界面显示「已缓存 0 档」，明明模型文件就在磁盘上。
    """
    from app.core.asr_models import build_catalog

    direct = tmp_path / "faster-whisper-small"
    direct.mkdir()
    (direct / "model.bin").write_bytes(b"fake")

    catalog = build_catalog(cache_dir=tmp_path / "cache", model_dir=direct)
    small = next(m for m in catalog.models if m.id == "small")
    medium = next(m for m in catalog.models if m.id == "medium")

    assert small.cached is True, "model_dir 直接指到 small 目录，应识别为已缓存"
    assert medium.cached is False, "不能因为 small 缓存了就把所有档都标记成已缓存"


def test_model_dir_with_version_suffix_is_cached(tmp_path: Path):
    """目录名带符号/版本后缀（faster_whisper_large-v3）也能归一化匹配。"""
    from app.core.asr_models import build_catalog

    direct = tmp_path / "faster_whisper_large_v3"
    direct.mkdir()
    catalog = build_catalog(cache_dir=None, model_dir=direct)
    lv3 = next(m for m in catalog.models if m.id == "large-v3")
    assert lv3.cached is True


def test_component_status_engine_missing_explains_clearly(tmp_path: Path):
    """打包版：模型文件在但引擎包没装 —— 不能显示「未找到可执行文件」。"""
    from app.core.asr_models import component_status

    st = component_status(
        engine_available=False, model_dir=tmp_path, cached_count=1, total=9
    )
    assert st["ready"] is False
    assert st["state"] == "引擎未安装"
    assert "未包含转写引擎" in str(st["detail"])
    assert "已就位" in str(st["detail"])


def test_component_status_model_not_cached(tmp_path: Path):
    from app.core.asr_models import component_status

    st = component_status(
        engine_available=True, model_dir=tmp_path, cached_count=0, total=9
    )
    assert st["ready"] is False
    assert st["state"] == "模型未缓存"
    assert "选一档" in str(st["detail"])


def test_component_status_ready(tmp_path: Path):
    from app.core.asr_models import component_status

    st = component_status(
        engine_available=True, model_dir=tmp_path, cached_count=2, total=9
    )
    assert st["ready"] is True
    assert st["state"] == "就绪"
