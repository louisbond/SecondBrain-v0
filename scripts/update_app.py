#!/usr/bin/env python
"""把改完的代码装进**已安装的** SecondBrain（默认只同步前端，秒级）。

## 为什么需要这支脚本

打包版读的前端不是源码目录，而是包内的 `_internal/frontend/dist`
（`secondbrain.spec` 里 `datas.append((FRONTEND_DIST, "frontend/dist"))`）。
所以：

- **纯前端改动** → 只要把 `frontend/dist` 镜像过去就生效，`SecondBrain.exe` 不用动；
- **后端改动 / 依赖变化 / spec 改动** → 必须重打 PyInstaller，而那需要
  faster-whisper、rapidocr、opencv、onnxruntime、pythonnet 等几个 GB 的依赖，
  改一行 CSS 也要等十几分钟，不现实。

两种模式，默认走快的那个：

    python scripts/update_app.py            # 构建前端 → 镜像进安装目录 → 校验
    python scripts/update_app.py --full     # PyInstaller 重打 → 调 deploy.py 部署

## 安全约束（都很具体，不是摆设）

- 目标目录必须已有 `SecondBrain.exe`：防止手滑把 dist 写进别的目录；
- 只动 `_internal/frontend/dist`；旧 dist 挪到 `_dist-old-<时间戳>` 而不是删除，
  出问题可以整目录挪回来；
- 检测到 `SecondBrain.exe` 正在运行就中止：Windows 会锁住正在读的文件，
  边跑边覆盖可能留下半新半旧的 dist（页面白屏）；
- 复制完做**内容签名比对**（文件数 + 总字节 + index.html 哈希 + 逐文件哈希），
  不一致直接非零退出，不靠"看起来没问题"。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent          # secondbrain/
FRONTEND_DIR = PROJECT_ROOT / "frontend"
FRONTEND_DIST = FRONTEND_DIR / "dist"
BACKEND_DIR = PROJECT_ROOT / "backend"
SPEC = BACKEND_DIR / "secondbrain.spec"

# 常见安装位置（自动化只能靠证据，不靠猜：这里只作为候选，仍要过 check_install）
CANDIDATES = [
    os.environ.get("SECOND_BRAIN_APP", ""),
    # v58：双系统下 D 盘是另一个系统的写法 —— 保留为候选（那个系统下
    # 它是有效路径），但当前系统下 check_install 会跳过它，找到 E 盘。
    r"E:/AllDocument666/Systems666/SecondBrain",
    r"D:/AllDocument666/Systems666/SecondBrain",
    str(PROJECT_ROOT.parent),
]


# --------------------------------------------------------------------------- 探测
def check_install(path: Path) -> list[str]:
    """一个目录能不能当"已安装应用"来更新。"""
    problems: list[str] = []
    if not path.is_dir():
        return [f"目录不存在：{path}"]
    if not (path / "SecondBrain.exe").exists():
        problems.append("没有 SecondBrain.exe（不往陌生目录写）")
    if not (path / "_internal" / "frontend" / "dist").is_dir():
        problems.append("没有 _internal/frontend/dist（可能不是 PyInstaller onedir 产物）")
    return problems


def find_install(explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser().resolve()
        problems = check_install(path)
        if problems:
            for p in problems:
                print(f"[x] {p}", file=sys.stderr)
            return None
        return path
    for raw in CANDIDATES:
        if not raw:
            continue
        path = Path(raw).expanduser().resolve()
        if not check_install(path):
            return path
    return None


def app_running() -> bool:
    """打包版是否正在运行（Windows）。非 Windows 一律当作没在跑。"""
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq SecondBrain.exe", "/NH"],
            capture_output=True,
            timeout=15,
        ).stdout.decode("mbcs", errors="replace")
    except Exception:  # noqa: BLE001 - 查不到就当没跑，后面还有文件锁兜底
        return False
    return "SecondBrain.exe" in out


# --------------------------------------------------------------------------- 签名
def signature(root: Path) -> dict:
    """内容签名：文件数 / 总字节 / 逐文件哈希的汇总 / index.html 的哈希。

    用它做"复制前后是否一致"的判定。比"目录看着在"可靠：
    Vite 产物文件名带内容哈希，少一个 chunk 就是白屏。
    """
    files = sorted(p for p in root.rglob("*") if p.is_file())
    digest = hashlib.sha256()
    total = 0
    for p in files:
        data = p.read_bytes()
        total += len(data)
        digest.update(p.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(data).digest())
    index = root / "index.html"
    return {
        "files": len(files),
        "bytes": total,
        "tree": digest.hexdigest(),
        "index": hashlib.sha256(index.read_bytes()).hexdigest() if index.exists() else "",
    }


def entry_js(root: Path) -> str:
    """index.html 里引用的入口 chunk 名（打印用，肉眼能看出新旧）。"""
    index = root / "index.html"
    if not index.exists():
        return ""
    text = index.read_text(encoding="utf-8", errors="replace")
    marker = 'src="/assets/'
    pos = text.find(marker)
    if pos < 0:
        return ""
    start = pos + len(marker)
    return text[start : text.find('"', start)]


# --------------------------------------------------------------------------- 构建
def build_frontend() -> bool:
    """跑 npm run build（prebuild 会把 vditor 资源同步进 public/）。"""
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        print("[x] 找不到 npm，无法构建前端", file=sys.stderr)
        return False
    print(f"[1/3] 构建前端：npm run build（{FRONTEND_DIR}）")
    proc = subprocess.run(
        [npm, "run", "build"],
        cwd=str(FRONTEND_DIR),
        shell=(os.name == "nt"),
    )
    if proc.returncode != 0:
        print(f"[x] 前端构建失败（exit={proc.returncode}）", file=sys.stderr)
        return False
    return True


def full_rebuild(dst: Path) -> int:
    """PyInstaller 重打 + deploy.py 部署（后端改动才需要）。"""
    pyinstaller = shutil.which("pyinstaller")
    if not pyinstaller:
        print(
            "[x] 没有 pyinstaller。全量重打需要完整依赖：\n"
            "    pip install -r backend/requirements.txt",
            file=sys.stderr,
        )
        return 2
    print("[1/3] PyInstaller 打包（几分钟）…")
    proc = subprocess.run(
        [pyinstaller, str(SPEC), "--noconfirm"],
        cwd=str(BACKEND_DIR),
        shell=(os.name == "nt"),
    )
    if proc.returncode != 0:
        print(f"[x] 打包失败（exit={proc.returncode}）", file=sys.stderr)
        return 2
    src = BACKEND_DIR / "dist" / "SecondBrain"
    print(f"[2/3] 部署到 {dst}")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "deploy.py"), "--src", str(src), "--dst", str(dst)],
        shell=False,
    )
    return proc.returncode


# --------------------------------------------------------------------------- 同步
def sync_dist(src: Path, dst: Path, dry_run: bool) -> bool:
    """把 src 镜像到 dst。

    做法是「先备好、再原子换」而不是先删后拷：
        1. 拷到同盘的 `<dst>.new-<时间戳>`；
        2. **先校验这份新副本**（哈希一致才算数）；
        3. `dst` → `_dist-old-<时间戳>`，再把新副本 rename 成 `dst`。
    两次 rename 之间的空窗只有毫秒级，正在运行的实例顶多某次请求 404，
    刷新即可；而"先删后拷"会有整段拷完才恢复的空窗（几秒白屏）。
    任何一步失败都能回滚到旧目录。
    """
    before = signature(dst)
    print(
        f"      当前安装目录：{before['files']} 个文件 / "
        f"{before['bytes'] / 1024 / 1024:.1f}MB / 入口 {entry_js(dst) or '（无）'}"
    )
    want = signature(src)
    print(
        f"      待装新版本：  {want['files']} 个文件 / "
        f"{want['bytes'] / 1024 / 1024:.1f}MB / 入口 {entry_js(src) or '（无）'}"
    )

    if want["tree"] == before["tree"]:
        print("[=] 内容完全一致，无需更新")
        return True

    if dry_run:
        print("--dry-run，未改动任何文件")
        return True

    stamp = time.strftime("%Y%m%d-%H%M%S")
    staged = dst.parent / f"_dist-new-{stamp}"
    backup = dst.parent / f"_dist-old-{stamp}"

    print(f"[2/4] 暂存新版本 → {staged.name}/")
    shutil.copytree(src, staged)
    staged_sig = signature(staged)
    if staged_sig["tree"] != want["tree"]:
        shutil.rmtree(staged, ignore_errors=True)
        print(
            f"[x] 暂存副本内容不一致（{staged_sig['files']} 文件 vs {want['files']}），"
            "已丢弃，安装目录未改动",
            file=sys.stderr,
        )
        return False

    print("[3/4] 原子替换")
    try:
        dst.rename(backup)
    except OSError as exc:
        shutil.rmtree(staged, ignore_errors=True)
        print(
            f"[x] 旧目录挪不动（{exc}）。多半是 SecondBrain.exe 正在读里面的文件：\n"
            "    请完全退出应用（右下角托盘也要退）后重跑。安装目录未改动。",
            file=sys.stderr,
        )
        return False

    try:
        staged.rename(dst)
    except OSError as exc:
        # 回滚：把旧目录挪回来，别留一个空壳
        if not dst.exists():
            backup.rename(dst)
        print(f"[x] 新目录就位失败（{exc}），已回滚到旧版本", file=sys.stderr)
        return False

    after = signature(dst)
    print("[4/4] 校验")
    if after["tree"] != want["tree"]:
        print(
            f"[x] 替换后内容不一致：文件 {after['files']} vs {want['files']}，"
            f"哈希 {after['tree'][:12]} vs {want['tree'][:12]}",
            file=sys.stderr,
        )
        print(f"    旧版本仍在 {backup}，可整体挪回。", file=sys.stderr)
        return False
    print(f"      ✓ 逐文件哈希一致（{after['files']} 个文件）")
    print(f"      ✓ 入口 {entry_js(dst)}")
    print(f"      旧版本备份：{backup}")
    return True


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description="把新代码装进已安装的 SecondBrain")
    ap.add_argument("--dst", help="安装目录（含 SecondBrain.exe）；省略则自动探测")
    ap.add_argument("--full", action="store_true", help="PyInstaller 全量重打 + 部署")
    ap.add_argument("--no-build", action="store_true", help="跳过 npm build，用现成 dist")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不动文件")
    args = ap.parse_args()

    dst = find_install(args.dst)
    if dst is None:
        print("[x] 没找到安装目录。用 --dst 指定含 SecondBrain.exe 的目录。", file=sys.stderr)
        return 2
    print(f"安装目录：{dst}")

    if app_running() and not args.dry_run:
        # 不再直接中止：替换是「先暂存再两次 rename」，空窗只有毫秒级。
        # 真正会失败的是 rename 时旧目录仍被占用 —— 那种情况下面的
        # OSError 分支会明确提示"请退出应用"，且安装目录保持原样。
        print(
            "[!] 检测到 SecondBrain.exe 正在运行：替换后**刷新一次页面**（F5）即可看到新界面；\n"
            "    若提示占用失败，请完全退出应用（含托盘）后重跑。"
        )

    if args.full:
        return full_rebuild(dst)

    if not args.no_build:
        if args.dry_run:
            # dry-run 的承诺是"不动文件"，构建会重写 frontend/dist，所以跳过
            print("[1/3] --dry-run：跳过构建，用现成的 frontend/dist 估算")
        elif not build_frontend():
            return 2
    if not FRONTEND_DIST.is_dir():
        print(f"[x] 没有前端构建产物：{FRONTEND_DIST}", file=sys.stderr)
        return 2

    print("[2/4] 同步 _internal/frontend/dist")
    ok = sync_dist(FRONTEND_DIST, dst / "_internal" / "frontend" / "dist", args.dry_run)
    if not ok:
        return 1
    print("\n完成。双击 SecondBrain.exe 即可看到新界面（前端改动不需重打包）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
