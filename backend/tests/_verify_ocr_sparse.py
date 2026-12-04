"""验证 `sparse` 档：用生产代码的 probe_text_density 判定 5 个真实视频。

判据来自 docs/OCR_THRESHOLD_STUDY.md：
  edge_lines >= 8  → 桌面录屏，该跑 OCR
  mid_chars  >= 60 → 屏幕中部有正文，该跑 OCR

期望：
  PS教学 ×2  → 判定「跑」
  口播   ×3  → 判定「不跑」
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

CASES = [
    ("PS教学-女性素体", "D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4", True),
    ("PS教学-骨骼比例", "D:/AllDocument666/稳定集/20期ps插画进阶/人体骨骼基础比例.mp4", True),
    ("口播-070e3c11",
     "D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/070e3c11ae5ab10e1f6a18dacb632656.mp4", False),
    ("口播-d1936289",
     "D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/d1936289416402820259e5885092939a.mp4", False),
    ("口播-80846c30",
     "D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/80846c3001c5b85fc712bc4188a68795.mp4", False),
]

FAILS: list[str] = []


def main() -> int:
    from app.core.config import get_config
    from app.services.ocr_service import get_ocr_service

    cfg = get_config().ocr
    svc = get_ocr_service()
    print(f"OCR available: {svc.available()}")
    print(f"阈值: edge>={cfg.sparse_edge_lines}  mid>={cfg.sparse_mid_chars}"
          f"  frames={cfg.sparse_probe_frames}\n")

    print(f"{'视频':<18}{'边缘行数':>9}{'中部字符':>9}{'判定':>7}{'期望':>7}{'耗时':>8}")
    print("-" * 62)

    for label, path, expect_ocr in CASES:
        p = Path(path)
        if not p.exists():
            print(f"{label:<18}  (文件不存在)")
            FAILS.append(f"{label}: 文件不存在")
            continue
        t0 = time.monotonic()
        d = svc.probe_text_density(path, frames=cfg.sparse_probe_frames)
        el = time.monotonic() - t0

        edge = d["edge_lines"]
        mid = d["mid_chars"]
        will_ocr = edge >= cfg.sparse_edge_lines or mid >= cfg.sparse_mid_chars

        ok = will_ocr == expect_ocr
        if not ok:
            FAILS.append(f"{label}: 判定 {will_ocr}，期望 {expect_ocr}"
                         f"（edge={edge:.1f} mid={mid:.1f}）")
        mark = "OK" if ok else "FAIL"
        print(f"{label:<18}{edge:>9.1f}{mid:>9.1f}"
              f"{'跑' if will_ocr else '不跑':>7}"
              f"{'跑' if expect_ocr else '不跑':>7}{el:>7.0f}s  [{mark}]")

    print()
    total = len(CASES)
    bad = len(FAILS)
    print(f"结果：{total - bad}/{total} 判定正确")
    for f in FAILS:
        print("  -", f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
