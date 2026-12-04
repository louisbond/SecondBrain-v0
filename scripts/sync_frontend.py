"""把前端构建产物同步进打包目录（v67）。

**为什么单独写一个脚本**：之前部署时用的是"文件大小相同就跳过"的复制逻辑，
结果 `index.html` 因为大小没变（都是 2695 字节）被跳过 —— 但它引用的
JS 文件名变了（`index-DHMLC4xB.js` → `index-vdl9o2U1.js`）。
于是打包目录里 index.html 指着**上一个版本**的 js，用户打开还是旧界面，
看起来像"代码没改"。

这类问题极难自查：文件都在、时间戳也新、页面能打开，就是内容旧。

所以现在：
1. 逐文件用 **md5** 判断是否需要复制（不是比大小）；
2. **删掉源里已经没有的旧 hash 文件**（等价于"清历史残留"，但不整个 rmtree）；
3. 最后校验入口文件引用的 js 确实存在。

## v70av：不再 `shutil.rmtree(dest)`

原来的第一步是**整个删掉目标目录再全量复制**。在这台机器上（AI 执行沙箱
的 IO 延迟，见 MEMORY.md §1）这一步会被 SIGTERM 打断，留下半残目录，
比不同步更糟。

现在改成**按文件名增量**：
- `assets/` 里的文件名带内容 hash，"源里有、目标没有" = 新文件；
- "目标有、源里没有" = 旧版残留，可以安全删。
断点续传天然成立：重跑会跳过已同步的。

跑法：
    python scripts/sync_frontend.py            # 同步到默认运行目录
    python scripts/sync_frontend.py --dist X --dest Y
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = PROJECT / "frontend" / "dist"
# 部署目录由环境变量给；没有就退回项目旁的默认位置。
# 别人的 clone 里这个目录不存在，sync 会明确报错而不是写到开发机路径。
import os as _os
_DEFAULT_HOME = _os.environ.get("SECOND_BRAIN_HOME")
DEFAULT_DEST = (
    Path(_DEFAULT_HOME) / "_internal" / "frontend" / "dist"
    if _DEFAULT_HOME
    else PROJECT.parent.parent / "SecondBrain" / "_internal" / "frontend" / "dist"
)

# 孤儿检测实现放在 `app/core/frontend_path.py`（v71q）。
#
# 原来本文件自己有一份，但打包后的 exe 不带 `scripts/`，
# 运行时想自检就 import 不到，只能靠人记得部署前手工跑。
# 挪进 app 包后两处共用同一份实现。
import sys as _sys  # noqa: E402

_sys.path.insert(0, str(PROJECT / "backend"))
from app.core.frontend_path import find_orphan_assets  # noqa: E402


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    ap.add_argument(
        "--check-orphans",
        action="store_true",
        help="只检查源产物里的孤儿 chunk，不复制（返回码 2 表示有孤儿）",
    )
    args = ap.parse_args()

    src: Path = args.src
    dest: Path = args.dest

    if not (src / "index.html").exists():
        print(f"[FAIL] 前端产物不存在：{src}/index.html（先 npm run build）")
        return 1

    # 0) 孤儿检查（v71o）：源产物里有没有没被引用的旧 hash 文件
    orphans = find_orphan_assets(src)
    if orphans:
        print(f"[WARN] 源产物里有 {len(orphans)} 个没人引用的 chunk：")
        for o in orphans:
            print(f"   · {o.name}（{o.stat().st_size // 1024} KB）")
        print("   它们会被一起同步进运行目录，可能造成「加载旧代码」。")
        print("   建议：删掉它们，或重新 `npm run build`（emptyOutDir 会清空）。")
        if args.check_orphans:
            return 2
    elif args.check_orphans:
        print("[OK] 源产物没有孤儿 chunk")
        return 0

    # 1) 清掉源里已经不存在的旧文件（等价于"清历史 hash 残留"）
    #
    # **不整个 rmtree**（v70av）：在这台机器上 rmtree + 全量复制会被打断，
    # 留下半残目录。按文件名删只动该删的，且天然可续传。
    wanted = {
        p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()
    }
    removed = 0
    if dest.exists():
        for old in list(dest.rglob("*")):
            if not old.is_file():
                continue
            rel = old.relative_to(dest).as_posix()
            if rel not in wanted:
                old.unlink()
                removed += 1
        if removed:
            print(f"[OK] 删除过期文件 {removed} 个（源里已无）")
    dest.mkdir(parents=True, exist_ok=True)

    # 2) 逐文件 md5 比对复制（断点续传：已同步的跳过）
    copied = skipped = 0
    total = len(wanted)
    for path in src.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(src)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and md5_of(target) == md5_of(path):
            skipped += 1
            continue
        shutil.copy2(path, target)
        copied += 1
        print(f"  [{copied + skipped}/{total}] {rel.as_posix()}")
    print(f"[OK] 复制 {copied} 个文件，跳过 {skipped} 个（内容相同）")

    # 3) 校验入口引用的资源真的在
    html = (dest / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="(/[^"]+)"', html)
    missing = []
    for ref in refs:
        rel = ref.lstrip("/")
        if rel.startswith(("assets/", "vditor/")) and not (dest / rel).exists():
            missing.append(rel)
    if missing:
        print(f"[FAIL] index.html 引用了不存在的文件：{missing}")
        return 1

    # 4) 打印入口 js，便于人工核对是不是最新一版
    m = re.search(r'src="(/assets/index-[A-Za-z0-9_-]+\.js)"', html)
    if m:
        entry = m.group(1)
        size = (dest / entry.lstrip("/")).stat().st_size
        print(f"[OK] 入口 js: {entry} ({size} 字节)")
    print(f"[OK] 同步完成 → {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())