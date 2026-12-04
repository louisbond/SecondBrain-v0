"""验证：强制转写 + 不保留音频 → 音频必须被删（含失败路径，v70t）。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def main() -> int:
    home = Path(tempfile.mkdtemp(prefix="sb-aud2-")).resolve()
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")

    from app.core.config import get_config
    from app.core.db import get_db

    cfg = get_config()
    audio_dir = Path(cfg.data_dir) / "cache" / "review" / "assets" / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    db = get_db()

    from app.workers.pipeline import _mark_raw_ready

    cases = [
        ("成功转写/不保留", "extracting", 0, True),
        ("成功转写/保留", "extracting", 1, True),
    ]
    made = []
    for i, (label, st, collect, _) in enumerate(cases, start=1):
        mp3 = audio_dir / f"a{i}.mp3"
        mp3.write_bytes(b"mp3" * 300)
        cur = db.write(
            lambda conn, c=collect, p=mp3, idx=i, s=st: conn.execute(
                "INSERT INTO items(source_url, platform, title, status, "
                "collect_audio, audio_path, audio_hash, audio_ms) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (f"file://f{i}", "local", label, s, c,
                 str(p).replace("\\", "/"), "h", 1000),
            )
        )
        made.append((int(cur.lastrowid or 0), mp3, collect, label))

    print("=== 走完整的 _mark_raw_ready（转写成功路径）")
    for item_id, mp3, collect, label in made:
        _mark_raw_ready(item_id)
        row = db.query_one(
            "SELECT audio_path, status FROM items WHERE id = ?", (item_id,)
        )
        exists = mp3.is_file()
        print(
            f"  [{label}] collect={collect} → 文件{'还在' if exists else '已删'} "
            f"audio_path={row['audio_path']!r} status={row['status']}"
        )

    a, b = made
    ok_main = (not a[1].is_file()) and b[1].is_file()

    # ---- 失败路径：_back_to_pending 也要清 ----
    print()
    print("=== 转写失败路径（_back_to_pending）")
    mp3 = audio_dir / "fail.mp3"
    mp3.write_bytes(b"mp3" * 300)
    cur = db.write(
        lambda conn, p=mp3: conn.execute(
            "INSERT INTO items(source_url, platform, title, status, "
            "collect_audio, audio_path, audio_hash, audio_ms) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("file://fail", "local", "失败测试", "extracting", 0,
             str(p).replace("\\", "/"), "h", 1000),
        )
    )
    fid = int(cur.lastrowid or 0)
    from app.workers.pipeline import _back_to_pending

    _back_to_pending(fid, "模拟转写失败")
    row = db.query_one("SELECT audio_path, status FROM items WHERE id = ?", (fid,))
    fail_exists = mp3.is_file()
    print(
        f"  失败条目 collect=0 → 文件{'还在 ★问题★' if fail_exists else '已删'} "
        f"audio_path={row['audio_path']!r} status={row['status']}"
    )

    print()
    allok = ok_main and not fail_exists
    if ok_main and fail_exists:
        print("✗ 主路径正常，但**失败路径的音频没被清理** —— 需要补")
    elif allok:
        print("✓ 成功/失败两条路径都按 collect_audio 处理")
    else:
        print("✗ 主路径就有问题")
    return 0 if allok else 1


if __name__ == "__main__":
    raise SystemExit(main())
