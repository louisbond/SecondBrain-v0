"""批次 9 真机验证：删除 → 回收站 → 恢复（v70am）。

用真实上传的 60 秒视频走完整链路（不是塞假数据）：

1. 上传 → 等转写完成 → 记下 inbox_path / 正文；
2. 调 `DELETE /api/items/{id}` → 条目消失、md 不在原位；
3. `GET /api/trash` 能看到它，带剩余天数与体积；
4. `POST /api/trash/{id}/restore` → 条目回来、**正文一字不差**、
   md 回到原位、搜索能搜到；
5. 再删一次 → `DELETE /api/trash/{id}` 彻底删 → 记录与文件都没了。

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v70am_trash.py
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
VIDEO = DESKTOP / "e3341add3780e16e2a05e159258d0219.mp4"
REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
    else:
        FAILED.append((name, detail))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"   [{detail}]" if detail else ""))


def call(base: str, method: str, path: str, payload: dict | None = None,
         timeout: int = 180) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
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
    boundary = "----sbTr" + str(int(time.time() * 1000))
    body = bytearray()
    body.extend(f"--{boundary}\r\n".encode())
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'.encode()
    )
    body.extend(b"Content-Type: video/mp4\r\n\r\n")
    body.extend(path.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        f"{base}/api/items/upload", data=bytes(body), method="POST",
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


def wait_done(base: str, item_id: int, max_wait: int = 420) -> dict:
    t0 = time.time()
    last = ""
    while time.time() - t0 < max_wait:
        st, item = call(base, "GET", f"/api/items/{item_id}", timeout=30)
        if st == 200 and isinstance(item, dict):
            status = str(item.get("status") or "")
            if status != last:
                print(f"      {status}  ({time.time() - t0:.0f}s)")
                last = status
            if status in ("extracted", "raw_ready", "reviewed", "extract_failed"):
                return item
        time.sleep(2.0)
    return {"status": "timeout"}


def point_models_to_real(home_cfg: Path) -> None:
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
    if not VIDEO.exists():
        print(f"缺少测试视频：{VIDEO}")
        return 1

    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_trash_")
    point_models_to_real(home / "config.toml")
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    proc = ui.start_server(port)
    base = f"http://127.0.0.1:{port}"

    print("=" * 70)
    print("批次 9 真机验证：删除 → 回收站 → 恢复")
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

        print("\n【1. 上传并转写】")
        st, d = upload(base, VIDEO)
        ok("上传成功", st == 200, f"HTTP {st} {str(d)[:60]}")
        iid = int((d or {}).get("item_id") or 0)
        ok("拿到 item_id", iid > 0, str(iid))
        if not iid:
            return 1

        item = wait_done(base, iid)
        ok("转写完成", str(item.get("status")) == "extracted", str(item.get("status")))
        # 入 A 层（缓存区不进索引，删之前先让它变成"真在库里"的状态）
        st, _ = call(base, "POST", f"/api/items/{iid}/confirm-collect")
        ok("confirm-collect 成功", st == 200, f"HTTP {st}")
        st, item = call(base, "GET", f"/api/items/{iid}", timeout=30)
        md = Path(str(item.get("inbox_path") or ""))
        raw_before = str(item.get("raw_text") or "")
        # 记下删除前的状态：恢复后必须**原样回来**（confirm-collect 之后
        # 是 raw_ready，不是 extracted —— 断言写死 extracted 是我自己的错，
        # 不是程序的问题）
        status_before = str(item.get("status") or "")
        ok("有 A 层文件", md.is_file(), str(md))
        ok("有正文", len(raw_before) >= 30, f"{len(raw_before)} 字")
        if not md.is_file():
            return 1

        print("\n【2. 删除】")
        st, d = call(base, "DELETE", f"/api/items/{iid}")
        ok("删除接口 200", st == 200, f"HTTP {st}")
        ok("返回 recoverable", bool((d or {}).get("recoverable")), str(d)[:80])
        tid = str((d or {}).get("trash_id") or "")
        ok("返回 trash_id", bool(tid), tid)
        ok("md 已不在原位", not md.is_file(), str(md))
        st, _ = call(base, "GET", f"/api/items/{iid}", timeout=30)
        ok("条目查不到了（404）", st == 404, f"HTTP {st}")

        print("\n【3. 回收站里能看到】")
        st, d = call(base, "GET", "/api/trash", timeout=30)
        entries = (d or {}).get("entries") or []
        ok("回收站有记录", len(entries) == 1, f"{len(entries)} 条")
        hit = next((e for e in entries if e.get("trash_id") == tid), None)
        ok("就是刚删那条", hit is not None, tid)
        if hit:
            ok("带剩余天数", hit.get("days_left") == 30, str(hit.get("days_left")))
            ok("带体积", int(hit.get("size") or 0) > 0, f"{hit.get('size')} B")
            ok("文件在位", int(hit.get("files_present") or 0) >= 1, str(hit.get("files_present")))
        st, d = call(base, "GET", f"/api/trash/{tid}", timeout=30)
        ok("详情可读", st == 200 and (d or {}).get("trash_id") == tid, f"HTTP {st}")

        print("\n【4. 恢复】")
        st, d = call(base, "POST", f"/api/trash/{tid}/restore")
        ok("恢复接口 200", st == 200, f"HTTP {st}")
        ok("恢复成功", bool((d or {}).get("ok")), json.dumps(d, ensure_ascii=False)[:100])
        new_id = int((d or {}).get("item_id") or 0)
        ok("拿到新 item_id", new_id > 0, str(new_id))
        ok("md 回到原位", md.is_file(), str(md))
        st, item2 = call(base, "GET", f"/api/items/{new_id}", timeout=30)
        raw_after = str((item2 or {}).get("raw_text") or "")
        ok("正文一字不差", raw_after == raw_before, f"{len(raw_after)} vs {len(raw_before)} 字")
        ok(
            "状态原样恢复",
            str((item2 or {}).get("status")) == status_before,
            f"{status_before} → {(item2 or {}).get('status')}",
        )

        # 索引：恢复要能立刻搜到
        probe = ""
        han = "".join(re.findall(r"[\u4e00-\u9fff]", raw_after))
        if len(han) >= 2:
            probe = han[:2]
        if probe:
            found = False
            for _ in range(10):
                st, res = call(base, "POST", "/api/search", {"query": probe, "limit": 10})
                if st == 200 and ((res or {}).get("results") or []):
                    found = True
                    break
                time.sleep(1.0)
            ok(f"恢复后能搜到「{probe}」", found, probe)

        print("\n【5. 再删一次 → 彻底删除】")
        st, d = call(base, "DELETE", f"/api/items/{new_id}")
        tid2 = str((d or {}).get("trash_id") or "")
        ok("第二次删除成功", st == 200 and bool(tid2), f"HTTP {st} tid={tid2}")
        if tid2:
            st, _ = call(base, "DELETE", f"/api/trash/{tid2}")
            ok("彻底删除 200", st == 200, f"HTTP {st}")
            st, d = call(base, "GET", "/api/trash", timeout=30)
            left = (d or {}).get("entries") or []
            ok("回收站已清空", len(left) == 0, f"{len(left)} 条")
            ok("md 文件真的没了", not md.is_file(), str(md))

    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"批次 9 真机验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
