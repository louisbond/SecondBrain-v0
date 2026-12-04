"""看 OCR 在真实视频帧上到底识别出了什么文字。

判断「行数」这个指标是否可信：若识别出的是绘图笔画噪点，
那用行数当判据就是错的。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import av  # noqa: E402

VIDEO = Path("D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4")


def main() -> int:
    from app.services.ocr_service import get_ocr_service

    svc = get_ocr_service()
    with av.open(str(VIDEO)) as c:
        st = next((s for s in c.streams if s.type == "video"), None)
        dur = (c.duration / 1_000_000) if c.duration else 0
        target = dur * 0.5
        for frame in c.decode(st):
            if frame.pts is None or st.time_base is None:
                continue
            stamp = float(frame.pts * st.time_base)
            if stamp < target:
                continue
            img = frame.reformat(width=1280, format="rgb24").to_ndarray()
            boxes = svc._recognize(img)
            print(f"帧 @ {stamp:.1f}s  识别 {len(boxes)} 行\n")
            for t, conf, y in boxes:
                print(f"  conf={conf:.2f}  y={y:.2f}  {t!r}")
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
