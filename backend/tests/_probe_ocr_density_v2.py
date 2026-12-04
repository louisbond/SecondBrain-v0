"""批次 5 真实素材验证：屏幕文字密度判据。

## 要验的三件事

1. **`mid_chars` 到底是行数还是字符数**
   研究脚本（`_probe_ocr_density.py`）里 `mid` 统计的是 `sum(len(t))`（字符），
   而生产代码 `probe_text_density` 里是 `mid_total += 1`（**行数**）。
   字段名却叫 `mid_chars`、阈值 60 也按字符标定 —— 如果这里搞错，
   60 这个阈值就永远触发不了（一屏中部很难有 60 行文字）。

2. **边缘行数是否仍然完全分离**（教学类 vs 口播类）

3. **真实触发率**：拿用户库里的素材跑一遍，看判据是否合理

只读原始视频，不写库、不改配置。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

#: 用户真实素材目录（研究脚本用的那批）
CANDIDATES = [
    ("PS教学-女性素体", Path("D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4")),
    ("PS教学-骨骼比例", Path("D:/AllDocument666/稳定集/20期ps插画进阶/人体骨骼基础比例.mp4")),
]

#: 用户库里已有的真实素材（口播类，从 items 表读）
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".webm", ".flv", ".m4a", ".mp3", ".wav"}


def find_local_videos(limit: int = 6) -> list[tuple[str, Path]]:
    """从用户库里找本地视频（`file://` 来源或 source_path）。"""
    import sqlite3

    db = Path("D:/AllDocument666/Systems666/SecondBrain/data/secondbrain.db")
    if not db.is_file():
        return []
    out: list[tuple[str, Path]] = []
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute(
            "SELECT title, source_url, media_url FROM items "
            "WHERE source_url LIKE 'file://%' OR media_url LIKE 'file:%' "
            "ORDER BY id DESC"
        ).fetchall()
    for r in rows:
        for field in ("media_url", "source_url"):
            raw = str(r[field] or "")
            if not raw:
                continue
            p = Path(raw[7:] if raw.startswith("file://") else raw[5:] if raw.startswith("file:") else raw)
            if p.is_file() and p.suffix.lower() in VIDEO_EXT:
                out.append((str(r["title"] or p.stem)[:18], p))
                break
        if len(out) >= limit:
            break
    return out


def probe(label: str, path: Path, frames: int = 4) -> dict:
    """同时按「行数」和「字符数」两种口径统计，好对比。"""
    from app.services.ocr_service import get_ocr_service

    svc = get_ocr_service()
    samples, _ = svc._sample_frames(str(path))
    if not samples:
        return {"label": label, "error": "无视频帧"}

    step = max(1, len(samples) // max(1, frames))
    picked = samples[::step][:frames]

    edge_lines = 0
    mid_lines = 0
    mid_chars = 0
    edge_chars = 0
    n = len(picked)
    for _stamp, image in picked:
        for text, _score, y_norm in svc._recognize(image):
            t = text.strip()
            if len(t) < 2:
                continue
            if y_norm < 0.12 or y_norm > 0.88:
                edge_lines += 1
                edge_chars += len(t)
            else:
                mid_lines += 1
                mid_chars += len(t)

    return {
        "label": label,
        "frames": n,
        "edge_lines": round(edge_lines / n, 1),
        "edge_chars": round(edge_chars / n, 1),
        "mid_lines": round(mid_lines / n, 1),
        "mid_chars": round(mid_chars / n, 1),
        "path": str(path),
    }


def main() -> int:
    from app.core.config import get_config

    cfg = get_config().ocr
    print("当前配置：")
    print(f"  auto_trigger      = {cfg.auto_trigger}")
    print(f"  sparse_edge_lines = {cfg.sparse_edge_lines}")
    print(f"  sparse_mid_chars  = {cfg.sparse_mid_chars}")
    print(f"  sparse_probe_frames = {cfg.sparse_probe_frames}")
    print()

    videos: list[tuple[str, Path]] = []
    for label, p in CANDIDATES:
        if p.is_file():
            videos.append((label, p))
        else:
            print(f"（跳过 {label}：文件不存在）")
    lib = find_local_videos(4)
    if lib:
        print(f"库里找到 {len(lib)} 条本地素材")
        videos.extend(lib)
    if not videos:
        print("没有可用的真实视频")
        return 1

    print()
    print(f"{'视频':<20} {'帧':>5} {'边缘行数':>10} {'中部行数':>10} {'中部字符':>10} {'按行/按字判定':>10}")
    print("-" * 78)

    results = []
    for label, path in videos:
        t0 = time.monotonic()
        r = probe(label, path)
        r["elapsed"] = round(time.monotonic() - t0, 1)
        results.append(r)
        if "error" in r:
            print(f"{label:<20}  {r['error']}")
            continue

        # 两种口径分别判定
        by_lines = (
            r["edge_lines"] >= cfg.sparse_edge_lines
            or r["mid_lines"] >= cfg.sparse_mid_chars
        )
        by_chars = (
            r["edge_lines"] >= cfg.sparse_edge_lines
            or r["mid_chars"] >= cfg.sparse_mid_chars
        )
        verdict = f"{'跑' if by_lines else '跳'}/{'跑' if by_chars else '跳'}"
        if by_lines != by_chars:
            verdict += " ← **不一致**"
        print(
            f"{r['label']:<20} {r['frames']:>5} {r['edge_lines']:>10.1f} "
            f"{r['mid_lines']:>10.1f} {r['mid_chars']:>10.1f} {verdict:>10}  "
            f"({r['elapsed']:.1f}s)"
        )

    out = BACKEND.parent / "docs" / "_baseline_ocr_v2.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n结果已写入 {out}")

    # 一致性检查
    diff = [
        r for r in results
        if "error" not in r
        and (r["mid_lines"] >= cfg.sparse_mid_chars) != (r["mid_chars"] >= cfg.sparse_mid_chars)
    ]
    print()
    if diff:
        print(f"⚠️  {len(diff)} 个视频在两种口径下判定不同 —— "
              f"说明 mid_chars 的统计口径必须统一")
        for r in diff:
            print(f"   {r['label']}: 中部行数 {r['mid_lines']} / 中部字符 {r['mid_chars']}")
    else:
        print("两种口径判定一致（但这不证明实现正确，见文档）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
