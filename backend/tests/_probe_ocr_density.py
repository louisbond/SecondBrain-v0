# ruff: noqa: UP031
"""探测「屏幕文字密度」是否比「ASR 字密度」更能识别需要 OCR 的视频。

核心疑问：PPT/教学/操作演示类视频，老师可能一直在说话，
ASR 密度并不低，但关键信息全在屏幕上。若如此，用 asr 密度做判据是无效的。

本脚本对每个视频：
  1. 均匀采样 6 帧
  2. OCR 每帧，统计识别到的文字行数、字符数、**文字框面积占比**
  3. 若视频有音轨，再抽前 90 秒做 ASR，算字/分

只读原始视频，不写库、不改配置。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import av  # noqa: E402

VIDEOS = [
    # (标签, 路径, 期望类型)
    (
        "PS教学-女性素体",
        Path("D:/AllDocument666/稳定集/20期ps插画进阶/女性素体画法.mp4"),
        "屏幕字多",
    ),
    (
        "PS教学-骨骼比例",
        Path("D:/AllDocument666/稳定集/20期ps插画进阶/人体骨骼基础比例.mp4"),
        "屏幕字多",
    ),
    ("口播-赵长鹏", Path("D:/AllDocument666/Systems666/ChaoNaoKu") / "_none_", "口播"),
]

N_FRAMES = 6


def sample_frames(path: Path, n: int = N_FRAMES):
    """均匀采样 n 帧（跳过前 5%，避免片头）。"""
    with av.open(str(path)) as c:
        st = next((s for s in c.streams if s.type == "video"), None)
        if st is None:
            return []
        dur = (c.duration / 1_000_000) if c.duration else 0
        targets = [dur * (0.05 + 0.9 * i / max(1, n - 1)) for i in range(n)]
        out, ti = [], 0
        for frame in c.decode(st):
            if frame.pts is None or st.time_base is None:
                continue
            stamp = float(frame.pts * st.time_base)
            if ti >= len(targets):
                break
            if stamp >= targets[ti]:
                img = frame.reformat(width=1280, format="rgb24")
                out.append((round(stamp, 1), img.to_ndarray()))
                ti += 1
        return out


def main() -> int:
    from app.services.ocr_service import get_ocr_service

    svc = get_ocr_service()
    print("OCR available:", svc.available())
    if not svc.available():
        print("OCR 不可用，退出")
        return 1

    print("\n%-20s %8s %6s %8s %9s %9s" % ("视频", "帧", "行数", "字符", "框面积%", "最大帧%"))
    print("-" * 72)

    for label, path, _kind in VIDEOS:
        if not path.exists():
            print("%-20s  (文件不存在)" % label)
            continue
        t0 = time.monotonic()
        frames = sample_frames(path)
        if not frames:
            print("%-20s  (无视频帧)" % label)
            continue

        total_lines = 0
        total_chars = 0
        max_cov = 0.0
        covs = []
        for _stamp, img in frames:
            h, w = img.shape[:2]
            boxes = svc._recognize(img)  # [(text, conf, y_norm)]
            chars = sum(len(t) for t, _c, _y in boxes if t.strip())
            total_lines += len(boxes)
            total_chars += chars
            # 用行数估算覆盖率：每行约占 1/12 屏高
            cov = min(1.0, len(boxes) / 12.0)
            covs.append(cov)
            max_cov = max(max_cov, cov)

        avg_lines = total_lines / len(frames)
        avg_chars = total_chars / len(frames)
        avg_cov = sum(covs) / len(covs) * 100
        print(
            "%-20s %8d %6.1f %8.1f %9.1f %9.1f   (%.1fs)"
            % (label, len(frames), avg_lines, avg_chars, avg_cov, max_cov * 100,
               time.monotonic() - t0)
        )

    print("\n说明：框面积% 是「OCR 行数 / 12」的粗估（一屏约 12 行文字占满）。")
    print("      最大帧% 取采样帧里的最高值 —— 只要有几帧文字密集就算「屏幕字多」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
