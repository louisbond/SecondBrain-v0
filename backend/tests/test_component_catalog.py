"""白盒测试：外部组件候选路径目录（component_catalog）。

聚焦内部逻辑而非真实机器环境：
- 路径标签派生（_base_label）
- 目录内可执行文件识别（_exe_in_dir）
- 版本探测的输出解析与异常路径（_probe_version）
- 候选收集的去重与"可用排前"排序（_collect）
所有外部依赖（文件系统 / 子进程 / 配置）用替身，保证可重复。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402

from app.core import component_catalog as cc  # noqa: E402

# ---------------- 路径标签 ----------------

@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"C:\Users\x\scoop\apps\ffmpeg\current\bin\ffmpeg.exe", "scoop 安装"),
        (r"C:\Users\x\AppData\Local\Microsoft\WinGet\Packages\ffmpeg\bin\ffmpeg.exe", "winget 安装"),
        (r"C:\Program Files\ffmpeg\bin\ffmpeg.exe", "系统安装"),
        (r"D:\app\_internal\bin\ffmpeg.exe", "程序内置目录"),
        ("/usr/bin/ffmpeg", "系统路径"),
        ("/opt/homebrew/bin/ffmpeg", "系统路径"),
        (r"C:\Tools\ffmpeg.exe", "本机路径"),
    ],
)
def test_base_label(path: str, expected: str):
    assert cc._base_label(path) == expected


def test_base_label_is_case_insensitive():
    assert cc._base_label(r"C:\PROGRAM FILES\ffmpeg.exe") == "系统安装"


# ---------------- 目录内可执行文件识别 ----------------

def test_exe_in_dir_finds_known_stem(tmp_path: Path, monkeypatch):
    (tmp_path / "ffmpeg.exe").write_bytes(b"x")
    (tmp_path / "readme.txt").write_text("x", encoding="utf-8")
    found = cc._exe_in_dir(str(tmp_path), ["ffmpeg"])
    assert found and Path(found).name.lower() == "ffmpeg.exe"


def test_exe_in_dir_skips_directories(tmp_path: Path):
    (tmp_path / "ffmpeg").mkdir()
    assert cc._exe_in_dir(str(tmp_path), ["ffmpeg"]) is None


def test_exe_in_dir_missing_dir_returns_none(tmp_path: Path):
    assert cc._exe_in_dir(str(tmp_path / "不存在"), ["ffmpeg"]) is None


def test_exe_in_dir_accepts_underscore_alias(tmp_path: Path):
    (tmp_path / "yt_dlp.exe").write_bytes(b"x")
    assert cc._exe_in_dir(str(tmp_path), ["yt-dlp", "yt_dlp"]) is not None


# ---------------- 版本探测 ----------------

class FakeCompleted:
    def __init__(self, stdout: str = "", stderr: str = "") -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = 0


def test_probe_version_uses_dash_dash_for_ytdlp(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return FakeCompleted(stdout="yt-dlp 2026.01.01\n")

    import app.core.proc as proc_mod
    monkeypatch.setattr(proc_mod, "run", fake_run)
    ok, version, err = cc._probe_version("/fake/yt-dlp", "yt-dlp")
    assert ok is True and version == "yt-dlp 2026.01.01" and err == ""
    assert calls[0][1:] == ["--version"]


def test_probe_version_uses_single_dash_for_ffmpeg(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return FakeCompleted(stderr="ffmpeg version 7.0\n")

    import app.core.proc as proc_mod
    monkeypatch.setattr(proc_mod, "run", fake_run)
    ok, version, err = cc._probe_version("/fake/ffmpeg", "ffmpeg")
    assert ok is True and version == "ffmpeg version 7.0" and err == ""
    assert calls[0][1:] == ["-version"]


def test_probe_version_empty_output_is_invalid(monkeypatch):
    def fake_run(cmd, **kwargs):
        return FakeCompleted(stdout="", stderr="")

    import app.core.proc as proc_mod
    monkeypatch.setattr(proc_mod, "run", fake_run)
    ok, version, err = cc._probe_version("/fake/ffmpeg", "ffmpeg")
    assert ok is False and version == "" and "没输出版本号" in err


def test_probe_version_exception_is_reported(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise RuntimeError("打不开")

    import app.core.proc as proc_mod
    monkeypatch.setattr(proc_mod, "run", fake_run)
    ok, version, err = cc._probe_version("/fake/ffmpeg", "ffmpeg")
    assert ok is False and "RuntimeError" in err


def test_probe_version_truncates_long_output(monkeypatch):
    def fake_run(cmd, **kwargs):
        return FakeCompleted(stdout="v" * 300 + "\n")

    import app.core.proc as proc_mod
    monkeypatch.setattr(proc_mod, "run", fake_run)
    _, version, _ = cc._probe_version("/fake/ffmpeg", "ffmpeg")
    assert len(version) == 80


# ---------------- 候选收集：去重与排序 ----------------

def test_collect_dedupes_and_sorts_valid_first(tmp_path: Path, monkeypatch):
    """同一个可执行文件在多个候选根目录出现时只保留一条；可用的排前面。"""
    d1 = tmp_path / "one"
    d2 = tmp_path / "two"
    d1.mkdir()
    d2.mkdir()
    exe1 = d1 / "ffmpeg.exe"
    exe2 = d2 / "ffmpeg.exe"
    exe1.write_bytes(b"x")
    # 两个不同路径，模拟"同一程序被两处发现"
    exe2.write_bytes(b"x")

    class FakeCfg:
        bin_dir = str(d1)

    monkeypatch.setattr("app.core.config.get_config", lambda: FakeCfg())
    monkeypatch.setattr(cc, "_which_all", lambda names: [str(d1), str(d2)])
    monkeypatch.setattr(cc, "_home", lambda: tmp_path / "nohome")
    monkeypatch.setattr(cc, "_win_candidates", lambda names: [])
    monkeypatch.setattr(cc, "_exe_in_dir", lambda d, names: (
        str(exe1) if d == str(d1) else (str(exe2) if d == str(d2) else None)
    ))
    # exe1 可用，exe2 不可用
    versions = {str(exe1): (True, "ffmpeg 7", ""), str(exe2): (False, "", "坏文件")}
    monkeypatch.setattr(cc, "_probe_version", lambda p, k: versions[p])

    out = cc._collect("ffmpeg")
    assert len(out) == 2
    assert out[0]["valid"] is True, "可用的必须排前面"
    assert out[0]["path"] == str(exe1)
    assert out[1]["error"] == "坏文件"


def test_collect_skips_dirs_without_exe(tmp_path: Path, monkeypatch):
    class FakeCfg:
        bin_dir = str(tmp_path)

    monkeypatch.setattr("app.core.config.get_config", lambda: FakeCfg())
    monkeypatch.setattr(cc, "_which_all", lambda names: [])
    monkeypatch.setattr(cc, "_home", lambda: tmp_path / "nohome")
    monkeypatch.setattr(cc, "_win_candidates", lambda names: [])
    monkeypatch.setattr(cc, "_exe_in_dir", lambda d, names: None)

    assert cc._collect("ffmpeg") == []


def test_candidate_paths_returns_both_kinds(monkeypatch):
    monkeypatch.setattr(cc, "_collect", lambda kind: [{"kind": kind}])
    out = cc.candidate_paths()
    assert set(out) == {"yt-dlp", "ffmpeg"}
