"""验证 exe 层面的库级锁：两个实例指向**同一个库**，第二个必须被拒。

这是 912a6b5 的核心承诺，必须端到端验证 —— 单测只验了 `SingleInstance`
本身，没验"exe 真的会检查它"。

## 两个必须做对的地方（都踩过）

1. **必须用隔离库**。第一版把 `SECOND_BRAIN_HOME` 指向真实运行目录，
   跑测试时会去碰用户的真实数据。用 `make_isolated_home` 造独立 home。

2. **必须确认实例1真的拿到锁了再开实例2**。第一版只 `sleep 60` 然后看
   `poll() is None`（进程还活着）—— 但"进程活着"不等于"已经持有锁"，
   更不等于"服务起来了"。如果实例1 卡在启动中途，实例2 反而可能拿到锁，
   于是测出"锁没生效"的假红。改成**轮询 health 200** 作为就绪判据。
"""

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_isolation import make_isolated_home

RUN = Path("D:/AllDocument666/Systems666/SecondBrain")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_health(port: int, timeout_s: int = 120) -> bool:
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with op.open(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


# 隔离 home：复制真实 config，但 vault / data / db 全指向临时目录
home = make_isolated_home("sb_dblock_")
(home / "config").mkdir(exist_ok=True)
shutil.copy2(home / "config.toml", home / "config" / "config.toml")

env = os.environ.copy()
env["SECOND_BRAIN_HOME"] = str(home)
env["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")
# 代理变量会让 Start-Process / Popen 在部分环境下报字典冲突，清掉
for k in list(env):
    if k.lower() in ("http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)

p1 = free_port()
p2 = free_port()
print(f"隔离库: {home.name}")
print(f"实例1 端口 {p1}，实例2 端口 {p2}（同一个库）")

a = subprocess.Popen(
    [str(RUN / "SecondBrain.exe"), "--no-browser", "--port", str(p1)],
    cwd=str(RUN), env=env, stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT, text=True, errors="replace",
)
try:
    print(f"  实例1 PID={a.pid} 启动，等 health 200…")
    if not wait_health(p1):
        print("  FAIL  实例1 没起来，测不了锁")
        raise SystemExit(1)
    print("  实例1 就绪（health 200）—— 此刻它确实持有库锁")

    b = subprocess.Popen(
        [str(RUN / "SecondBrain.exe"), "--no-browser", "--port", str(p2)],
        cwd=str(RUN), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, errors="replace",
    )
    print(f"  实例2 PID={b.pid} 启动，等 90 秒看是否被拒…")
    try:
        b_code = b.wait(timeout=90)
        b_alive = False
    except subprocess.TimeoutExpired:
        b_alive = True
        b_code = None

    print(f"  实例2 存活: {b_alive}   退出码: {b_code}")

    if b_alive:
        print("  FAIL  实例2 也活着 —— 库级锁没拦住（两个 writer 会互相覆盖）")
        print("        （注意：先确认实例1 此刻 health 是否仍 200）")
    else:
        out = b.stdout.read() if b.stdout else ""
        print("  --- 实例2 输出 ---")
        for line in (out or "").splitlines()[:12]:
            print("   ", line)
        if b_code == 2:
            print("\n  PASS  实例2 被库级锁拒绝（退出码 2）")
        else:
            print(f"\n  NOTE  实例2 退出但码={b_code}（预期 2）")
finally:
    for x in (a,):
        x.terminate()
        try:
            x.wait(timeout=10)
        except Exception:
            x.kill()
