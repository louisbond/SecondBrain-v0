"""把打包产物同步到运行目录（v67）。

**为什么需要脚本**：手工"大小相同就跳过"的复制踩过两次坑：
  1. `index.html` 大小没变但内容变了（引用的 js 文件名不同）→ 跳过 → 界面还是旧的；
  2. 旧版本带 hash 的 js 没有清理，越堆越多，index.html 指着一个过时文件。

所以这里：先清空目标目录 → 再逐文件 md5 比对 → 最后校验入口资源。

跑法：
    python scripts/deploy_dist.py
    python scripts/deploy_dist.py --src backend/dist2/SecondBrain --dest D:/.../SecondBrain
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = PROJECT / "backend" / "dist2" / "SecondBrain"
# v58：原来硬编码 D 盘。用户是**双系统** —— D 是另一个系统的写法，
# 当前系统数据在 E 盘。改成环境变量优先 + 自动探测已安装的 exe。
# 注意：deploy_dist.py 是旧版部署路径，主力是 `deploy.py`；这里只是
# 避免"误用旧脚本时把产物部署到不存在的目录"。
def _find_installed() -> Path:
    env = os.environ.get("SECOND_BRAIN_APP", "").strip()
    if env and Path(env).is_dir():
        return Path(env)
    for drive in "EDFGHIJKLMNOPQRSTUVWXYZ":
        p = Path(f"{drive}:/AllDocument666/Systems666/SecondBrain")
        if (p / "SecondBrain.exe").is_file():
            return p
    return Path("E:/AllDocument666/Systems666/SecondBrain")  # 兜底，不猜错目录也不创建


DEFAULT_DEST = _find_installed()

# 这些目录/文件是**用户数据**，绝不能删（运行目录里与产物同级的）
# v58：不再枚举具体 _old-<时间戳> —— 会过期，用前缀判断（见下方清理逻辑）
KEEP = {"data", "logs", "config", "vault", ".workbuddy"}


def md5_of(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_src_complete(src: Path) -> list[str]:
    """部署**前**校验产物里的前端是自洽的。

    2026-11-26 事故：源码树的 `frontend/dist` 只剩 assets、没有 index.html，
    打包产物照样收进去；deploy 先清空目标 assets 再复制，于是目标
    index.html 引用的 `index-XXXX.js` 被删掉 —— **线上白屏是部署脚本自己
    造成的**，而且旧 index.html 还在，看着像"部署成功"。

    校验必须在"清空目标"之前，否则拦不住。
    """
    problems: list[str] = []
    dist = src / "_internal" / "frontend" / "dist"
    html = dist / "index.html"
    if not html.is_file():
        problems.append(f"缺少 index.html（产物前端不完整）：{html}")
        return problems
    text = html.read_text(encoding="utf-8")
    for ref in re.findall(r'(?:src|href)="(/[^"]+)"', text):
        rel = ref.lstrip("/")
        if rel.startswith(("assets/", "vditor/")) and not (dist / rel).is_file():
            problems.append(f"index.html 引用的资源不存在：{rel}")
    if not (dist / "assets").is_dir() or not any((dist / "assets").iterdir()):
        problems.append("assets/ 是空的")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    args = ap.parse_args()
    src, dest = args.src, args.dest

    if not (src / "SecondBrain.exe").exists():
        print(f"[FAIL] 产物不存在：{src}/SecondBrain.exe")
        return 1

    problems = check_src_complete(src)
    if problems:
        print("[FAIL] 产物前端不完整，**目标目录未做任何改动**：")
        for item in problems:
            print(f"  · {item}")
        print("  先在前端目录跑 npm run build，再重新打包。")
        return 1

    # ---------------------------------------------------------------
    # 先清掉目标端的前端 assets（v70n，用户 2026-11-24）
    #
    # 原来只做"增量复制"，**不删旧文件**。Vite 每次构建文件名带内容 hash，
    # 于是 `_internal/frontend/dist/assets/` 越积越多：
    #   index-1ERm8SFh.js / index-1y8508MO.js / index-4JSqdgld.js / ...
    # 实测部署目录里同时躺着 5+ 个版本的入口 js。
    #
    # 后果：WebView2 会缓存自己加载过的旧 js，用户重启后仍跑旧界面 ——
    # 表现为"你改了个啥呀，我怎么还是老样子"，而 index.html 明明指向新文件。
    #
    # 只清 assets 目录（里面全是带 hash 的构建产物，删掉必然会被新构建补齐），
    # 不碰其他目录，避免误删 models/ 之类的数据。
    # ---------------------------------------------------------------
    fe_assets = dest / "_internal" / "frontend" / "dist" / "assets"
    if fe_assets.is_dir():
        olds = [p for p in fe_assets.iterdir() if p.is_file()]
        if olds:
            for old in olds:
                try:
                    old.unlink()
                except OSError:
                    pass  # 被占用就留着，下面照样会覆盖同名新文件
            print(f"[OK] 清理旧前端资源 {len(olds)} 个（避免 WebView2 跑缓存里的旧 js）")

    copied = skipped = 0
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
    print(f"[OK] 复制 {copied} 个文件，跳过 {skipped} 个（内容相同）")

    # 校验前端入口引用的资源存在（这是两次事故的共同症状）
    dist = dest / "_internal" / "frontend" / "dist"
    html = dist / "index.html"
    if html.exists():
        text = html.read_text(encoding="utf-8")
        miss = [
            r.lstrip("/")
            for r in re.findall(r'(?:src|href)="(/[^"]+)"', text)
            if r.lstrip("/").startswith(("assets/", "vditor/"))
            and not (dist / r.lstrip("/")).exists()
        ]
        if miss:
            print(f"[FAIL] index.html 引用的资源缺失：{miss}")
            return 1
        m = re.search(r'src="(/assets/index-[A-Za-z0-9_-]+\.js)"', text)
        if m:
            print(f"[OK] 入口 js: {m.group(1)}")

    # 校验两个繁转简引擎的资产都在
    for label, p in (
        ("zhconv 字典", dest / "_internal" / "zhconv" / "zhcdict.json"),
        ("zhconv-rs 扩展", dest / "_internal" / "zhconv_rs_opencc"),
    ):
        print(f"[{'OK' if p.exists() else 'WARN'}] {label}: {p}")

    print(f"[OK] 部署完成 → {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())