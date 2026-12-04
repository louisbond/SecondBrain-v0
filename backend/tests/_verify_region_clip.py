"""逐帧对比「全图 OCR」与「内容区裁剪 OCR」。

不截取视频（编码/文件名会引入噪声），直接在原始视频的采样帧上
跑两种识别路径，比行数与界面噪声。

判据：内容区裁剪后的噪声行数应显著低于全图。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import av  # noqa: E402

VIDEOS = [
    ("PS教学", Path("D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4")),
    ("口播", Path("D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/070e3c11ae5ab10e1f6a18dacb632656.mp4")),
]

NOISE_HINTS = ("弹幕", "大会员", "开年混剪", "花瓣网", "已关闭", "搜索", "发送", "礼仪", "CHS")
N_FRAMES = 6


def sample(path: Path, n: int = N_FRAMES):
    with av.open(str(path)) as c:
        st = next((s for s in c.streams if s.type == "video"), None)
        if st is None:
            return []
        dur = (c.duration / 1_000_000) if c.duration else 0
        targets = [dur * (0.10 + 0.80 * i / max(1, n - 1)) for i in range(n)]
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
            print(f"### {label}: 文件不存在")
            continue
        frames = sample(path)
        if not frames:
            print(f"### {label}: 无帧")
            continue

        old_all: list[str] = []
        new_all: list[str] = []
        skipped = 0
        cropped = 0

        for _stamp, img in frames:
            # 旧：全图识别（等同于改动前的 _recognize_frame 全图分支）
            old_all.extend(t for t, _s, _y in svc._recognize(img))

            # 新：先定内容区，再裁剪识别
            region = svc._detect_region([(0.0, img)], probe_frames=1)
            if region is None:
                skipped += 1
                continue
            cropped += 1
            new_all.extend(t for t, _s, _y in svc._recognize_region(img, region))

        print(f"\n### {label}  （{len(frames)} 帧）")
        print(f"  旧(全图): {len(old_all):3d} 行，噪声 {noise(old_all):2d} 行")
        print(f"  新(区域): {len(new_all):3d} 行，噪声 {noise(new_all):2d} 行"
              f"   （裁剪 {cropped} 帧 / 跳过 {skipped} 帧）")
        if new_all:
            print("  新结果样例:")
            for t in new_all[:6]:
                print(f"    + {t[:56]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
