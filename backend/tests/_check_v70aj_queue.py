"""批次 4 真机验证：队列配额 + 排队位置（v70aj）。

验证四件事（用真实上传接口，不直接改库）：

1. 上限 3 时，前 3 个素材上传成功、第 4 个返回 **429 + 中文原因**；
2. `/api/workbench/status` 里每个排队素材有 `queue_position`（1/2/3），
   且与任务栏浮层展示的一致；
3. `queue_eta_s` 随位置单调递增（前面的素材越长，后面的等越久）；
4. 删掉一条（释放名额）后，第 4 个能重新上传成功。

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v70aj_queue.py
"""

from __future__ import annotations

import json
import re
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

DESKTOP = Path(r"C:\Users\msxh2\a 常用\Desktop")
#: 四个**不同**的视频（同文件会被判重，验不出配额）。
#:
#: **长的排在前面**：第一个会立刻开始转写，若它只有 60 秒，
#: 21 秒后就跑完了、名额释放，测试还没检查到位置就变成 2 条，
#: 第 4 个反而能进 —— 那是假绿/假红。9 分 48 秒的视频要转 3 分多钟，
#: 测试全程都还在跑。
VIDEOS = [
    "9f662a26caad7ee84cf3354e5d5c85b4.mp4",  # 9m48s
    "43c0017012489295b380159da1f6a8f1.mp4",  # 4m48s
    "ff82faf3c7c0f549d5419b0c67f8aeca.mp4",  # 2m07s
    "e3341add3780e16e2a05e159258d0219.mp4",  # 60s
]

REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
    else:
        FAILED.append((name, detail))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"   [{detail}]" if detail else ""))


def call(
    base: str, method: str, path: str, payload: dict | None = None, timeout: int = 120
) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode())
        except Exception:  # noqa: BLE001
            return exc.code, {}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def upload(base: str, path: Path, timeout: int = 300) -> tuple[int, dict]:
    boundary = "----sbQ" + str(int(time.time() * 1000))
    body = bytearray()
    body.extend(f"--{boundary}\r\n".encode())
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'.encode()
    )
    body.extend(b"Content-Type: video/mp4\r\n\r\n")
    body.extend(path.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        f"{base}/api/items/upload",
        data=bytes(body),
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode())
        except Exception:  # noqa: BLE001
            return exc.code, {}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def point_models_to_real(home_cfg: Path) -> None:
    """隔离 home 的 model_dir 指回真实模型（否则 ASR 回退 Hub → 502）。"""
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


def set_queue_limit(home_cfg: Path, limit: int) -> None:
    """把 [queue] max_pending_items 写进隔离配置（没有该段就追加）。"""
    text = home_cfg.read_text(encoding="utf-8")
    line = f"max_pending_items = {limit}"
    if re.search(r"(?m)^\[queue\]", text):
        if re.search(r"(?m)^max_pending_items\s*=", text):
            text = re.sub(r"(?m)^max_pending_items\s*=.*$", line, text, count=1)
        else:
            text = re.sub(r"(?m)^\[queue\]", f"[queue]\n{line}", text, count=1)
    else:
        text = text.rstrip("\n") + f"\n\n[queue]\n{line}\n"
    home_cfg.write_text(text, encoding="utf-8")


def queue_rows(base: str) -> list[dict]:
    st, d = call(base, "GET", "/api/workbench/status?limit=200", timeout=30)
    if st != 200:
        return []
    return list((d or {}).get("items") or [])


def main() -> int:
    for name in VIDEOS:
        if not (DESKTOP / name).exists():
            print(f"缺少测试视频：{DESKTOP / name}")
            return 1

    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_q4_")
    point_models_to_real(home / "config.toml")
    set_queue_limit(home / "config.toml", 3)
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    proc = ui.start_server(port)
    base = f"http://127.0.0.1:{port}"

    print("=" * 70)
    print("批次 4 真机验证：队列配额 + 排队位置（上限 3）")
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

        print("\n【上传 4 个视频，上限 3】")
        ids: list[int] = []
        for idx, name in enumerate(VIDEOS, start=1):
            st, d = upload(base, DESKTOP / name)
            if idx <= 3:
                iid = int((d or {}).get("item_id") or 0)
                ok(f"第 {idx} 个上传成功", st == 200 and iid > 0, f"HTTP {st} id={iid}")
                if iid:
                    ids.append(iid)
            else:
                ok("第 4 个被拒（429）", st == 429, f"HTTP {st}")
                detail = str((d or {}).get("detail") or "")
                ok("拒绝原因说人话", "队列已满" in detail, detail[:60])
                ok("带结构化字段", bool((d or {}).get("queue_full")), str((d or {}).get("limit")))

        # 被拒**不能**留下僵尸条目（实测踩到：先落盘再入队，429 之后库里
        # 多一条永远不动的「排队中」，用户以为没导入）
        rows_after_reject = queue_rows(base)
        ok(
            "被拒不留下条目",
            len(rows_after_reject) == 3,
            f"库里 {len(rows_after_reject)} 条",
        )

        print("\n【排队位置】")
        rows = queue_rows(base)
        wait_rows = [r for r in rows if r.get("queue_position")]
        ok("三条都有位置", len(wait_rows) == 3, f"{len(wait_rows)} 条")
        positions = sorted(int(r["queue_position"]) for r in wait_rows)
        ok("位置是 1/2/3", positions == [1, 2, 3], str(positions))
        # 位置必须与 id 升序一致（先传的在前）
        ordered = sorted(wait_rows, key=lambda r: int(r["queue_position"]))
        ok(
            "位置顺序 = 提交顺序",
            [int(r["id"]) for r in ordered] == ids,
            f"{[int(r['id']) for r in ordered]} vs {ids}",
        )
        etas = [int(r.get("queue_eta_s") or 0) for r in ordered]
        ok(
            "ETA 单调递增",
            all(b >= a for a, b in zip(etas, etas[1:], strict=False)),
            str(etas),
        )
        ok("队首 ETA 为 0", etas[0] == 0, str(etas[0]))
        for r in ordered:
            print(
                f"      位置 {r['queue_position']} · {r['title'][:16]} · "
                f"约 {r['queue_eta_s']} 秒 · {r['stage']}"
            )

        st, snap = call(base, "GET", "/api/workbench/status?limit=200", timeout=30)
        q = (snap or {}).get("queue") or {}
        ok("队列概览带 pending_items", int(q.get("pending_items") or 0) == 3, str(q))

        print("\n【删一条 → 名额释放】")
        victim = ids[-1]
        st, _ = call(base, "DELETE", f"/api/items/{victim}", timeout=60)
        ok("删除成功", st == 200, f"HTTP {st}")
        time.sleep(1.5)
        st, d = upload(base, DESKTOP / VIDEOS[3])
        ok("第 4 个现在能进", st == 200, f"HTTP {st} {str(d)[:60]}")

    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"批次 4 真机验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
