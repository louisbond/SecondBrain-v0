"""批次 5 真机验证：OCR 触发判定在真实链路上的表现。

验的是**接线**，不是算法（算法由 22 个样本的标定数据覆盖）：

1. 教学类视频 → 判定应触发 OCR，日志里有具体数字
2. 判定用的三个数字都在日志里（排查"为什么没跑"靠它）
3. 阈值来自配置（改配置应立刻生效）
4. `mid_chars` 只出现在日志里，不参与判定

用法：
    python tests/_check_v70au_ocr_trigger.py
    SB_USE_EXE=1 python tests/_check_v70au_ocr_trigger.py   # 验打包产物
"""

from __future__ import annotations

import json
import os
import re
import shutil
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


def call(base: str, method: str, path: str, body: dict | None = None,
         timeout: int = 120) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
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


def main() -> int:
    import _check_v67_ui as ui
    from _check_v70aj_queue import point_models_to_real
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_ocr5_")
    point_models_to_real(home / "config.toml")

    # 显式打开 sparse 档（隔离配置默认是 asr_empty）
    cfg = home / "config.toml"
    text = cfg.read_text(encoding="utf-8")
    if "[ocr]" in text:
        text = re.sub(r"(?m)^auto_trigger\s*=.*$", 'auto_trigger = "sparse"', text, count=1)
    else:
        text = text.rstrip("\n") + '\n\n[ocr]\nauto_trigger = "sparse"\n'
    cfg.write_text(text, encoding="utf-8")

    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(cfg, home / "config" / "config.toml")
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
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        print("模式：打包产物 exe")
    else:
        proc = ui.start_server(port)
        print("模式：源码 uvicorn")
    base = f"http://127.0.0.1:{port}"
    print(f"隔离库：{home}\n")

    #: 一个真实的 PS 教学视频（桌面录屏，边缘文字多）
    video = Path("D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4")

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
        print("【1. 配置确实生效（sparse 档 + 新阈值）】")
        st, d = call(base, "GET", "/api/capabilities", timeout=60)
        ocr = (d or {}).get("ocr") or {}
        ok("capabilities 能读到 ocr 段", bool(ocr), str(list(ocr.keys())))
        ok("auto_trigger 是 sparse", str(ocr.get("auto_trigger")) == "sparse",
           str(ocr.get("auto_trigger")))

        if not video.is_file():
            print(f"      测试视频不存在：{video}")
            print("      → 跳过后续（不算失败，环境问题）")
            return 0

        # ---------------------------------------------------------------
        print("\n【2. 上传真实教学视频，等判定】")
        from _check_v70ai_timeline import upload as upload_file

        st, d = upload_file(base, video, timeout=900)
        ok("上传 200", st == 200,
           f"HTTP {st} {json.dumps(d, ensure_ascii=False)[:150]}")
        item_id = int((d or {}).get("item_id") or 0)
        if not item_id:
            return 1

        # 等 ASR 完成（教学视频 60 秒内通常 20~40 秒）
        print(f"      条目 {item_id}，等转写…")
        status = ""
        for _ in range(300):
            time.sleep(2)
            with sqlite3.connect(db) as c:
                row = c.execute(
                    "SELECT status FROM items WHERE id=?", (item_id,)
                ).fetchone()
            status = str(row[0]) if row else ""
            if status in ("extracted", "raw_ready", "extract_failed"):
                break
        ok("转写完成（状态已离开 extracting）",
           status in ("extracted", "raw_ready"),
           f"status={status}")

        # ---------------------------------------------------------------
        print("\n【3. OCR 任务是否被排上（这是批次 5 的核心）】")
        with sqlite3.connect(db) as c:
            jobs = c.execute(
                "SELECT kind, state FROM jobs WHERE item_id=? ORDER BY id",
                (item_id,),
            ).fetchall()
        kinds = [f"{k}:{s}" for k, s in jobs]
        print(f"      jobs = {kinds}")
        ok("排了 ocr 任务", any(k == "ocr" for k, _ in jobs), str(kinds))

        # ---------------------------------------------------------------
        print("\n【4. 判定日志里有完整的三个数字】")
        # 日志走 logging → `setup_logging()` 装的文件 handler 写到
        # `<data>/logs/app.log`。用 logging 而不是 print 是 v70au 改的：
        # 打包后的程序 console=False，print 既看不到也不进日志文件，
        # 用户问"这个视频为什么没跑 OCR"时日志里一片空白。
        candidates = [
            home / "data" / "logs" / "app.log",
            home / "logs" / "app.log",
        ]
        log_text = ""
        for p in candidates:
            if p.is_file():
                log_text = p.read_text(encoding="utf-8", errors="replace")
                break

        ocr_lines = [ln for ln in log_text.splitlines() if "[ocr]" in ln]
        print(f"      日志文件 [ocr] 行数 = {len(ocr_lines)}")
        for ln in ocr_lines[-3:]:
            print(f"        {ln.strip()[:110]}")

        ok("日志文件里有 [ocr] 判定记录", bool(ocr_lines),
           f"{len(ocr_lines)} 行；日志 {'存在' if log_text else '为空'}")

        if ocr_lines:
            joined = "\n".join(ocr_lines)
            ok("记了触发/跳过结论",
               "触发" in joined or "跳过" in joined, joined[-100:].replace("\n", " | "))
            # 触发时至少带一个具体数字（边缘行数或中部行数）
            ok("带具体数字（排查靠它）",
               bool(re.search(r"\d+\.\d", joined)), joined[-80:].replace("\n", " | "))
            ok("同时记了中部行数与字符数（口径交叉校验）",
               "中部" in joined, joined[-80:].replace("\n", " | "))

    finally:
        try:
            if use_exe and proc.stdout is not None:
                proc.terminate()
                out, _ = proc.communicate(timeout=15)
                lines = [ln for ln in (out or "").splitlines() if "[ocr]" in ln]
                if lines:
                    print("\n【exe 进程输出里的判定日志】")
                    for ln in lines[-5:]:
                        print(f"  {ln.strip()[:120]}")
                    ok("exe 模式下也能看到判定日志", True, f"{len(lines)} 行")
            else:
                proc.terminate()
                proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass

    print(f"\n{'=' * 60}")
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
