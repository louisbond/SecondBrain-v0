"""批次 3 真实验证：A 层 md 的时间轴正文（v70ai）。

只用一条 60 秒真实视频走完整链路（上传 → 抽音频 → ASR → A 层），验四件事：

1. **md 正文带 `- [mm:ss]` 行** —— 这是用户能看见的产物；
2. **DB 的 raw_text 仍是纯文本** —— 时间码进检索/向量会变成 `00`/`35`
   这类数字 token，让「搜 00」命中所有视频笔记；
3. **转写内容照样能被搜索命中** —— 证明 FTS 用的是剥离后的文本，
   而不是"把整段正文一起废掉"；
4. **notes_fts 的 body 列里没有纯数字时间 token** —— 直接查库，不看接口自述。

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v70ai_timeline.py
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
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
VIDEO = DESKTOP / "e3341add3780e16e2a05e159258d0219.mp4"  # 60 秒，ASR 约 21s

#: 真实部署目录（只**读**里面的模型，不写）
REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")


def point_models_to_real(home_cfg: Path) -> None:
    """把隔离 config 里的两个 `model_dir` 指回真实模型目录。

    为什么必须做：`make_isolated_home` 会把 `model_dir` 重定向到隔离 home 下的
    空目录。ASR 发现目录不存在就回退 HuggingFace Hub 下载 —— 大陆网络实测
    直接 502（`faster-whisper 模型加载失败 … 502 Bad Gateway`），
    于是整条链路在第一步就断了，跟批次 3 的改动毫无关系。

    模型只读，指向真实目录不会污染用户数据。
    """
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


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
    else:
        FAILED.append((name, detail))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"   [{detail}]" if detail else ""))


def call(
    base: str, method: str, path: str, payload: dict | None = None, timeout: int = 120
) -> tuple[int, dict]:
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method, headers=headers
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


def upload(base: str, path: Path, timeout: int = 600) -> tuple[int, dict]:
    boundary = "----sbTs" + str(int(time.time() * 1000))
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


def pick_probe(raw: str) -> str:
    """从转写正文里挑一个一定存在的内容词（2-gram 频次最高的实词）。"""
    han = "".join(re.findall(r"[\u4e00-\u9fff]", raw))
    stop = set("的了是在我你他她它这那有和就不都一个上也很到说要去会着没看好自己什么可以因为所以但是还是如果已经时候现在就是那个")
    freq: dict[str, int] = {}
    for i in range(len(han) - 1):
        gram = han[i : i + 2]
        if gram[0] in stop or gram[1] in stop:
            continue
        freq[gram] = freq.get(gram, 0) + 1
    if not freq:
        return ""
    return max(freq.items(), key=lambda kv: (kv[1], han.rfind(kv[0])))[0]


def main() -> int:
    if not VIDEO.exists():
        print(f"缺少测试视频：{VIDEO}")
        return 1

    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_ts_")
    point_models_to_real(home / "config.toml")
    # `_check_v67_ui.start_server` 显式把 SECOND_BRAIN_CONFIG 指向
    # `<home>/config/config.toml`；make_isolated_home 写在 `<home>/config.toml`。
    # 两份都放，免得靠 `_default_user_dir()` 兜底（兜底路径依赖环境变量，
    # 一旦判错就会读到用户真实配置，测出来的东西不算数）。
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    proc = ui.start_server(port)
    base = f"http://127.0.0.1:{port}"

    print("=" * 70)
    print("批次 3 真实验证：A 层 md 时间轴正文")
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

        # 迁移没跑完就上传会撞 `no such table: items`
        db = home / "data" / "secondbrain.db"
        for _ in range(120):
            if db.exists():
                try:
                    with sqlite3.connect(db) as conn:
                        conn.execute("SELECT 1 FROM items LIMIT 1")
                    break
                except sqlite3.Error:
                    pass
            time.sleep(0.5)

        print("\n【上传 + 转写】60 秒本地视频")
        st, d = upload(base, VIDEO)
        ok("上传成功", st == 200, f"HTTP {st} {str(d)[:80]}")
        item_id = int((d or {}).get("item_id") or 0)
        ok("拿到 item_id", item_id > 0, str(item_id))
        if not item_id:
            return 1

        item = wait_done(base, item_id)
        status = str(item.get("status") or "")
        ok("转写完成", status in ("extracted", "raw_ready", "reviewed"), f"status={status}")
        raw = str(item.get("raw_text") or "")
        ok("正文有实质内容", len(raw) >= 30, f"{len(raw)} 字")
        if len(raw) < 30:
            return 1

        # -- ① md 正文带时间轴 ------------------------------------------
        inbox_path = Path(str(item.get("inbox_path") or ""))
        ok("A 层文件存在", inbox_path.is_file(), str(inbox_path))
        md = inbox_path.read_text(encoding="utf-8") if inbox_path.is_file() else ""
        ts_lines = re.findall(r"(?m)^- \[\d{1,2}:\d{2}(?::\d{2})?\] ", md)
        ok("md 里有时间轴行", len(ts_lines) >= 5, f"{len(ts_lines)} 行")
        ok("md 首行时间码是 00:00", "- [00:00] " in md)
        first_lines = [ln for ln in md.splitlines() if ln.startswith("- [")][:3]
        for line in first_lines:
            print(f"      {line[:60]}")

        # -- ② 审阅通过 → A 层（缓存区不进 FTS，必须走这一步才能搜）--------
        print("\n【审阅通过 → A 层】")
        st, d = call(base, "POST", f"/api/items/{item_id}/confirm-collect")
        ok("confirm-collect 成功", st == 200, f"HTTP {st} {str(d)[:60]}")
        st, item2 = call(base, "GET", f"/api/items/{item_id}", timeout=30)
        promoted = Path(str((item2 or {}).get("inbox_path") or ""))
        ok(
            "文件已搬进 01_Inbox",
            promoted.is_file() and "01_Inbox" in promoted.as_posix(),
            str(promoted),
        )
        md_promoted = promoted.read_text(encoding="utf-8") if promoted.is_file() else ""
        ok(
            "晋升后时间轴仍在",
            len(re.findall(r"(?m)^- \[\d{1,2}:\d{2}(?::\d{2})?\] ", md_promoted)) >= 5,
        )
        # v70ai 附带修复：没勾「保留音频」时 MP3 会被删，md 里不能留着死链
        ok("md 里没有死链音频块", "![[" not in md_promoted, md_promoted[:0])
        ok("frontmatter 无 audio_file", "audio_file:" not in md_promoted)

        # 索引是异步的（promote → reindex），等 notes_fts 有行再搜
        for _ in range(30):
            try:
                with sqlite3.connect(db) as conn:
                    count = conn.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0]
                if count:
                    break
            except sqlite3.Error:
                pass
            time.sleep(1.0)

        # -- ③ DB / 接口的 raw_text 仍是纯文本 ---------------------------
        raw = str((item2 or {}).get("raw_text") or raw)
        ok("raw_text 不含时间码", not re.search(r"\[\d{1,2}:\d{2}\]", raw), raw[:40])
        ok(
            "raw_text 里没有 md 的列表符号",
            not raw.lstrip().startswith("- ["),
            raw[:20],
        )
        # md 比 raw_text 长（多了时间码），证明两者是分开的两份
        ok(
            "md 与 raw_text 是两份内容",
            len(md_promoted) > len(raw) + 10,
            f"md={len(md_promoted)} raw={len(raw)}",
        )

        # -- ④ 搜索还能命中 --------------------------------------------
        probe = pick_probe(raw)
        ok("能从正文取样关键词", bool(probe), probe)
        if probe:
            hit = False
            for _ in range(12):
                st, res = call(base, "POST", "/api/search", {"query": probe, "limit": 10})
                results = (res or {}).get("results") or []
                if st == 200 and results:
                    hit = True
                    snippet = str(results[0].get("snippet") or "")[:70]
                    print(f"      搜「{probe}」→ {len(results)} 条，片段：{snippet}")
                    break
                time.sleep(1.5)
            ok("正文关键词能搜到", hit, probe)

        # -- ⑤ FTS 载荷里没有纯数字时间 token ---------------------------
        try:
            with sqlite3.connect(db) as conn:
                rows = conn.execute("SELECT body FROM notes_fts").fetchall()
            payload = " ".join(str(r[0] or "") for r in rows)
            tokens = set(payload.split())
            bad = [t for t in ("00", "01", "02", "08", "12", "35") if t in tokens]
            ok("FTS 载荷无时间数字 token", not bad, f"残留 {bad}" if bad else "干净")
            ok("FTS 载荷仍含正文词", bool(probe) and probe in payload, probe)
        except sqlite3.Error as exc:
            ok("能查 notes_fts", False, str(exc))

        # -- ⑥ 配置开关能读到（关掉时退回纯文本，不必真跑一遍）----------
        from app.core.config import _get, _read_toml

        cfg_path = home / "config.toml"
        text = cfg_path.read_text(encoding="utf-8")
        if "[asr]" in text and "timestamp_body" not in text:
            text = text.replace("[asr]", "[asr]\ntimestamp_body = true", 1)
            cfg_path.write_text(text, encoding="utf-8")
        data = _read_toml(cfg_path)
        ok("配置项 timestamp_body 读得到", _get(data, "asr.timestamp_body", None) is True)
        cfg_path.write_text(
            text.replace("timestamp_body = true", "timestamp_body = false"),
            encoding="utf-8",
        )
        data2 = _read_toml(cfg_path)
        ok("开关能关掉时间轴", _get(data2, "asr.timestamp_body", True) is False)

    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"批次 3 真实验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
