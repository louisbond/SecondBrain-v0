"""部署前端产物：逐文件比大小 + 校验入口存在 + 0 字节检查（v71i）。

## 为什么要有这个脚本

今天（2026-11-28/29）因为用 bash `cp` 循环复制前端产物，被沙箱写入限流
打断过 **5 次**，每次后果都一样：运行目录留下 0 字节或缺失的 chunk，
用户看到「有几个页面加载不出来」。

`cp` 循环不可靠是这个环境的硬约束。这个脚本用 `shutil.copy2` 单文件
循环，并且复制完**立刻校验**，不合格就明确报错而不是静默留坑。

## 校验四步（少一步都出过事）

1. `index.html` 本身复制成功
2. `index.html` 引用的入口 js **真实存在**（不是"有个同名文件"）
3. 每个文件大小与产物一致（缺失补、不一致覆盖）
4. 运行目录 0 字节文件数 == 0
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

BUILD = Path(sys.argv[1]) if len(sys.argv) > 1 else None
TARGETS = [
    Path("D:/AllDocument666/Systems666/_new_repo/secondbrain/frontend/dist"),
    Path("D:/AllDocument666/Systems666/SecondBrain/_internal/frontend/dist"),
]
if BUILD is None:
    import os
    import tempfile

    BUILD = Path(os.environ.get("TEMP", tempfile.gettempdir())) / "sb-fe-build" / "dist"


def entry_ref(html: str) -> str:
    m = re.search(r"index-[A-Za-z0-9_-]+\.js", html)
    return m.group(0) if m else ""


def deploy(dst: Path) -> list[str]:
    """返回问题列表；空列表表示全部通过。"""
    problems: list[str] = []
    if not BUILD.is_dir():
        return [f"构建产物不存在：{BUILD}"]

    assets_src = BUILD / "assets"
    assets_dst = dst / "assets"
    assets_dst.mkdir(parents=True, exist_ok=True)

    # 1) index.html
    shutil.copy2(BUILD / "index.html", dst / "index.html")
    html = (dst / "index.html").read_text(encoding="utf-8")
    ref = entry_ref(html)
    if not ref:
        problems.append("index.html 里找不到入口 js 引用")

    # 2) 删除运行目录里构建产物没有的旧 chunk（否则某个页面加载旧代码）
    keep = {p.name for p in assets_src.iterdir() if p.is_file()}
    for f in assets_dst.iterdir():
        if f.is_file() and f.name not in keep:
            try:
                f.unlink()
            except OSError as exc:
                problems.append(f"删不掉旧文件 {f.name}：{exc}")

    # 3) 逐文件复制 + 比大小
    for p in assets_src.iterdir():
        if not p.is_file():
            continue
        t = assets_dst / p.name
        try:
            if not t.exists() or t.stat().st_size != p.stat().st_size:
                shutil.copy2(p, t)
        except OSError as exc:
            problems.append(f"复制失败 {p.name}：{exc}")

    # 4) 入口必须真实存在，且非 0 字节
    if ref:
        entry = assets_dst / ref
        if not entry.exists():
            problems.append(f"入口缺失：{ref}")
        elif entry.stat().st_size == 0:
            problems.append(f"入口是 0 字节：{ref}")

    # 5) 0 字节扫描
    zeros = [f.name for f in assets_dst.iterdir() if f.is_file() and f.stat().st_size == 0]
    if zeros:
        problems.append(f"存在 0 字节文件：{zeros}")

    # 6) 入口引用的 chunk 是否都在
    if ref and (assets_dst / ref).exists():
        body = (assets_dst / ref).read_text(encoding="utf-8", errors="replace")
        need = set(re.findall(r'"\./([A-Za-z0-9_-]+\.(?:js|css))"', body))
        missing = sorted(n for n in need if not (assets_dst / n).exists())
        if missing:
            problems.append(f"入口引用的 chunk 缺失：{missing}")

    return problems


def main() -> int:
    print(f"构建产物：{BUILD}")
    total = 0
    for dst in TARGETS:
        problems = deploy(dst)
        label = "源码树" if "secondbrain" in str(dst) else "运行目录"
        n = len(list((dst / "assets").iterdir()))
        if problems:
            print(f"  ✗ {label}（{n} 文件）")
            for p in problems:
                print(f"      · {p}")
            total += len(problems)
        else:
            html = (dst / "index.html").read_text(encoding="utf-8")
            ref = entry_ref(html)
            size = (dst / "assets" / ref).stat().st_size if ref else 0
            print(f"  ✓ {label}（{n} 文件，入口 {ref} {size}B，0 字节 0）")
    if total:
        print(f"\n共 {total} 个问题")
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
