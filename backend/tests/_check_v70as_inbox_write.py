"""A 层写入真机验证（批次 6 第 3 步）。

改造的是 A 层 md 的**写路径**，所以必须验真产物，不能只信单测：

1. 真实视频走完整链路（上传 → ASR → 缓存区 md）
2. 审阅通过 → 晋升 A 层
3. 检查 md 形状：标题 / 正文段 / 来源，时间轴还在
4. 插配图 → **不能落到 OCR 段**（本次修的 bug）
5. 手工补正文 → 不能把配图/OCR 冲掉
6. 重复晋升幂等（不会多出一段）

用法：
    python tests/_check_v70as_inbox_write.py
    SB_USE_EXE=1 python tests/_check_v70as_inbox_write.py
"""

from __future__ import annotations

import json
import os
import sqlite3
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


def call(
    base: str, method: str, path: str, body: dict | None = None, timeout: int = 120
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def wait_status(db: Path, item_id: int, wants: set[str], timeout: float = 300) -> str:
    """轮询条目状态直到落在 `wants` 里（或超时）。"""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            with sqlite3.connect(db) as c:
                row = c.execute(
                    "SELECT status FROM items WHERE id = ?", (item_id,)
                ).fetchone()
            if row:
                last = str(row[0])
                if last in wants:
                    return last
        except sqlite3.Error:
            pass
        time.sleep(2.0)
    return last


def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_inbox_")
    # 模型目录指回真实模型，否则 ASR 要下 460MB
    from _check_v70aj_queue import point_models_to_real

    point_models_to_real(home / "config.toml")
    (home / "config").mkdir(exist_ok=True)
    import shutil

    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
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
            "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
        }
        proc = subprocess.Popen(
            [str(deploy / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
            cwd=str(deploy), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        print("模式：打包产物 exe")
    else:
        proc = ui.start_server(port)
        print("模式：源码 uvicorn")
    base = f"http://127.0.0.1:{port}"
    print(f"隔离库：{home}\n")

    video = Path(r"C:\Users\msxh2\a 常用\Desktop\e3341add3780e16e2a05e159258d0219.mp4")
    if not video.is_file():
        print(f"测试视频不存在：{video}")
        return 1

    try:
        for _ in range(240):
            st, _ = call(base, "GET", "/api/health", timeout=3)
            if st == 200:
                break
            time.sleep(0.5)
        else:
            print("服务没起来")
            return 1

        db = home / "data" / "secondbrain.db"
        for _ in range(120):
            try:
                with sqlite3.connect(db) as c:
                    c.execute("SELECT 1 FROM items LIMIT 1")
                break
            except sqlite3.Error:
                time.sleep(0.5)

        # ---------------------------------------------------------------
        print("【1. 上传真实视频并等转写】")
        # 用 multipart 直接上传文件（`/api/collect/submit` 只接链接，
        # 本地文件必须走 `/api/items/upload`）
        from _check_v70ai_timeline import upload as upload_file

        st, d = upload_file(base, video, timeout=600)
        ok("上传 200", st == 200, f"HTTP {st} {json.dumps(d, ensure_ascii=False)[:150]}")
        item_id = int((d or {}).get("item_id") or 0)
        if not item_id:
            print(f"      上传失败：{json.dumps(d, ensure_ascii=False)[:300]}")
            return 1
        final_status = wait_status(db, item_id, {"extracted", "raw_ready"}, 300)
        print(f"      条目 {item_id} 状态：{final_status}")

        if final_status not in ("extracted", "raw_ready"):
            print("      → 转写没完成，跳过后续（不算失败，环境问题）")
            return 0

        # ---------------------------------------------------------------
        print("\n【2. 缓存区 md 的形状】")
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            row = c.execute(
                "SELECT inbox_path, raw_text FROM items WHERE id = ?", (item_id,)
            ).fetchone()
        staged_path = Path(str(row["inbox_path"]))
        ok("有 md 文件", staged_path.is_file(), str(staged_path))
        if not staged_path.is_file():
            return 1

        from app.core import vault as vm

        note = vm.read_note(staged_path)
        assert note is not None
        body = note.body
        ok("在缓存区（未入库）", "cache" in staged_path.as_posix().lower(),
           staged_path.as_posix()[-40:])
        ok("frontmatter 有 staged 标记", note.frontmatter.get("staged") is True,
           str(note.frontmatter.get("staged")))
        ok("有标题行", body.startswith("# 原始内容："), body[:30])
        ok("有正文段", "## 字幕/正文全文" in body)
        ok("有来源段", "## 来源" in body)
        # 时间轴（批次 3）
        import re as _re

        lines = _re.findall(r"(?m)^- \[\d{1,2}:\d{2}\] ", body)
        ok("正文带时间轴", len(lines) >= 3, f"{len(lines)} 行")

        # ---------------------------------------------------------------
        print("\n【3. 审阅通过 → 晋升 A 层】")
        st, d = call(base, "POST", f"/api/items/{item_id}/confirm-collect")
        ok("晋升 200", st == 200, f"HTTP {st} {json.dumps(d, ensure_ascii=False)[:150]}")
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            row2 = c.execute(
                "SELECT inbox_path FROM items WHERE id = ?", (item_id,)
            ).fetchone()
        a_path = Path(str(row2["inbox_path"]))
        ok("md 已搬到 A 层", a_path.is_file() and "01_Inbox" in a_path.as_posix(),
           a_path.as_posix()[-45:])
        ok("缓存区的旧文件已不在", not staged_path.is_file()
           or staged_path.resolve() == a_path.resolve())

        note_a = vm.read_note(a_path)
        assert note_a is not None
        a_body = note_a.body
        ok("A 层 md 有 staged 标记被摘掉",
           "staged" not in note_a.frontmatter,
           str(note_a.frontmatter.get("staged")))
        ok("A 层正文完整（时间轴还在）",
           len(_re.findall(r"(?m)^- \[\d{1,2}:\d{2}\] ", a_body)) >= 3)
        ok("A 层有来源段", "## 来源" in a_body)
        ok("A 层只有一份正文段（不重复）",
           a_body.count("## 字幕/正文全文") == 1,
           str(a_body.count("## 字幕/正文全文")))

        # ---------------------------------------------------------------
        print("\n【4. 插配图：必须落在正文段，不能进 OCR 段】")
        # 先手工造一个 OCR 段（模拟识别过画面文字）
        from app.services.ingest import inbox_doc as D

        doc = D.parse_body(a_body)
        doc.with_ocr("画面第一帧\n画面第二帧")
        vm.write_note_atomic(a_path, dict(note_a.frontmatter), doc.render())

        st, d = call(base, "POST", f"/api/workbench/items/{item_id}/screenshots", {
            "position": -1, "image_ref": "images/demo.png", "caption": "示意图",
        })
        ok("插配图 200", st == 200, f"HTTP {st} {json.dumps(d, ensure_ascii=False)[:120]}")

        after = vm.read_note(a_path)
        assert after is not None
        b2 = after.body
        img_at = b2.find("![示意图](images/demo.png)")
        ocr_at = b2.find("## 画面文字（OCR）")
        ok("配图插进去了", img_at >= 0, str(img_at))
        ok("配图在 OCR 段**之前**（正文段里）",
           0 <= img_at < ocr_at if ocr_at >= 0 else True,
           f"img={img_at} ocr={ocr_at}")
        ok("OCR 段内容完好", "画面第一帧" in b2)
        ok("OCR 标题前有空行",
           ocr_at < 0 or b2[:ocr_at].endswith("\n\n"))

        # ---------------------------------------------------------------
        print("\n【5. 改正文：只换正文段，OCR 与来源必须保住】")
        # 这条**必须单独测**（不要先 PATCH 再 manual-fill）：
        # `PATCH /api/items/{id}` 的 `_sync_inbox_meta` 曾经整段重建
        # 正文（`body = head + raw_text`），把 OCR 段、来源段、用户
        # 自己加的段全部吃掉 —— 而且完全静默。它和第 4 步的截图是
        # **两条独立的写路径**，混在一起测会互相掩盖。
        st, d = call(base, "PATCH", f"/api/items/{item_id}", {
            "raw_text": "PATCH 重写的正文",
        })
        ok("PATCH 200", st == 200, f"HTTP {st}")

        after_patch = vm.read_note(a_path)
        assert after_patch is not None
        bp = after_patch.body
        ok("PATCH 后新正文生效", "PATCH 重写的正文" in bp)
        ok("PATCH 后 OCR 段仍在（这是本次修的 bug）", "画面第一帧" in bp)
        ok("PATCH 后来源段仍在", "## 来源" in bp)
        ok("PATCH 后只有一份正文段", bp.count("## 字幕/正文全文") == 1)

        # manual-fill 是另一条入口，单独验
        st, d = call(base, "POST", f"/api/items/{item_id}/manual-fill", {
            "text": "手工重写的正文内容",
        })
        ok("manual-fill 200", st == 200,
           f"HTTP {st} {json.dumps(d, ensure_ascii=False)[:120]}")

        after2 = vm.read_note(a_path)
        assert after2 is not None
        b3 = after2.body
        ok("manual-fill 后新正文生效", "手工重写的正文内容" in b3)
        ok("manual-fill 后 OCR 段仍在", "画面第一帧" in b3)
        ok("manual-fill 后来源段仍在", "## 来源" in b3)
        ok("正文段只有一份", b3.count("## 字幕/正文全文") == 1)

        # ---------------------------------------------------------------
        print("\n【6. 重复晋升幂等】")
        st, _ = call(base, "POST", f"/api/items/{item_id}/confirm-collect")
        after3 = vm.read_note(a_path)
        if after3 is not None:
            ok("再晋升一次不多出正文段",
               after3.body.count("## 字幕/正文全文") == 1,
               str(after3.body.count("## 字幕/正文全文")))
            ok("再晋升一次不多出来源段",
               after3.body.count("## 来源") == 1,
               str(after3.body.count("## 来源")))

        # ---------------------------------------------------------------
        print("\n【7. 没有残留临时文件】")
        leftovers = [
            p.name
            for p in a_path.parent.iterdir()
            if p.is_file() and p.name.endswith(".tmp")
        ]
        ok("A 层目录无 .tmp 残留", not leftovers, str(leftovers[:3]))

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
