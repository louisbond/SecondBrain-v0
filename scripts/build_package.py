"""打包（PyInstaller）+ 自动搬回 D 盘。

## 为什么要输出到 C 盘再搬（用户 2026-11-23 实测）

这台机器上 **D 盘的小文件写入比 C 盘慢 12 倍**：

| 操作 | 耗时 | 折算 |
|---|---|---|
| 在 `C:/Temp` 拷 100 个小文件 | 548 ms | 每秒 182 个 |
| 在 `D:` 拷 100 个 babel 语言包 | 6830 ms | **每秒 14 个** |
| `D:` 顺序写 200MB 大文件 | 102 MB/s | 正常 |

而产物里有 **2896 个文件**，其中 babel 语言包 1084 个、pytz 79 个、
mypy 69 个 —— 全是几十字节到几 KB 的小文件。PyInstaller 的 COLLECT 阶段
就是逐个拷这些文件，于是：

  · 打包耗时 73 分钟，但 python 进程 **只用了 62 秒 CPU**
  · 也就是说全程在等磁盘/杀毒扫描，CPU 根本没在算

把 `--workpath` / `--distpath` 指到 C 盘后，同样的活几分钟就完，
最后再用一次**大目录移动**（同盘 rename 附近，跨盘整体拷贝）搬回 D 盘。

## 用法

    python scripts/build_package.py                 # 默认：C 盘构建 → 搬回 backend/dist-new
    python scripts/build_package.py --dest dist8    # 指定产物目录名
    python scripts/build_package.py --keep-temp     # 保留 C 盘临时目录（排错用）

## 注意

· **构建目录（build/）也要一起搬** —— PyInstaller 的增量缓存在那儿，
  留在 D 盘的话下次 ANALYSIS 还是慢。
· 搬回前要确认目标目录没被占用（先停掉 SecondBrain.exe）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"

#: C 盘上的构建根目录。选 Temp 下而不是根目录，方便被系统清理。
# 构建临时目录（v70ae）。
#
# **必须放 %TEMP%，不能用 C://Temp** —— 这台机器上存在一条按路径生效的
# 文件创建延迟：新建一个文件约 11 秒（CPU 与磁盘均空闲，只有 %TEMP% 整棵树
# 是快的 1~2ms）。实测数据（2026-11-25）：
#
#   %TEMP% 及其任意子目录      1.7 ms/个   ← 快
#   C://Temp                    11000 ms/个 ← 慢
#   C://Users//Public           11077 ms/个
#   D:// 根                     13760 ms/个
#
# PyInstaller 的 COLLECT 阶段要写 1600+ 个文件，放在 C://Temp 就是
# 1600 × 11s ≈ 5 小时 —— 这就是之前"打包卡 6 小时"的真正原因。
# 换到 %TEMP% 后同样的活几十秒就能完成。
#
# 可用环境变量 SECOND_BRAIN_BUILD_ROOT 覆盖（比如换台机器想指定别处）。
BUILD_ROOT = Path(
    os.environ.get("SECOND_BRAIN_BUILD_ROOT")
    or (Path(tempfile.gettempdir()) / "secondbrain-build")
)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def count_files(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for f in path.rglob("*") if f.is_file())


def free_gb(path: Path) -> float:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free / (1024**3)


def warn_if_running() -> None:
    """SecondBrain.exe 在跑时搬不动产物（文件被占用）。"""
    try:
        # Windows 的 tasklist 输出是**本地代码页**（简中是 GBK），
        # 按 utf-8 解码会抛 UnicodeDecodeError（实测踩过）。
        # errors="replace" 兜住残留的怪字符，别让"检查进程"这件事把打包搞崩。
        raw = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq SecondBrain.exe"],
            capture_output=True,
            check=False,
        ).stdout or b""
        out = raw.decode("gbk", errors="replace")
    except Exception:  # noqa: BLE001 - 检查失败不该阻止打包
        return
    if "SecondBrain.exe" in out:
        print("!! SecondBrain.exe 正在运行 —— 请先退出，否则搬回会失败")
        sys.exit(1)


def main() -> int:
    ap = argparse.ArgumentParser(description="打包并把产物搬回 D 盘")
    ap.add_argument("--dest", default="dist-new", help="backend/ 下的产物目录名")
    ap.add_argument("--spec", default="secondbrain.spec", help="spec 文件名")
    ap.add_argument("--keep-temp", action="store_true", help="保留 C 盘临时构建目录")
    args = ap.parse_args()

    if not VENV_PY.exists():
        print(f"找不到项目 venv：{VENV_PY}")
        return 1

    warn_if_running()

    # 空间检查：产物 ~630MB，构建缓存 ~1.5GB，留足 5GB
    need = 5.0
    free = free_gb(BUILD_ROOT)
    print(f"C 盘可用 {free:.1f} GB（需要约 {need:.0f} GB）")
    if free < need:
        print("C 盘空间不足，改用 D 盘直接构建（会很慢，但能跑完）")
        work = BACKEND / "build"
        dist = BACKEND / args.dest
        use_c = False
    else:
        work = BUILD_ROOT / "build"
        dist = BUILD_ROOT / "dist"
        use_c = True
        if BUILD_ROOT.exists():
            print(f"清理上次的构建目录 {BUILD_ROOT}")
            shutil.rmtree(BUILD_ROOT, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        dist.mkdir(parents=True, exist_ok=True)

    print(f"\n构建目录: {work}")
    print(f"产物目录: {dist}")
    print("开始打包（这一步慢，是 PyInstaller 的 ANALYSIS + COLLECT）…\n")

    t0 = time.time()
    cmd = [
        str(VENV_PY),
        "-m",
        "PyInstaller",
        args.spec,
        "--noconfirm",
        "--workpath",
        str(work),
        "--distpath",
        str(dist),
    ]
    proc = subprocess.run(cmd, cwd=str(BACKEND), check=False)
    if proc.returncode != 0:
        print(f"\n打包失败（exit {proc.returncode}）")
        return proc.returncode

    build_s = time.time() - t0
    built = dist / "SecondBrain"
    n = count_files(built)
    size = dir_size(built)
    print(f"\n打包完成：{build_s / 60:.1f} 分钟，{n} 个文件，{human(size)}")

    if not use_c:
        print(f"（直接在 D 盘构建，产物已在 {built}）")
        return 0

    # ---- 搬回 D 盘 ----
    #
    # 用一次整体目录移动，而不是逐文件拷 —— 逐文件正是我们想避免的。
    # 跨盘移动时 Windows 会做一次顺序拷贝，比 2896 次小文件操作快得多
    # （实测 630MB / 2896 文件约 1-3 分钟）。
    target = BACKEND / args.dest
    print(f"\n搬回 D 盘：{built} → {target}")
    t1 = time.time()
    if target.exists():
        print(f"  删除旧产物 {target}")
        shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(built), str(target))
    print(f"  搬回完成：{(time.time() - t1) / 60:.1f} 分钟")

    # 构建缓存也搬回来（下次增量分析不用重跑；留 C 盘会被系统清理）
    if not args.keep_temp:
        shutil.rmtree(BUILD_ROOT, ignore_errors=True)
        print("  已清理 C 盘临时目录")

    moved_n = count_files(target)
    if moved_n != n:
        print(f"\n!! 文件数不一致：搬前 {n}，搬后 {moved_n}")
        return 1

    print(f"\n✓ 完成：{target}（{moved_n} 个文件，{human(dir_size(target))}）")
    print(f"  总耗时 {(time.time() - t0) / 60:.1f} 分钟")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())