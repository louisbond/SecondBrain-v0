"""批次 8 真机验证：`/api/capabilities`（v70ak）。

验四件事：
1. 接口能通、结构完整（前端按 key 取值，少一个就是 undefined）；
2. `frontend_built` 如实反映"前端产物在不在"（最常见的事故：源码直接跑，
   页面只有一行 JSON）；
3. 连续两次请求：第二次明显更快 → 30 秒缓存生效（否则每次都要等 3 秒）；
4. `?refresh=1` 能绕过缓存（设置页「重新探测」用）。

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v70ak_capabilities.py
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
    else:
        FAILED.append((name, detail))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"   [{detail}]" if detail else ""))


def get(url: str, timeout: int = 60) -> tuple[int, dict, float]:
    t0 = time.time()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(url, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode()), time.time() - t0
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode()), time.time() - t0
        except Exception:  # noqa: BLE001
            return exc.code, {}, time.time() - t0
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}, time.time() - t0


def point_models_to_real(home_cfg: Path) -> None:
    """隔离 home 的 model_dir 指回真实模型（否则 embedding 降级成 hash）。"""
    import re

    text = home_cfg.read_text(encoding="utf-8")
    asr_dir = (REAL_HOME / "data" / "models" / "faster-whisper-small").as_posix()
    emb_dir = (REAL_HOME / "data" / "models" / "bge-small-zh").as_posix()
    lines = text.splitlines()
    section = ""
    seen_emb = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped
            continue
        if not re.match(r"^model_dir\s*=", line):
            continue
        if section == "[asr]":
            lines[i] = f'model_dir = "{asr_dir}"'
        else:
            seen_emb += 1
            if seen_emb == 1:
                lines[i] = f'model_dir = "{emb_dir}"'
    home_cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_cap_")
    point_models_to_real(home / "config.toml")
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    proc = ui.start_server(port)
    base = f"http://127.0.0.1:{port}"

    print("=" * 70)
    print("批次 8 真机验证：/api/capabilities")
    print(f"隔离库：{home}")
    print("=" * 70)

    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(150):
            try:
                with op.open(f"{base}/api/health", timeout=3) as r:
                    if r.status == 200:
                        break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.4)

        print("\n【第一次请求（冷启动，要加载模型）】")
        st, d, cost1 = get(f"{base}/api/capabilities")
        ok("接口 200", st == 200, f"HTTP {st}")
        print(f"      耗时 {cost1 * 1000:.0f} ms")
        for key in ("version", "frontend_built", "asr", "ocr", "embedding", "llm", "vault", "queue"):
            ok(f"有 {key}", key in d, str(d.get(key))[:50])

        print("\n【内容是否如实】")
        ok("frontend_built=true（隔离库也用真实前端）", d.get("frontend_built") is True)
        ok("asr 可用", bool((d.get("asr") or {}).get("available")), str(d.get("asr")))
        ok(
            "asr 报出串行 worker 数",
            int((d.get("asr") or {}).get("workers") or 0) >= 1,
            str((d.get("asr") or {}).get("workers")),
        )
        ok("ocr 可用", bool((d.get("ocr") or {}).get("available")), str(d.get("ocr")))
        emb = d.get("embedding") or {}
        ok("embedding 用真实模型", bool(emb.get("available")), f"backend={emb.get('backend')}")
        ok("llm 已配置（真实配置里有档案）", bool((d.get("llm") or {}).get("configured")),
           f"profiles={(d.get('llm') or {}).get('profiles')}")
        ok("vault 可写", bool((d.get("vault") or {}).get("writable")))

        print("\n【缓存与强制刷新】")
        st2, d2, cost2 = get(f"{base}/api/capabilities")
        print(f"      第二次耗时 {cost2 * 1000:.0f} ms")
        ok("第二次明显更快（走缓存）", cost2 < max(0.15, cost1 * 0.5),
           f"{cost1 * 1000:.0f}ms → {cost2 * 1000:.0f}ms")
        st3, d3, cost3 = get(f"{base}/api/capabilities?refresh=1")
        print(f"      refresh=1 耗时 {cost3 * 1000:.0f} ms")
        ok("refresh=1 能绕过缓存", st3 == 200 and cost3 > cost2, f"{cost3 * 1000:.0f}ms")
        ok("两次结果结构一致", set(d2.keys()) == set(d3.keys()))

    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"批次 8 真机验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
