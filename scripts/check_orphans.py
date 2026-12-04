"""前端产物孤儿 chunk 检测（v71q，2026-11-30）。

## 这是什么

扫前端构建产物 `assets/` 里**没有任何文件引用**的 js/css。
它们不会被加载，但如果被同步进运行目录，会造成"某页加载旧代码 /
你说改了没效果"（台账 P16 复发 4 次的根因）。

## 和启动自检的关系

同一份实现（`app/core/frontend_path.py`）：

  · **程序启动时**：`app/main.py` 的 `_boot_check_frontend` 自动跑一遍，
    结果写进 `data/logs/app.log`
  · **命令行**：本脚本，随时可查，输出更详细

## 用法

    # 查源码树产物
    python scripts/check_orphans.py

    # 查运行目录（部署后的实际状态）
    # 默认位置由 SECOND_BRAIN_HOME 环境变量推导；也可显式 --path 指定
    SECOND_BRAIN_HOME=/path/to/install python scripts/check_orphans.py --both

    # 查两处（默认就是查这两处）
    python scripts/check_orphans.py --both

## 退出码

    0  干净（或目录不存在）
    1  发现孤儿（可用于 CI / 部署前门禁）
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "backend"))

from app.core.frontend_path import find_orphan_assets, find_frontend_dist  # noqa: E402

DEFAULT_SRC = PROJECT / "frontend" / "dist"
# 安装目录由环境变量给（开发机路径不进版本库）。
# 没设时指向项目旁的默认部署目录，找不到就跳过（check() 会输出[跳过]）。
_DEPLOY_HOME = os.environ.get("SECOND_BRAIN_HOME")
DEFAULT_DEPLOY = (
    Path(_DEPLOY_HOME) / "_internal" / "frontend" / "dist"
    if _DEPLOY_HOME
    else PROJECT.parent.parent / "SecondBrain" / "_internal" / "frontend" / "dist"
)


def check(label: str, root: Path) -> int:
    """检查一个目录，返回孤儿数量（目录不存在返回 0）。"""
    if not root.is_dir():
        print(f"[跳过] {label}：目录不存在（{root}）")
        return 0

    assets = root / "assets"
    total = len([p for p in assets.iterdir() if p.is_file()]) if assets.is_dir() else 0
    orphans = find_orphan_assets(root)

    if not orphans:
        print(f"[OK]   {label}：{total} 个资源，零孤儿")
        return 0

    print(f"[WARN] {label}：{total} 个资源，发现 {len(orphans)} 个孤儿")
    for o in orphans:
        try:
            size_kb = o.stat().st_size // 1024
        except OSError:
            size_kb = 0
        print(f"         · {o.name}（{size_kb} KB）")
    print("       这些文件不会被加载，但占空间；")
    print("       若怀疑「改了没生效」，先 npm run build 再部署。")
    return len(orphans)


def main() -> int:
    ap = argparse.ArgumentParser(description="检查前端产物里的孤儿 chunk")
    ap.add_argument(
        "--path",
        type=Path,
        action="append",
        default=None,
        help="要检查的产物目录（可重复）；不给则查源码树 + 运行目录",
    )
    ap.add_argument("--both", action="store_true", help="明确查两处（默认行为）")
    args = ap.parse_args()

    if args.path:
        targets = [(str(p), p) for p in args.path]
    else:
        targets = [
            ("源码 dist", DEFAULT_SRC),
            ("运行目录", DEFAULT_DEPLOY),
        ]

    # 如果源码树没有显式产物，退回自动定位（打包态下 _MEIPASS）
    if not args.path and not DEFAULT_SRC.is_dir():
        found = find_frontend_dist()
        if found:
            targets = [("自动定位", Path(found))]

    print("=" * 60)
    total_bad = 0
    for label, root in targets:
        total_bad += check(label, root)
    print("=" * 60)

    if total_bad:
        print(f"结论：发现 {total_bad} 个孤儿 chunk")
        return 1
    print("结论：干净")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())