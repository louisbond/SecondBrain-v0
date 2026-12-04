"""md 文件存在性判断（v70m）。

## 为什么单独一个模块

`inbox_path` 有两种存法，判断方式不同：

  · **绝对路径** —— 缓存区 `D:/.../data/cache/review/x.md`
  · **相对 vault** —— A 层 `01_Inbox/x.md`

相对路径**不能**直接 `Path(p).exists()`：那依赖进程 cwd。源码下跑测试
（cwd=backend/）与打包后运行（cwd=程序目录）结论不同 —— 这正是
"测试通过但用户看不到"这类假绿的典型来源。

## 谁在用

  · `workbench_service`   —— 审阅区/任务栏的 md_missing 标记
  · `review_service`      —— 核准区三个列表的 md_missing 标记
  · `ingest_service`      —— 采集去重时"死记录"判定

三处必须用同一套规则，否则会出现"审阅区说文件没了、核准区说还在"。
"""

from __future__ import annotations

from pathlib import Path


def resolve_note_path(md_path: str) -> Path | None:
    """把 inbox_path 解析成绝对路径。

    @param md_path 数据库里的 inbox_path（绝对或相对 vault）
    @returns 绝对路径；空值返回 None
    """
    p = str(md_path or "").strip()
    if not p:
        return None
    path = Path(p)
    if path.is_absolute():
        return path
    try:
        from app.core.config import get_config

        return Path(get_config().vault.path) / p
    except Exception:  # noqa: BLE001 - 配不出 vault 就退化成相对 cwd
        return path


def md_exists(md_path: str) -> bool:
    """md 文件是否真的存在。

    空路径一律返回 False —— "没写路径"不能当成"文件在"，
    否则死记录会被当成活的（用户 2026-11-24 报的"源文件已删仍显示已存在"）。
    """
    path = resolve_note_path(md_path)
    if path is None:
        return False
    try:
        return path.is_file()
    except OSError:
        return False
