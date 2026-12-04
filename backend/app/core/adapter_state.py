"""平台适配器「最近一次实测」记录（v45）。

看板要显示「未测试 / 2 小时前已测」，所以实测结果必须留痕：
`probe_adapter` 只是拿一条链接跑一次、不写库，跑完就丢了 —— 用户第二天
打开看板，仍然不知道上次测的是什么情况。

存储：`<data_dir>/adapter_tests.json`，键是平台名，值 `{at, ok}`。
为什么不进 config.toml：这是**运行时观测数据**，不是用户配置；
写进配置会让人误以为可以手改。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import get_config


def _path() -> Path:
    try:
        return Path(get_config().data_dir) / "adapter_tests.json"
    except Exception:  # noqa: BLE001 - 配置异常不能影响接口
        return Path("adapter_tests.json")


def load() -> dict[str, dict[str, Any]]:
    """读回全部记录；文件缺失/损坏都当空。"""
    try:
        raw = _path().read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def mark(platform: str, ok: bool, detail: str = "") -> None:
    """记录一次实测。写盘失败静默 —— 观测数据不该让主流程报错。"""
    name = str(platform or "").strip()
    if not name:
        return
    data = load()
    data[name] = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "ok": bool(ok),
        "detail": str(detail)[:120],
    }
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
