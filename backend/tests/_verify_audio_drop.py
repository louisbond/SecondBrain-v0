"""验证：没勾「保留音频」时，转写完成后音频真的被删掉（v70q）。"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


def main() -> int:
    import os

    home = Path(tempfile.mkdtemp(prefix="sb-audio-")).resolve()
    os.environ["SECOND_BRAIN_HOME"] = str(home)
    os.environ["SECOND_BRAIN_CONFIG"] = str(home / "config" / "config.toml")

    from app.core.config import get_config
    from app.core.db import get_db

    cfg = get_config()
    data_dir = Path(cfg.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    audio_dir = data_dir / "cache" / "review" / "assets" / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    db = get_db()
    # 造两条：一条 collect_audio=0（该删）、一条 =1（该留）
    made = []
    for i, collect in enumerate((0, 1), start=1):
        mp3 = audio_dir / f"test{i}.mp3"
        mp3.write_bytes(b"fake-mp3" * 100)
        cur = db.write(
            lambda conn, c=collect, p=mp3, idx=i: conn.execute(
                "INSERT INTO items(source_url, platform, title, status, "
                "collect_audio, audio_path, audio_hash, audio_ms) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (f"file://a{idx}", "local", f"音频测试{idx}", "extracting",
                 c, str(p).replace("\\", "/"), "hash", 1000),
            )
        )
        made.append((int(cur.lastrowid or 0), mp3, collect))
    print("造了 2 条：", [(m[0], m[2]) for m in made])

    from app.workers.pipeline import _drop_audio_if_not_requested

    for item_id, mp3, collect in made:
        _drop_audio_if_not_requested(item_id)
        row = db.query_one(
            "SELECT audio_path, collect_audio FROM items WHERE id = ?", (item_id,)
        )
        exists = mp3.is_file()
        print(
            f"  id={item_id} collect_audio={collect} → 文件{'还在' if exists else '已删'} "
            f"audio_path={row['audio_path']!r}"
        )

    a, b = made
    ok = (
        (not a[1].is_file())          # 没勾 → 文件删掉
        and (b[1].is_file())          # 勾了 → 文件保留
        and db.query_one("SELECT audio_path FROM items WHERE id = ?", (a[0],))["audio_path"] == ""
        and db.query_one("SELECT audio_path FROM items WHERE id = ?", (b[0],))["audio_path"] != ""
    )
    print()
    print(
        "结论:",
        "✓ 未勾选时删音频、勾选时保留（字段也清空）"
        if ok
        else "✗ 音频去留不符合 collect_audio",
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
