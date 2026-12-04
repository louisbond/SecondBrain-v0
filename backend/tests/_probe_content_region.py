"""多帧实测：内容区检测把哪些帧判成「有正文」，OCR 出来什么。

三种判定：
  region      → 只 OCR 该区域
  whole       → 文字铺满整帧，全图 OCR
  no_content  → 只有界面元素，跳过

对每个视频统计三种判定的帧数分布 + 噪声行数。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import av  # noqa: E402

VIDEOS = [
    ("PS教学-女性素体", Path("D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4")),
    ("PS教学-骨骼比例", Path("D:/AllDocument666/稳定集/20期ps插画进阶/人体骨骼基础比例.mp4")),
    ("口播-070e3c11",
     Path("D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/070e3c11ae5ab10e1f6a18dacb632656.mp4")),
]

NOISE_HINTS = ("弹幕", "大会员", "开年混剪", "花瓣网", "已关闭", "搜索", "发送", "礼仪", "CHS")
N_FRAMES = 6


def sample(path: Path, n: int = N_FRAMES):
    with av.open(str(path)) as c:
        st = next((s for s in c.streams if s.type == "video"), None)
        dur = (c.duration / 1_000_000) if c.duration else 0
        targets = [dur * (0.08 + 0.84 * i / max(1, n - 1)) for i in range(n)]
        out, ti = [], 0
        for frame in c.decode(st):
            if frame.pts is None or st.time_base is None:
                continue
            stamp = float(frame.pts * st.time_base)
            if ti >= len(targets):
                break
            if stamp >= targets[ti]:
                out.append((round(stamp, 1),
                            frame.reformat(width=1280, format="rgb24").to_ndarray()))
                ti += 1
        return out


def noise(lines: list[str]) -> int:
    return sum(1 for t in lines if any(h in t for h in NOISE_HINTS))


def main() -> int:
    from app.services.ocr_service import get_ocr_service

    svc = get_ocr_service()
    if not svc.available():
        print("OCR 不可用")
        return 1

    for label, path in VIDEOS:
        if not path.exists():
            print(f"\n### {label}  (文件不存在)")
            continue
        frames = sample(path)
        if not frames:
            print(f"\n### {label}  (无帧)")
            continue

        n_region = n_whole = n_none = 0
        kept_texts: list[str] = []
        dropped_texts: list[str] = []

        for stamp, img in frames:
            boxes = svc._recognize_boxes(img)
            all_texts = [b.text for b in boxes]
            region = svc._detect_region([(0.0, img)], probe_frames=1)
            mid = sum(1 for b in boxes if 0.12 <= b.cy <= 0.88 and len(b.text.strip()) >= 2)
            cover = 0.0
            if boxes:
                ux0 = min(b.x0 for b in boxes)
                uy0 = min(b.y0 for b in boxes)
                ux1 = max(b.x1 for b in boxes)
                uy1 = max(b.y1 for b in boxes)
                cover = (ux1-ux0)*(uy1-uy0)
            print(f"  [{stamp:6.1f}s] 框{len(boxes):3d} 中部{mid:3d} 并集覆盖{cover:.2f} "
                  f"-> {'裁剪' if region else '跳过'}")

            if region is not None:
                n_region += 1
                kept_texts.extend(t for t, _s, _y in svc._recognize_region(img, region))
            elif False:
                pass
            else:
                n_none += 1
                dropped_texts.extend(all_texts)

        print(f"\n### {label}  （{len(frames)} 帧）")
        print(f"  判定分布: 裁剪OCR {n_region} 帧 / 全图OCR {n_whole} 帧 / 跳过 {n_none} 帧")
        print(f"  保留文字: {len(kept_texts)} 行，噪声 {noise(kept_texts)} 行")
        print(f"  丢弃文字: {len(dropped_texts)} 行，噪声 {noise(dropped_texts)} 行")
        if kept_texts:
            print("  保留样例:")
            for t in kept_texts[:5]:
                print(f"    + {t[:56]}")
        if dropped_texts:
            print("  丢弃样例:")
            for t in dropped_texts[:5]:
                print(f"    - {t[:56]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
