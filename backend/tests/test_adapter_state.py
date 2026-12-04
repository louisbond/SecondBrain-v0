"""白盒测试：平台适配器实测记录（adapter_state）。

重点覆盖今天修过的 `_path()` —— 它原先读不存在的 `get_config().storage.data_dir`，
异常被吞后退回当前目录，导致记录写错地方。这里显式验证路径来源与容错。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402

from app.core import adapter_state as mod  # noqa: E402


def test_path_uses_config_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mod, "get_config", lambda: type("C", (), {"data_dir": tmp_path})())
    assert mod._path() == tmp_path / "adapter_tests.json"


def test_path_falls_back_when_config_fails(monkeypatch):
    def broken():
        raise RuntimeError("配置坏了")

    monkeypatch.setattr(mod, "get_config", broken)
    monkeypatch.chdir(Path(__file__).resolve().parent.parent)
    assert mod._path() == Path("adapter_tests.json")


def test_load_missing_file_returns_empty(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mod, "_path", lambda: tmp_path / "nope.json")
    assert mod.load() == {}


def test_load_corrupt_file_returns_empty(tmp_path: Path, monkeypatch):
    p = tmp_path / "adapter_tests.json"
    p.write_text("{坏掉的 json", encoding="utf-8")
    monkeypatch.setattr(mod, "_path", lambda: p)
    assert mod.load() == {}


def test_load_non_dict_returns_empty(tmp_path: Path, monkeypatch):
    p = tmp_path / "adapter_tests.json"
    p.write_text("[1,2,3]", encoding="utf-8")
    monkeypatch.setattr(mod, "_path", lambda: p)
    assert mod.load() == {}


def test_mark_writes_record_with_intended_fields(tmp_path: Path, monkeypatch):
    p = tmp_path / "adapter_tests.json"
    monkeypatch.setattr(mod, "_path", lambda: p)

    mod.mark("douyin", True, "抓到 12 条")
    data = json.loads(p.read_text(encoding="utf-8"))
    assert set(data) == {"douyin"}
    record = data["douyin"]
    assert record["ok"] is True
    assert record["detail"] == "抓到 12 条"
    assert "T" in record["at"]  # ISO 时间


def test_mark_updates_existing_platform(tmp_path: Path, monkeypatch):
    p = tmp_path / "adapter_tests.json"
    monkeypatch.setattr(mod, "_path", lambda: p)

    mod.mark("douyin", True, "第一次")
    mod.mark("douyin", False, "第二次")
    data = mod.load()
    assert len(data) == 1
    assert data["douyin"]["ok"] is False
    assert data["douyin"]["detail"] == "第二次"


def test_mark_ignores_blank_platform(tmp_path: Path, monkeypatch):
    p = tmp_path / "adapter_tests.json"
    monkeypatch.setattr(mod, "_path", lambda: p)

    mod.mark("", True)
    mod.mark("   ", True)
    assert mod.load() == {}


def test_mark_truncates_detail(tmp_path: Path, monkeypatch):
    p = tmp_path / "adapter_tests.json"
    monkeypatch.setattr(mod, "_path", lambda: p)

    mod.mark("web", False, "x" * 500)
    assert len(mod.load()["web"]["detail"]) == 120


def test_mark_survives_write_failure(tmp_path: Path, monkeypatch):
    """写盘失败必须静默，不能让适配器探测主流程报错。"""
    monkeypatch.setattr(mod, "_path", lambda: Path("/不存在的只读位置/x.json"))
    mod.mark("web", True)  # 不应抛异常
