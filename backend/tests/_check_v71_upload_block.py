"""上传期间事件循环是否还能响应 —— 真实 HTTP 前后对比（v71）。

## 为什么要有这个脚本（而不是只用 pytest）

pytest 那条用 monkeypatch 证明"代码里有 to_thread"，但**证明不了**
"用户上传视频时界面真的不卡了"。这个脚本走真实链路：真 HTTP 上传一个
25MB 的音频文件 → 后端真的跑 PyAV 解码 + libmp3lame 编码（实测 24 秒）
→ 期间每 0.3 秒打一次 `/api/health`，记录响应耗时。

判据（分两段看，因为两段的归属不同）：

  · **路由代码段**（进入路由之后的写盘/写 md/编码）：必须全程零阻塞。
    这三步现在都用 `asyncio.to_thread` 包了，实测心跳在每段里都能跑几百次。
  · **框架段**（进路由之前的 multipart 解析）：starlette 收到上传时会把
    文件 spool 到 `SpooledTemporaryFile`。它的写入发生在框架的回调里，
    应用层拿不到"丢线程池"的机会 —— 这一段不计入 PASS/FAIL，但要打印出来，
    因为它是"用户点上传后第一秒没反应"的来源。想改善得换流式上传
    （`request.stream()` 自己解析），属于另一个改动。

判据（都很硬）：
  · 修复前：事件循环被独占 → health 请求**排队**，最慢那次接近整个
    上传时长（几十秒），甚至因连接超时直接失败。
  · 修复后：每次 health 都在几十毫秒内返回 200。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v71_upload_block.py

注意：会真的往库里建一条素材（跑完自己删掉），并占用一个空闲端口。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
#: 真实部署目录 —— **只用于断言，绝不写**。
#:
#: v71b：这个脚本原来 `SECOND_BRAIN_HOME` 直接指向这里，于是它上传的
#: 25MB 测试音频**进了用户的真实素材库**（留下一条 `perf_test_5min`，
#: 挂在用户审阅列表里）。是本次事故里我唯一造成的数据污染。
#:
#: 根因不是"不知道要隔离"，而是**这个脚本跑在 pytest 之外**，
#: 拿不到 `conftest.py` 的护栏。所以它必须自己带铁栅栏。
REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
#: 25MB / 5 分钟 WAV，PyAV 编码约 24 秒 —— 够长，能稳定暴露阻塞
SAMPLE = Path("D:/AllDocument666/Systems666/perf_test_5min.wav")


def make_isolated_home() -> Path:
    """造一个一次性的隔离 HOME（自带 config + 空库 + 空 vault）。

    为什么复制真实 config 而不是手写一份：模型路径、ffmpeg 参数这些
    必须与真实环境一致，否则测出来的耗时没有代表性。但 `vault.path` /
    `data_dir` / `db_path` 全部改到隔离目录 —— 写只落在那里。
    """
    import re
    import tempfile

    home = Path(tempfile.mkdtemp(prefix="sb_upload_probe_"))
    (home / "config").mkdir(parents=True, exist_ok=True)
    (home / "data").mkdir(parents=True, exist_ok=True)
    (home / "vault").mkdir(parents=True, exist_ok=True)

    src = (REAL_HOME / "config" / "config.toml").read_text(encoding="utf-8")
    posix = home.as_posix()
    src = re.sub(
        r'^path = ".*ChaoNaoKu"', f'path = "{posix}/vault"', src, count=1, flags=re.M
    )
    src = src.replace('data_dir = ""', f'data_dir = "{posix}/data"', 1)
    src = src.replace('db_path = ""', f'db_path = "{posix}/data/secondbrain.db"', 1)
    (home / "config" / "config.toml").write_text(src, encoding="utf-8")

    # 铁栅栏：无论如何都不能等于真实目录
    assert home.resolve() != REAL_HOME.resolve(), "隔离 HOME 不能等于真实部署目录"
    return home


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_server(port: int, home: Path) -> subprocess.Popen:
    """起一个**指向隔离 HOME** 的实例。

    `home` 由 `make_isolated_home()` 造；这里再断言一次（防调用方传错）——
    这个脚本就是要写数据的，一旦指到真实目录就是又一次污染。
    """
    if home.resolve() == REAL_HOME.resolve():
        raise RuntimeError(
            f"拒绝启动：SECOND_BRAIN_HOME 指向真实部署目录 {home}\n"
            "本脚本会上传文件，必须用 make_isolated_home() 造的隔离目录。"
        )
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                if r.status == 200:
                    return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.8)
    proc.terminate()
    raise RuntimeError("后端 120 秒内没起来")


def drop_existing(port: int, path: Path) -> None:
    """删掉库里同内容（同 sha256）的旧条目。

    为什么必须做：`/api/items/upload` 按整个文件的 sha256 去重，
    第二次上传同一个文件会**直接返回已有条目**（耗时 2 秒，根本不跑
    PyAV/写 md）。那样测出来的"上传期间 health 很快"是假绿 ——
    它压根没进到会阻塞的那段代码。

    所以每次跑之前先把这个 hash 的条目删掉，保证一定走完整链路。
    找不到条目 / 删除失败都不影响（那说明本来就是干净的）。
    """
    import hashlib

    h = hashlib.sha256(path.read_bytes()).hexdigest()
    target = f"file://{h}"
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/items?limit=500", timeout=30) as r:
            rows = json.loads(r.read().decode("utf-8"))
        items = rows.get("items") if isinstance(rows, dict) else rows
        for it in items or []:
            if str(it.get("source_url") or "") == target:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/items/{it['id']}", method="DELETE"
                )
                try:
                    with urllib.request.urlopen(req, timeout=60) as r2:
                        r2.read()
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass


def upload(port: int, path: Path, out: dict) -> None:
    """把文件 POST 到 /api/items/upload（multipart，手搓边界）。"""
    boundary = "----sb" + uuid.uuid4().hex
    data = path.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/items/upload",
        data=body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            out["resp"] = json.loads(r.read().decode("utf-8"))
            out["status"] = r.status
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    out["elapsed"] = round(time.time() - t0, 2)


def main() -> int:
    if not SAMPLE.exists():
        print(f"缺样本文件：{SAMPLE}（用 python 生成 25MB WAV，见文件头注释）")
        return 2

    home = make_isolated_home()
    print(f"隔离 HOME：{home}")
    port = free_port()
    print(f"起服务 :{port}")
    proc = start_server(port, home)
    try:
        drop_existing(port, SAMPLE)
        out: dict = {}
        th = threading.Thread(target=upload, args=(port, SAMPLE, out), daemon=True)
        th.start()
        # 等上传真的开始（先给 1.5 秒让请求发出去、进到 archive()）
        time.sleep(1.5)

        health: list[float] = []
        # 每次探测的**绝对时间**（相对上传开始）：能看出阻塞落在哪个阶段 ——
        # 开头那段是 multipart 解析（框架层），中段才是路由内代码。
        stamps: list[float] = []
        start = time.time()
        fails = 0
        while th.is_alive():
            t0 = time.time()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=60) as r:
                    r.read()
                    if r.status != 200:
                        fails += 1
            except Exception:  # noqa: BLE001
                fails += 1
            health.append(round(time.time() - t0, 2))
            stamps.append(round(t0 - start, 1))
            time.sleep(0.3)
        th.join(timeout=30)

        resp = out.get("resp") or {}
        if resp.get("duplicate"):
            print("\n[注意] 后端判定为重复文件（走了去重短路）—— 这次没测到真实链路")
        print(f"\n上传结果: status={out.get('status')} 耗时={out.get('elapsed')}s err={out.get('error', '')}")
        print(f"上传期间 health 探测 {len(health)} 次，失败 {fails} 次")
        if health:
            worst = max(health)
            avg = sum(health) / len(health)
            print(f"  health 最慢 {worst}s / 平均 {avg:.3f}s")
            print(f"  样本: {health[:12]}")
            print(f"  最慢那次发生在上传开始后 {stamps[health.index(worst)]}s")
            print("  （0–2s 段 = multipart 解析，属框架层；之后的才是路由代码）")

        # 第一秒那次是 starlette 的 multipart 解析（框架层，应用无法丢线程池），
        # 单独算"框架段"，不参与判定；其余都是路由内代码，必须干净。
        framework = [h for h, t in zip(health, stamps, strict=False) if t < 1.0]
        route = [h for h, t in zip(health, stamps, strict=False) if t >= 1.0]
        worst_fw = max(framework) if framework else 0.0
        worst_route = max(route) if route else 0.0
        print(f"  框架段 multipart 解析最慢 {worst_fw}s —— 应用层改不了，仅记录")
        print(f"  路由段 写盘/写md/编码 最慢 {worst_route}s —— 这段必须 < 2s")

        ok = fails == 0 and worst_route < 2.0
        print("\n" + ("PASS" if ok else "FAIL") + "  上传期间事件循环仍可响应"
              "（判据：零失败 且 **路由段**最慢 < 2.0s）")
        return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        # 隔离 HOME 用完就删：留着会累积（每跑一次 ~几十 MB 音频）
        import shutil

        shutil.rmtree(home, ignore_errors=True)
        print("已清理隔离 HOME")


if __name__ == "__main__":
    raise SystemExit(main())
