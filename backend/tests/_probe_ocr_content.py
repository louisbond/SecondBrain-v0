# ruff: noqa: UP031
"""区分「界面噪声」与「内容文字」。

上一版用「OCR 行数」当判据，实测被界面元素污染：
  · 浏览器标签栏（花瓣网-陪你做生活的设计师）
  · 任务栏时钟（2024/12/25 18:59）
  · 软件菜单快捷键（CHS / 日 / ^）

这些每帧都有，行数恒定在 10~35，**无法区分内容多寡**。

本脚本按 y 坐标分区统计，把边缘区域当噪声排除，只看画面中部的文字量。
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
    # 对照组：口播类（无屏幕字），验证判据能否区分
    ("口播-070e3c11", Path("D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/070e3c11ae5ab10e1f6a18dacb632656.mp4")),
    ("口播-d1936289", Path("D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/d1936289416402820259e5885092939a.mp4")),
    ("口播-80846c30", Path("D:/AllDocument666/123下载/zhiNaoKu(2)/视频集/80846c3001c5b85fc712bc4188a68795.mp4")),
]

N = 8
#: 只在 y ∈ [0.12, 0.88] 之间统计，避开标签栏(顶部)与任务栏(底部)
Y_LO, Y_HI = 0.12, 0.88


def sample(path: Path, n: int = N):
    with av.open(str(path)) as c:
        st = next((s for s in c.streams if s.type == "video"), None)
        if st is None:
            return []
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
                out.append((round(stamp, 1), frame.reformat(width=1280, format="rgb24").to_ndarray()))
                ti += 1
        return out


def main() -> int:
    from app.services.ocr_service import get_ocr_service

    svc = get_ocr_service()
    print("%-18s %6s %8s %9s %9s %9s" % ("视频", "帧", "中部行数", "中部字符", "边缘行数", "内容帧%"))
    print("-" * 70)

    for label, path in VIDEOS:
        if not path.exists():
            print(f"{label:<18}  (不存在)")
            continue
        frames = sample(path)
        if not frames:
            print(f"{label:<18}  (无帧)")
            continue

        mid_lines = mid_chars = edge_lines = 0
        content_frames = 0
        for _s, img in frames:
            boxes = svc._recognize(img)
            m_lines = [b for b in boxes if Y_LO <= b[2] <= Y_HI and len(b[0].strip()) >= 2]
            e_lines = [b for b in boxes if not (Y_LO <= b[2] <= Y_HI)]
            mid_lines += len(m_lines)
            mid_chars += sum(len(b[0]) for b in m_lines)
            edge_lines += len(e_lines)
            # 「内容帧」= 中部有 >=5 行、>=30 字的帧
            if len(m_lines) >= 5 and sum(len(b[0]) for b in m_lines) >= 30:
                content_frames += 1

        nf = len(frames)
        print(
            "%-18s %6d %8.1f %9.1f %9.1f %8.0f%%"
            % (label, nf, mid_lines / nf, mid_chars / nf, edge_lines / nf,
               content_frames / nf * 100)
        )

    print(f"\n中部 = y∈[{Y_LO:.2f}, {Y_HI:.2f}]，避开浏览器标签与任务栏")
    print("内容帧% = 中部识别出 >=5 行且 >=30 字的帧占比")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
