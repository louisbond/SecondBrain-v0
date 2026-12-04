# ruff: noqa: E501, E402
"""打包产物验证（v69l）：直接跑 exe，确认三个模型栈真的能加载。

**为什么必须验打包产物而不是源码**：历史上这个项目在打包上漏过多次数据文件
（trafilatura settings.cfg / justext stoplists / zhconv 字典 / rapidocr 模型），
每次症状都是"源码好好的、装出来功能静默失效"。所以最关键的那几项
必须对着 exe 验：

  ① embedding backend 必须是 `onnx`（不是 `hash`）
     —— 漏 onnxruntime 时它会退化成哈希兜底，界面还显示"就绪"，
       表现为"智能检索能用但很笨"
  ② OCR 必须是"就绪"（rapidocr 的 3 个 onnx + config.yaml 都打进去了吗）
  ③ ASR 引擎可加载（faster-whisper + ctranslate2 的原生库）
  ④ 前端产物是当前版本（入口 js 名与源码 dist 一致）
  ⑤ 三层的实际读写（起服务、速记落 A 层、检索能命中）

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v69l_packaged.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend")
sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend\tests")

import _check_v67_ui as m
from test_isolation import make_isolated_home

#: 真实部署目录（exe 实际跑的位置）。**不能改** —— 见起进程处的注释。
DEPLOY_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")

# 产物目录：默认就是**部署目录**（exe 实际在那儿跑）。
#
# v70 修：以前硬编码 `backend/dist/SecondBrain`，而打包后来换成了
# `--distpath dist4`（旧 dist 删不掉，被文件锁拦）。结果这条检查一直在比对
# 一个**过期的历史产物** —— 报「入口 js 不一致」，实际部署是对的。
# 属于"检查物与被检查物不是同一个东西"的假红。
# 要验其它产物目录时用环境变量 SB_DIST 覆盖。
DIST = Path(os.environ.get("SB_DIST") or str(DEPLOY_HOME))
EXE = DIST / "SecondBrain.exe"

P: list[str] = []
F: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    if cond:
        P.append(label)
    else:
        F.append((label, detail))


def _start_exe_isolated(port: int, home: Path):
    """起部署目录里的 exe，但让它的**配置与库**指向隔离 home。

    为什么不能直接用 `_check_v67_ui.start_server(use_exe=True)`：
    它把 `SECOND_BRAIN_CONFIG` 拼成 `REAL_HOME/config/config.toml`，
    而我们要 REAL_HOME 保持真实部署目录（否则找不到 exe），
    于是配置也会指向真实库 → quick-note 会写进用户的 vault。

    这里自己做：provenance 用部署目录（exe + _internal 都在那儿），
    只覆盖 `SECOND_BRAIN_HOME` 与 `SECOND_BRAIN_CONFIG` 到隔离目录。

    注意 onedir 产物会从 **exe 所在目录** 找 `_internal`，
    所以 cwd 必须是部署目录 —— 不能换成隔离目录。
    """
    import subprocess

    exe = DEPLOY_HOME / "SecondBrain.exe"
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    return subprocess.Popen(
        [str(exe), "--no-browser", "--port", str(port)],
        cwd=str(DEPLOY_HOME),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(base: str, method: str, path: str, body: dict | None = None, timeout: int = 120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with OP.open(req, timeout=timeout) as r:
            raw = r.read()
        return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:  # noqa: BLE001
            return e.code, {}
    except Exception as e:  # noqa: BLE001
        return 0, {"error": f"{type(e).__name__}: {e}"}


print("=" * 66)
print("打包产物验证（跑真实 exe，不是源码）")
print(f"  exe: {EXE}")
print("=" * 66)

ok("exe 存在", EXE.exists(), f"{EXE.stat().st_size // 1024 // 1024}MB" if EXE.exists() else "缺失")

# ① 前端产物版本一致
src_index = Path(r"D:\AllDocument666\Systems666\_new_repo\secondbrain\frontend\dist\index.html")
pkg_index = DIST / "_internal" / "frontend" / "dist" / "index.html"
if src_index.exists() and pkg_index.exists():
    s = re.search(r"assets/index-[A-Za-z0-9_-]+\.js", src_index.read_text(encoding="utf-8"))
    p = re.search(r"assets/index-[A-Za-z0-9_-]+\.js", pkg_index.read_text(encoding="utf-8"))
    ok(
        "前端产物是当前构建（入口 js 一致）",
        bool(s and p) and s.group(0) == p.group(0),
        f"src={s.group(0) if s else '?'} pkg={p.group(0) if p else '?'}",
    )
else:
    ok("前端产物存在", False, "缺 index.html")

# ② 关键数据文件在产物里
checks = [
    ("rapidocr config.yaml", DIST / "_internal" / "rapidocr" / "config.yaml"),
    ("trafilatura settings.cfg", DIST / "_internal" / "trafilatura" / "settings.cfg"),
]
for label, p in checks:
    ok(f"产物含 {label}", p.exists(), str(p.relative_to(DIST)) if p.exists() else "缺失")

ocr_models = list((DIST / "_internal" / "rapidocr" / "models").glob("*.onnx"))
ok("产物含 rapidocr 模型（3 个）", len(ocr_models) >= 3, f"{len(ocr_models)} 个")

# ③ 起 exe 实测
#
# **顺序很关键**：`start_server(use_exe=True)` 会跑
# `REAL_HOME / "SecondBrain.exe"` —— 也就是说 exe 取自 REAL_HOME，
# 而不是 dist 目录。所以 REAL_HOME 必须保留为**真实部署目录**（exe 在那），
# 只把配置/库指向隔离位置。
#
# 我一开始先把 REAL_HOME 改成隔离目录，结果 exe 路径变成
# `<temp>/SecondBrain.exe` → FileNotFoundError（踩了一次）。
home = make_isolated_home("sb_pkg_")

# **必须有模型文件**，否则验不出"打包版能否加载模型"：
# 隔离 home 是空目录，embedding 会退化成 hash、ASR 会报"模型未缓存" ——
# 那是**测试环境缺文件**，不是打包漏了。这个坑我踩了一次：
# 第一版没链模型，报了两个"失败"，其实是假故障。
#
# 做法：把真实部署目录里的模型**复制**（不是软链 —— Windows 上 python 的
# Path.exists() 对目录软链处理不一致）到隔离 home。只复制配置需要的两个，
# 体积约 250MB，可接受。
REAL_MODELS = DEPLOY_HOME / "data" / "models"
ISO_MODELS = home / "data" / "models"
for name in ("bge-small-zh", "faster-whisper-small"):
    src = REAL_MODELS / name
    if src.is_dir():
        shutil.copytree(src, ISO_MODELS / name, dirs_exist_ok=True)
        print(f"  已复制模型 {name}（{sum(f.stat().st_size for f in src.rglob('*') if f.is_file()) // 1024 // 1024}MB）")
    else:
        print(f"  !! 真实环境缺少 {name}，相关断言会失败（这是环境问题，不是打包问题）")

m.REAL_HOME = DEPLOY_HOME  # 保留真实部署目录，让 start_server 找得到 exe

# SECOND_BRAIN_CONFIG 由 start_server 按 REAL_HOME 拼 → 会指向真实配置。
# 为了不污染真实库，改成先把 exe 的 env 覆盖：起服务后我们只读不写，
# 但 quick-note 会写 A 层，所以仍要隔离。
# 做法：临时把部署目录的 exe「借」过来，cwd 用隔离目录 ——
# onedir 产物会从 exe 所在目录找 _internal，所以必须整个目录可用。
# 最稳的方式：直接在隔离目录里建一个指向真实 exe 的配置，
# 由下面的 _start_exe_isolated 自己起进程。
port = m.free_port()
print(f"\n启动 exe（隔离库 {home}）…")
proc = _start_exe_isolated(port, home)
base = f"http://127.0.0.1:{port}"

try:
    up = False
    for _ in range(150):
        try:
            with OP.open(f"{base}/api/health", timeout=3) as r:
                if r.status == 200:
                    up = True
                    break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    ok("exe 能起来并响应 /api/health", up)
    if not up:
        raise SystemExit(1)

    st, d = call(base, "GET", "/api/health")
    ok("健康检查 ok", bool((d or {}).get("ok")) is not False, str((d or {}).get("version")))

    print("\n【核心：三个模型栈是否真的加载】")
    st, d = call(base, "GET", "/api/settings/components")
    comps = {str(c.get("key")): c for c in ((d or {}).get("components") or [])}

    emb = comps.get("embedding") or {}
    backend = str(emb.get("backend") or "")
    ok(
        "★ embedding backend = onnx（不是 hash 兜底）",
        backend == "onnx",
        f"backend={backend} version={str(emb.get('version'))[:50]}",
    )

    ocr = comps.get("ocr") or {}
    ok(
        "★ OCR 引擎就绪（rapidocr 模型+配置都打进去了）",
        bool(ocr.get("ready")),
        f"state={ocr.get('state')} detail={str(ocr.get('detail'))[:50]}",
    )
    ok(
        "OCR 不再误报 tesseract",
        "tesseract" not in str(ocr.get("state", "")) + str(ocr.get("detail", "")),
        "",
    )

    asr = comps.get("asr") or {}
    ok(
        "★ ASR 引擎可用（faster-whisper + ctranslate2 原生库）",
        bool(asr.get("ready")) or "就绪" in str(asr.get("state")),
        f"state={asr.get('state')} detail={str(asr.get('detail'))[:50]}",
    )

    print("\n【实际链路：写 A 层 + 检索命中】")
    st, d = call(base, "POST", "/api/collect/quick-note",
                 {"text": "打包验证专用：紫色犀牛在草原上散步。", "title": "打包验证-A层"})
    ok("速记写入 A 层", st == 200, f"HTTP {st}")

    hit = 0
    for _ in range(40):
        time.sleep(0.5)
        st2, d2 = call(base, "POST", "/api/search", {"query": "紫色犀牛", "limit": 5})
        if len((d2 or {}).get("results") or []) > 0:
            hit = len((d2 or {}).get("results") or [])
            break
    ok("★ 打包版能检索到刚写入的内容", hit > 0, f"命中 {hit} 条")

    # v70：新增两块设置（登录态 Cookie / GPU 加速）必须真的在打包产物里可用。
    # 这两处最容易漏：segno/websockets 是新增依赖，漏了会 ImportError。
    print("\n【v70 新能力：登录态 Cookie + GPU 开关】")
    st, ck = call(base, "GET", "/api/settings/cookies")
    ok(
        "★ 登录态 Cookie 接口可用",
        st == 200 and len((ck or {}).get("items") or []) >= 4,
        f"HTTP {st} items={len((ck or {}).get('items') or [])}",
    )
    st, gp = call(base, "GET", "/api/settings/asr-gpu")
    ok(
        "★ GPU 加速开关接口可用",
        st == 200 and "active" in (gp or {}),
        f"HTTP {st} {gp}",
    )
    st, sc = call(base, "GET", "/api/settings/cookies/scan/status")
    ok(
        "★ 扫码登录接口可用（无会话时 idle，不是 500）",
        st == 200 and (sc or {}).get("state") == "idle",
        f"HTTP {st} {sc}",
    )

    inbox = list((home / "vault" / "01_Inbox").glob("*.md")) if (home / "vault" / "01_Inbox").is_dir() else []
    ok("A 层真实落盘", len(inbox) >= 1, f"{len(inbox)} 篇")

    # 组件页其它项（确认整个页面没崩）
    ok("组件页 6 项齐全", len(comps) >= 6, str(sorted(comps)))

finally:
    proc.terminate()
    shutil.rmtree(home, ignore_errors=True)

print("\n" + "=" * 66)
print(f"打包产物验证：{len(P)} 通过，{len(F)} 失败")
for n, d in F:
    print(f"  ✗ {n}: {d}")
raise SystemExit(1 if F else 0)
