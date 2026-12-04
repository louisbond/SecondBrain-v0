"""v73 第二批安全清理：token 不落 access 日志 + 无 pytest 后门 + 状态色统一。"""
from __future__ import annotations

import logging
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT.parent / "frontend" / "src"


def test_uvicorn_access_log_downgraded() -> None:
    """uvicorn.access 记完整 URL（含 ?token=），必须关掉。"""
    main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    desktop = (ROOT / "app" / "desktop.py").read_text(encoding="utf-8")
    for name, src in (("main.py", main), ("desktop.py", desktop)):
        assert 'getLogger("uvicorn.access").setLevel(logging.WARNING)' in src, (
            f"{name} 没降级 uvicorn.access，口令会落盘"
        )
    # 自记中间件仍须存在（否则关掉 access 后完全没日志）
    assert "async def access_log(" in main
    assert "request.url.path" in main, "自记中间件不能记 query"


def test_no_pytest_env_backdoor() -> None:
    """生产代码不能靠 PYTEST_CURRENT_TEST 环境变量绕过 token 校验。"""
    main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    start = main.index("def _is_loopback(")
    body = main[start : start + 500]
    assert "os.environ.get" not in body, "后门还在（不该读环境变量）"
    assert 'host in ("127.0.0.1", "::1", "localhost", "testclient")' in body


def test_no_undefined_err_css_var() -> None:
    """--err 从未定义，必须改成 --danger。"""
    for f in FE.rglob("*"):
        if f.suffix not in (".vue", ".css"):
            continue
        src = f.read_text(encoding="utf-8")
        assert "var(--err" not in src, f"{f} 仍用未定义的 --err"
        assert "var(--danger, #" not in src, f"{f} 仍有 danger 硬编码 fallback"
        assert "var(--warn, #" not in src, f"{f} 仍有 warn 硬编码 fallback"


def test_logger_set_in_both_entrypoints() -> None:
    """两个启动入口都要设置（桌面 exe 与源码 run.py 走不同路径）。"""
    import inspect

    import app.desktop
    import app.main

    # 静态断言已覆盖字符串；这里确认代码真的在启动函数体内
    run_src = inspect.getsource(app.main.run)
    assert "uvicorn.access" in run_src, "main.run 没设置"
    setup_src = inspect.getsource(app.desktop.setup_logging)
    assert "uvicorn.access" in setup_src, "desktop.setup_logging 没设置"
