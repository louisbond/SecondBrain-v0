"""运行时真值（v72）：实际监听端口/host/mode。

配置里的 `[web] port` 是**期望值**；端口被占顺延是**运行事实**。
不写回 config.toml（会污染用户配置、和 env 覆盖打架），而是内存态 +
`<data_dir>/runtime.json` 原子落盘，带 pid 校验防崩溃残留。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_STATE: dict[str, Any] = {}


def _state_file() -> Path:
    from app.core.config import get_config

    return Path(get_config().data_dir) / "runtime.json"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def set_runtime(**kw: Any) -> dict[str, Any]:
    _STATE.update(kw)
    _STATE.setdefault("pid", os.getpid())
    path = _state_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_STATE, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return dict(_STATE)


def get_runtime() -> dict[str, Any]:
    if _STATE:
        return dict(_STATE)
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
        if _pid_alive(int(data.get("pid") or 0)):
            _STATE.update(data)
            return dict(_STATE)
    except (OSError, ValueError, TypeError):
        pass
    from app.core.config import get_config

    return {"port": get_config().web.port, "host": get_config().web.host, "pid": 0}


def effective_port() -> int:
    return int(get_runtime().get("port") or get_config_port())


def get_config_port() -> int:
    from app.core.config import get_config

    return int(get_config().web.port)


def port_mismatch() -> bool:
    """运行端口与配置端口不一致（端口顺延过）。

    v72b：单独一个字段，不动 `restart_required()` 的语义 —— 后者只管
    LAN 绑定，测试与设置页都已依赖它。端口不一致时分享链接必须用
    `effective_port()`，并在排查指引里写明，避免用户还在用旧端口。
    """
    return effective_port() != get_config_port()


def restart_required() -> bool:
    from app.core.config import get_config

    cfg = get_config()
    host = str(get_runtime().get("host") or cfg.web.host)
    return bool(cfg.web.allow_lan and host not in ("0.0.0.0", "::"))


def runtime_mode() -> str:
    return str(get_runtime().get("mode") or ("frozen" if getattr(sys, "frozen", False) else "uvicorn"))
