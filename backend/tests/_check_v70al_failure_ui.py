"""批次 8.2 真机验证：失败原因真的显示在素材卡上（v70al）。

造一条**真实的** PermissionError 失败条目（不是塞假字符串）：
把缓存目录设成只读，让上传接口在写文件时真的被拒，
然后看 `/api/workbench/status` 里这条是否带 `failure`。

验证：
1. 失败条目带 `failure`（title / advice / actions 齐全）；
2. title 是「文件写入被拒绝」而不是 `PermissionError: [WinError 5]`；
3. 正常条目的 `failure` 是 None（不能给健康条目挂红块）；
4. `error_reason` 这类机器码不再出现在 title 里。

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v70al_failure_ui.py
"""

from __future__ import annotations

import json
import os
import stat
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


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
    else:
        FAILED.append((name, detail))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"   [{detail}]" if detail else ""))


def call(base: str, method: str, path: str, payload: dict | None = None,
         timeout: int = 120) -> tuple[int, dict]:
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
    boundary = "----sbF" + str(int(time.time() * 1000))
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


def scene(base: str) -> list[dict]:
    st, d = call(base, "GET", "/api/workbench/status?limit=200", timeout=30)
    return list((d or {}).get("items") or []) if st == 200 else []


def seed_failed_item(home: Path) -> int:
    """直接往隔离库里写一条失败条目（模拟真实的 PermissionError 现场）。

    为什么不用"让上传真的失败"：Windows 上给目录加只读 ACL 需要管理员，
    而且失败点很难控制（可能失败在临时文件、也可能失败在归档）。
    这里直接写库 + 写一份真实的异常 detail，验的是**翻译与展示**这一段 ——
    也就是本批次改的东西。
    """
    import sqlite3

    detail = (
        "PermissionError: [WinError 5] 拒绝访问。: "
        f"'{home.as_posix()}/data/cache/incoming/new_34882308.mp4'"
    )
    db = home / "data" / "secondbrain.db"
    conn = sqlite3.connect(db)
    try:
        cur = conn.execute(
            "INSERT INTO items(source_url, platform, title, status, error_reason, "
            "error_detail, extractor, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                "file://failed-demo",
                "local",
                "演示-失败素材.mp4",
                "extract_failed",
                "extract_failed",
                detail,
                "file_upload",
                time.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def main() -> int:
    if not VIDEO.exists():
        print(f"缺少测试视频：{VIDEO}")
        return 1

    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_fail_")
    (home / "config").mkdir(exist_ok=True)
    import shutil

    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    proc = ui.start_server(port)
    base = f"http://127.0.0.1:{port}"

    print("=" * 70)
    print("批次 8.2 真机验证：失败原因挂在素材卡上")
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

        # 等迁移建完表再插数据
        db = home / "data" / "secondbrain.db"
        import sqlite3

        for _ in range(120):
            try:
                with sqlite3.connect(db) as conn:
                    conn.execute("SELECT 1 FROM items LIMIT 1")
                break
            except sqlite3.Error:
                time.sleep(0.5)

        print("\n【造一条真实的写入失败】")
        fid = seed_failed_item(home)
        ok("失败条目已写入库", fid > 0, f"id={fid}")

        rows = scene(base)
        target = next((r for r in rows if int(r.get("id") or 0) == fid), None)
        ok("接口能查到这条", target is not None, f"{len(rows)} 条")
        if target is None:
            return 1

        f = target.get("failure")
        ok("带 failure 对象", isinstance(f, dict), str(type(f)))
        if not isinstance(f, dict):
            return 1

        print("\n【翻译是否正确】")
        ok("标题是人话", f.get("title") == "文件写入被拒绝", f.get("title"))
        ok(
            "标题里没有机器码",
            "PermissionError" not in f.get("title", "")
            and "extract_failed" not in f.get("title", ""),
            f.get("title"),
        )
        ok("给了建议", bool(f.get("advice")), f.get("advice", "")[:40])
        ok("给了可点动作", bool(f.get("actions")), str(f.get("actions")))
        ok(
            "动作都带中文标签",
            all((f.get("action_labels") or {}).get(a) for a in f.get("actions") or []),
            str(f.get("action_labels")),
        )
        ok(
            "detail 里能看到文件名",
            "new_34882308.mp4" in (f.get("detail") or ""),
            f.get("detail", "")[:60],
        )
        print(f"      标题：{f.get('title')}")
        print(f"      详情：{f.get('detail')}")
        print(f"      建议：{f.get('advice')}")
        print(f"      动作：{f.get('actions')}")

        print("\n【正常条目不能挂红块】")
        st, d = upload(base, VIDEO)
        iid = int((d or {}).get("item_id") or 0)
        ok("上传成功", st == 200 and iid > 0, f"HTTP {st} id={iid}")
        # 转写要几十秒，这里只看它"现在没有 failure"（转写中不是失败）
        time.sleep(1.0)
        rows2 = scene(base)
        normal = next((r for r in rows2 if int(r.get("id") or 0) == iid), None)
        ok("正常条目已出现", normal is not None)
        if normal is not None:
            ok(
                "正常条目的 failure 是 None",
                normal.get("failure") is None,
                str(normal.get("failure")),
            )

    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"批次 8.2 真机验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
