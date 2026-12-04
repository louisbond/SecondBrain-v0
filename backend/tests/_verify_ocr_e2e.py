"""真机验证：sparse 档在真实采集链路上是否真的触发 OCR。

导入 1 个 PS 教学视频（屏幕字多），期望：
  1. ASR 正常转写（有大量口播文字）
  2. **旧逻辑下 OCR 不会触发**（因为 ASR 非空）
  3. 新逻辑下 OCR 应被排入队列，且正文里出现「画面文字（OCR）」段落
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

DEPLOY = Path("D:/AllDocument666/Systems666/SecondBrain")
PORT = 7688
VIDEO = Path("D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4")
OUT = BACKEND.parent / "docs" / "shots-v70ag"

FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   <- {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


def api(path: str, timeout: int = 120):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=timeout) as r:
        return json.loads(r.read())


def upload(path: Path) -> dict:
    """multipart 上传单个文件。"""
    boundary = "----sbprobe"
    data = path.read_bytes()
    body = b"".join([
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'.encode(),
        b"Content-Type: video/mp4\r\n\r\n",
        data,
        f"\r\n--{boundary}--\r\n".encode(),
    ])
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/api/items/upload",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.loads(r.read())


def main() -> int:
    import subprocess

    OUT.mkdir(parents=True, exist_ok=True)
    if not VIDEO.exists():
        print("测试视频不存在")
        return 1

    proc = subprocess.Popen([str(DEPLOY / "SecondBrain.exe")], cwd=str(DEPLOY))
    for _ in range(240):
        try:
            api("/api/health", 2)
            break
        except Exception:
            time.sleep(0.5)
    else:
        print("服务没起来")
        proc.terminate()
        return 1
    print("服务就绪")

    try:
        before_stats = api("/api/collect/stats").get("by_status", {})
        print(f"\n上传前状态: {before_stats}")

        print(f"上传 {VIDEO.name}（{VIDEO.stat().st_size/1024/1024:.0f}MB）…")
        t0 = time.monotonic()
        res = upload(VIDEO)
        print(f"  上传完成 {time.monotonic()-t0:.0f}s  -> {json.dumps(res, ensure_ascii=False)[:120]}")

        item_id = res.get("id") or res.get("item_id")
        ok("上传成功", bool(item_id), str(res)[:200])
        if not item_id:
            return 1

        # 等流水线跑完（ASR + 可能触发的 OCR）—— 10.7 分钟视频，给足时间
        print("\n等流水线（ASR → 判定 → 可能的 OCR）…")
        deadline = time.monotonic() + 1800
        last = ""
        while time.monotonic() < deadline:
            time.sleep(15)
            try:
                st = api("/api/collect/stats").get("by_status", {})
            except Exception:
                continue
            cur = json.dumps(st, ensure_ascii=False)
            if cur != last:
                print(f"  {cur}")
                last = cur
            # **必须判断「这一条」的状态，不能用全局计数** ——
            # 库里本来就有 pending_review=1（用户的历史数据），
            # 用全局判断会立刻 break，误判成「已采集完」。
            try:
                row = api("/api/workbench/status?limit=50")
                me = next(
                    (i for i in (row.get("items") or []) if i.get("id") == item_id), None
                )
                if me is not None:
                    state = str(me.get("state") or "")
                    stage = str(me.get("stage") or "")
                    if state not in ("run", "wait") and "转写" not in stage:
                        print(f"  本条已结束: state={state} stage={stage}")
                        break
            except Exception:
                pass

        # 直接查库确认正文里有没有 OCR 段落
        import sqlite3

        db = DEPLOY / "data" / "secondbrain.db"
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = conn.execute(
            "SELECT id, status, length(raw_text) AS n, inbox_path FROM items WHERE id=?",
            (item_id,),
        ).fetchone()
        conn.close()

        if not row:
            ok("条目已入库", False, "库里找不到")
            return 1
        iid, status, raw_len, inbox = row
        print(f"\n条目 id={iid} status={status} raw_len={raw_len}")

        md = Path(inbox) if inbox else None
        has_ocr_section = False
        md_len = 0
        if md and md.exists():
            text = md.read_text(encoding="utf-8", errors="replace")
            md_len = len(text)
            has_ocr_section = "画面文字" in text or "OCR" in text
            print(f"md 文件: {md.name}  {md_len} 字符")
            # 打印 OCR 段落前后 300 字
            idx = text.find("画面文字")
            if idx < 0:
                idx = text.find("OCR")
            if idx >= 0:
                print("  --- OCR 段落 ---")
                print("  " + text[max(0, idx - 60):idx + 400].replace("\n", "\n  "))

        ok("ASR 转写出了内容", (raw_len or 0) > 200, f"raw_len={raw_len}")
        ok("正文里出现 OCR 段落", has_ocr_section, f"md_len={md_len}")

        # 检查 ocr job 是否真的跑过
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        jobs = list(conn.execute(
            "SELECT kind, state FROM jobs WHERE item_id=? ORDER BY id", (item_id,)
        ))
        conn.close()
        kinds = [k for k, _s in jobs]
        print(f"\njobs: {jobs}")
        ok("有 ocr 类型的任务", "ocr" in kinds, str(kinds))
        ok("ocr 任务已完成", any(k == "ocr" and s == "done" for k, s in jobs),
           str([j for j in jobs if j[0] == "ocr"]))

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except Exception:
            proc.kill()

    print()
    print(f"通过 {len(FAILS) == 0 and '全部' or len(FAILS)} 项" if not FAILS else f"失败 {len(FAILS)} 项:")
    for f in FAILS:
        print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
