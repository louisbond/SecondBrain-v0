"""繁转简（`to_simplified`）必须真的生效，且失败要留痕。

**背景（v67，用户原话）**：
    「然后语音转写的内容中怎么有繁体字，繁译中的插件没起作用吗。」

真实原因不是"没有插件"，是**插件装了但失效且不吭声**：

1. `secondbrain.spec` 的 `hiddenimports` 里有 `"zhconv"`，所以 `zhconv.py`
   进了 PYZ；
2. 但 `zhconv` 干活要读 `zhcdict.json`（544KB）—— 那是**数据文件**，
   `hiddenimports` 只保证模块代码，**不保证数据文件**；
3. 打包版加载字典 → `FileNotFoundError` → `to_simplified` 的
   `except Exception: return text` 把它吞掉，原样返回繁体。

源码运行完全正常，只有打包版坏。这类"静默降级"是本项目反复踩的坑
（trafilatura settings.cfg、justext stoplists 都是），所以这组测试
钉三件事：**能转**、**字典在**、**坏了要说**。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.asr_service import to_simplified  # noqa: E402


def test_converts_traditional_to_simplified() -> None:
    """繁体转简体要真的转，不能原样返回。"""
    trad = "這個問題我們討論過，關於電腦網路的設計"
    out = to_simplified(trad)
    assert out == "这个问题我们讨论过，关于电脑网络的设计", f"实际输出：{out}"


def test_simplified_text_unchanged() -> None:
    """已经是简体的文本过一遍不该变形（幂等，别把专有名词改坏）。"""
    simp = "这个问题的核心是把复杂系统拆成可验证的小块"
    assert to_simplified(simp) == simp


def test_empty_and_ascii_pass_through() -> None:
    """空串与纯英文/数字原样返回，不调字典、不抛异常。"""
    assert to_simplified("") == ""
    assert to_simplified("v0.11.6 release 2026") == "v0.11.6 release 2026"


def test_zhconv_dict_is_importable() -> None:
    """字典文件必须能被 zhconv 找到 —— 这条直接对应打包漏文件那个 bug。

    源码树下跑这条只证明"venv 里装了"；真正卡打包的是 spec 有没有收集它，
    所以下面还有一条查 spec 的用例。
    """
    import zhconv

    dict_path = Path(zhconv.__file__).parent / "zhcdict.json"
    assert dict_path.exists(), f"zhconv 字典缺失：{dict_path}"

    # 真读一遍：只存在但损坏（比如被占位文件替换）也能被抓出来
    from zhconv import convert

    assert convert("繁體字", "zh-cn") == "繁体字"


def test_spec_collects_zhconv_dict() -> None:
    """spec 必须用 collect_data_files / 显式 datas 把字典收进产物。

    只写 `hiddenimports = ["zhconv"]` 是不够的（这正是本 bug 的成因），
    所以这里断言 spec 里出现了 zhcdict 的收集逻辑。
    """
    spec = (BACKEND_DIR / "secondbrain.spec").read_text(encoding="utf-8")
    assert "zhcdict.json" in spec, (
        "secondbrain.spec 没有收集 zhconv 的 zhcdict.json —— "
        "打包版繁转简会静默失效（用户会看到转写文本里夹繁体字）"
    )


def test_failure_is_logged_not_silent(monkeypatch, caplog) -> None:
    """真的调不动字典时要留日志，而不是静默返回原文。

    转写会调用几百次 `to_simplified`，所以告警**只报一次** ——
    每次都刷会把日志文件淹掉，反而更难查。
    """
    import app.services.asr_service as mod

    # 重置"已告警"标志，模拟进程刚启动
    monkeypatch.setattr(mod, "_T2S_WARNED", False)

    # 两个引擎**都**打掉（只打掉 zhconv 不够：v67 起 zhconv-rs 才是首选，
    # 它会顶上并正常转换，那条用例就变成"测不到失败路径"了）
    monkeypatch.setitem(sys.modules, "zhconv", None)
    monkeypatch.setitem(sys.modules, "zhconv_rs_opencc", None)

    with caplog.at_level("WARNING", logger="sb.asr"):
        out = mod.to_simplified("繁體字測試")

    # 内容原样返回（不能拖垮转写）
    assert out == "繁體字測試"
    # 但必须留痕
    assert any("繁转简不可用" in r.message for r in caplog.records), (
        "繁转简失败时没有告警 —— 用户只能看到错字，日志里查不到原因"
    )
    # 且只报一次
    assert mod._T2S_WARNED is True


def test_prefers_zhconv_rs_engine() -> None:
    """首选引擎必须是 zhconv-rs（Rust 版），不是纯 Python 的 zhconv。

    用户要求「保 3→备1/2」：zhconv-rs 优先、zhconv 兜底。
    实测 31.5 倍速且 19 条带坑样本输出完全一致（见 scripts/compare_t2s.py）。
    """
    src = (BACKEND_DIR / "app" / "services" / "asr_service.py").read_text(encoding="utf-8")
    # rs 的调用必须出现在 zhconv 之前
    i_rs = src.find("zhconv_rs_opencc")
    i_old = src.find("from zhconv import convert")
    assert i_rs != -1, "asr_service 没有引用 zhconv_rs_opencc"
    assert i_old != -1, "回退引擎 zhconv 不见了"
    assert i_rs < i_old, "调用顺序不对：zhconv-rs 应该排在纯 Python 版之前"


def test_falls_back_when_rs_missing(monkeypatch) -> None:
    """zhconv-rs 不可用时必须回退到 zhconv，而不是直接放弃转换。"""
    import app.services.asr_service as mod

    # 让 rs 的 import 失败
    monkeypatch.setitem(sys.modules, "zhconv_rs_opencc", None)
    monkeypatch.setattr(mod, "_T2S_WARNED", False)

    out = mod.to_simplified("這個問題")
    assert out == "这个问题", f"回退没生效，输出：{out}"


def test_spec_collects_zhconv_rs_pyd() -> None:
    """spec 必须收集 zhconv-rs 的 .pyd —— 它是原生扩展，不是纯 Python。"""
    spec = (BACKEND_DIR / "secondbrain.spec").read_text(encoding="utf-8")
    assert "zhconv_rs_opencc" in spec, (
        "spec 没有收集 zhconv_rs_opencc：打包版会静默回退到慢速的 zhconv"
    )


def test_rs_and_pure_output_identical_on_pitfalls() -> None:
    """两套引擎在"一简对多繁"这类坑上必须给一样的答案。

    这是换库的准入条件：只要有一条不一致，就该人工复核再上线。
    """
    import pytest

    rs = pytest.importorskip("zhconv_rs_opencc")
    from zhconv import convert

    samples = [
        "頭髮很長，他發現了這個問題",
        "乾乾淨淨的乾隆皇帝在乾坤之間",
        "這個軟體的界面設計很漂亮",
        "憂鬱的臺灣烏龜",
        "鐘錶店的鐘聲響起",
        "賈伯斯在矽谷吃漢堡",
        "Python 3.13 很好用",
    ]
    for text in samples:
        a = str(convert(text, "zh-cn"))
        b = str(rs.zhconv(text, "zh-CN"))
        assert a == b, f"两引擎不一致：\n  原文 {text}\n  zhconv {a}\n  rs     {b}"
