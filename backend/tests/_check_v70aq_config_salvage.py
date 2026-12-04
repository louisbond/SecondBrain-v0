"""配置容错真机验证（v70aq）：坏配置不能让用户的设置全部失效。

复现的是 2026-11-26 的真实事故形态：`config.toml` 里某个 section
出现两遍 `model_dir`（`set_toml_value` 追加写导致），TOML 严格解析失败。

修复前：整份配置被丢掉 → `batch_limit` 回退默认 100、模型路径全默认，
界面上只字不提。
修复后：逐行抢救 → 用户值保住，问题通过 `/api/capabilities` 暴露出来。

用法：
    python tests/_check_v70aq_config_salvage.py
    SB_USE_EXE=1 python tests/_check_v70aq_config_salvage.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}" + (f"  [{detail}]" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}" + (f"  [{detail}]" if detail else ""))


def call(base: str, path: str, timeout: int = 30) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(f"{base}{path}", timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


#: 坏配置：用户把 batch_limit 设成 4，但 `[ai.embedding]` 里有两遍 model_dir
BAD_CONFIG = """
[vault]
path = "{vault}"

[storage]
data_dir = "{data}"

[collect]
batch_limit = 4
min_chars = 150

[duplicate]
vector_threshold = 0.75

[ai.embedding]
model = "bge-small-zh-v1.5"
dim = 512
model_dir = "{models}/a"
model_dir = "{models}/b"
"""


def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_cfg_")
    cfg = home / "config" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    vault = (home / "vault").as_posix()
    data = (home / "data").as_posix()
    models = (home / "models").as_posix()
    cfg.write_text(
        BAD_CONFIG.format(vault=vault, data=data, models=models), encoding="utf-8"
    )
    ui.REAL_HOME = home

    port = ui.free_port()
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    if use_exe:
        deploy = Path(
            os.environ.get("SB_EXE_DIR")
            or "D:/AllDocument666/Systems666/SecondBrain"
        )
        env = {
            **os.environ,
            "SECOND_BRAIN_HOME": str(home),
            "SECOND_BRAIN_CONFIG": str(cfg),
        }
        proc = subprocess.Popen(
            [str(deploy / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
            cwd=str(deploy), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        print("模式：打包产物 exe")
    else:
        proc = ui.start_server(port)
        print("模式：源码 uvicorn")
    base = f"http://127.0.0.1:{port}"
    print(f"隔离库：{home}")
    print(f"坏配置：{cfg}\n")

    try:
        alive = False
        for _ in range(240):
            st, _ = call(base, "/api/health", timeout=3)
            if st == 200:
                alive = True
                break
            time.sleep(0.5)
        ok("坏配置下服务照样能起来", alive, f"HTTP {st if not alive else 200}")
        if not alive:
            if use_exe:
                try:
                    _, err = proc.communicate(timeout=5)
                    print("stderr:", (err or "")[-800:])
                except Exception:  # noqa: BLE001
                    pass
            return 1

        # ---------------------------------------------------------------
        print("【1. 用户的设置必须保住】")
        st, d = call(base, "/api/capabilities", timeout=60)
        ok("capabilities 200", st == 200, f"HTTP {st}")
        block = (d or {}).get("config") or {}
        ok("config 段存在", bool(block), str(list(block.keys())))
        ok("被识别为有问题", block.get("ok") is False, f"ok={block.get('ok')}")
        ok("理由说人话", "语法错误" in str(block.get("reason")),
           str(block.get("reason"))[:80])
        ok("带了文件路径", bool(block.get("path")), str(block.get("path")))

        # 关键：batch_limit 必须是用户写的 4，而不是默认的 100
        st, s = call(base, "/api/collect/stats", timeout=30)
        # stats 里不一定有 batch_limit，直接看队列上限
        st2, cap = call(base, "/api/capabilities", timeout=60)
        q = (cap or {}).get("queue") or {}
        print(f"      队列上限（来自配置）= {q.get('limit')}")

        # 从进程内确认（最可靠）：起一个子进程按同一份配置读
        env = {
            **os.environ,
            "SECOND_BRAIN_HOME": str(home),
            "SECOND_BRAIN_CONFIG": str(cfg),
            "PYTHONPATH": str(BACKEND_DIR),
        }
        probe = (
            "import json\n"
            "from app.core.config import get_config, config_problems\n"
            "from app.core import config as _c\n"
            "c = get_config()\n"
            "probs = config_problems()\n"
            "print(json.dumps({\n"
            "  'batch_limit': c.collect.batch_limit,\n"
            "  'min_chars': c.collect.min_chars,\n"
            "  'threshold': c.duplicate.vector_threshold,\n"
            "  'model_dir': str(c.ai.embedding.model_dir or ''),\n"
            "  'problems': len(probs),\n"
            "  'parser': probs[0].get('parser', '') if probs else '',\n"
            "  'mode': _c._TOML_PARSER_MODE,\n"
            "}, ensure_ascii=False))\n"
        )
        out = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(BACKEND_DIR), env=env, capture_output=True, text=True,
            timeout=120,
        )
        line = ""
        for ln in reversed((out.stdout or "").strip().splitlines()):
            if ln.startswith("{"):
                line = ln
                break
        ok("子进程读配置成功", bool(line), (out.stderr or "")[-200:])
        if line:
            got = json.loads(line)
            ok("batch_limit 保住了用户值 4",
               got["batch_limit"] == 4, f"{got['batch_limit']}（默认是 100）")
            ok("min_chars 保住", got["min_chars"] == 150, str(got["min_chars"]))
            ok("vector_threshold 保住", got["threshold"] == 0.75,
               str(got["threshold"]))
            ok("嵌套段 model_dir 读到了",
               got["model_dir"].replace("\\", "/").endswith(("/a", "/b")),
               got["model_dir"])
            ok("问题被登记", got["problems"] >= 1, str(got["problems"]))
            # v70ar：确认走的是**新解析器**，而不是标准库整体回退。
            # 这是"新模块有没有真进产物"的唯一可靠证据 ——
            # 源码测过不等于打包后还在（这个项目漏过 trafilatura 的
            # settings.cfg，只表现为静默降级）。
            ok("用的是新解析器（不是整份回退）",
               "builtin" in str(got["parser"]), str(got["parser"]))
            ok("默认模式是 auto", str(got["mode"]) == "auto", str(got["mode"]))

        # ---------------------------------------------------------------
        print("\n【2. 批量提交真的按 4 条截断（端到端）】")
        entries = [
            {"url": f"https://example.com/cfg-test-{i}", "platform": "web",
             "title": f"t{i}"}
            for i in range(7)
        ]
        body = json.dumps({"entries": entries}).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/api/collect/submit", data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                sub = json.loads(r.read().decode("utf-8"))
            st = 200
        except urllib.error.HTTPError as e:
            st = e.code
            sub = {}
        ok("提交 200", st == 200, f"HTTP {st}")
        acc = len((sub or {}).get("accepted") or [])
        ok("只收 4 条（用户设的上限真的生效了）", acc == 4,
           f"accepted={acc}（如果是 7 说明配置没生效）")
        ok("truncated 为真", bool((sub or {}).get("truncated")),
           str((sub or {}).get("truncated")))

    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass

    print(f"\n{'=' * 60}")
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
