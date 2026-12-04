"""组件自定义路径的存储（v48 抽出）。

**为什么抽出**：组件下载安装（`app/services/component_install.py`）需要写
路径，而路径的读写原本住在 `app/api/routes/settings.py` 里 ——
service 反过来 import 路由层会形成循环依赖。
路径存取是纯数据能力，放 core 层两边都能用。
"""

from __future__ import annotations

import json
from pathlib import Path


def component_paths_file() -> Path:
    from app.core.config import get_config

    return Path(get_config().data_dir) / "component_paths.json"


def load_component_paths() -> dict[str, str]:
    """读回全部自定义路径。读不到就当没设过。"""
    try:
        data = json.loads(component_paths_file().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_component_paths(data: dict[str, str]) -> None:
    """写回全部自定义路径。"""
    f = component_paths_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
