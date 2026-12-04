"""批次 5 阈值标定：用真实素材批量统计（v70au）。

## 为什么重跑

`docs/OCR_THRESHOLD_STUDY.md` 是 2026-11-25 用 **5 个样本**做的，
而且当时用的是**研究脚本**（区分行数与字符数）。生产代码
`probe_text_density` 把这个统计写成了"行数"却叫 `mid_chars`，
导致 `sparse_mid_chars >= 60` 这条判据**从上线起从未命中过**。

现在有 **17 个 PS 教学视频**（桌面录屏，目标场景）+ 用户库里的口播素材，
可以真正标定阈值。

## 统计口径

每个视频均匀采样 N 帧，按 y 分区统计：
  · `edge_lines` —— y<0.12 或 y>0.88 的行数（标签栏/任务栏/菜单）
  · `mid_lines`  —— 中部的**行数**
  · `mid_chars`  —— 中部的**字符数**

然后看两个判据各自的分离度：
  判据 A：`edge_lines >= 8`（是不是桌面录屏）
  判据 B：`mid_chars >= 60`（屏幕中部有没有正文）

## 期望

· 教学类（17 个）：两个判据至少一个命中
· 口播类（库里）：两个判据都不该命中

用法：
    python tests/_calibrate_ocr_threshold.py            # 全量
    python tests/_calibrate_ocr_threshold.py --limit 5  # 只跑前 5 个（试水）
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

TEACHING_DIR = Path("D:/AllDocument666/稳定集/20期ps插画进阶")
OUT_JSON = BACKEND.parent / "docs" / "_ocr_calibration.json"

#: 当前生产阈值
EDGE_THRESHOLD = 8.0
MID_CHARS_THRESHOLD = 60.0


def _episode_key(path: Path) -> tuple[int, str]:
    """按「第N课」排序，让输出顺序稳定。"""
    m = re.search(r"(\d+)", path.stem)
    return (int(m.group(1)) if m else 999, path.stem)


def collect_teaching(limit: int | None = None) -> list[tuple[str, Path]]:
    if not TEACHING_DIR.is_dir():
        return []
    files = sorted(TEACHING_DIR.glob("*.mp4"), key=_episode_key)
    if limit:
        files = files[:limit]
    return [(p.stem[:16], p) for p in files]


def collect_oral() -> list[tuple[str, Path]]:
    """口播素材 —— **对照组**，两个判据都不该命中。

    来源有两处：
      · 用户库里 `media_url` 指向 incoming 的原始视频（可能已被清理）
      · 桌面上的真实口播样本（研报/口播类，5 个）

    原来的阈值研究（`OCR_THRESHOLD_STUDY.md`）只有 3 个口播样本，
    而且是从库里 `media_url` 读的 —— 那些临时文件后来被清了，
    所以这次必须从桌面补，否则"分离度"根本算不出来。
    """
    import sqlite3

    out: list[tuple[str, Path]] = []
    seen: set[str] = set()

    def _add(label: str, p: Path) -> None:
        key = str(p.resolve()).lower()
        if key in seen or not p.is_file():
            return
        if p.suffix.lower() not in {".mp4", ".mkv", ".mov", ".webm"}:
            return
        seen.add(key)
        out.append((label[:16], p))

    db = Path("D:/AllDocument666/Systems666/SecondBrain/data/secondbrain.db")
    if db.is_file():
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            for r in c.execute(
                "SELECT title, media_url FROM items WHERE media_url LIKE 'file:%'"
            ):
                _add(str(r["title"] or ""), Path(str(r["media_url"])[5:]))

    # 桌面上的口播样本：文件名是内容哈希（平台保存的默认命名），
    # 用哈希前 8 位当标签，足够区分。
    desktop = Path("C:/Users/msxh2/a 常用/Desktop")
    if desktop.is_dir():
        for p in sorted(desktop.glob("*.mp4")):
            _add(f"口播-{p.stem[:8]}", p)

    return out


def probe(svc, label: str, path: Path, frames: int) -> dict:
    t0 = time.monotonic()
    d = svc.probe_text_density(str(path), frames=frames)
    d["label"] = label
    d["path"] = str(path)
    d["elapsed_s"] = round(time.monotonic() - t0, 1)
    return d


def verdict(d: dict) -> tuple[bool, str]:
    """按当前生产判据给出结论 + 命中的是哪条。"""
    if d["edge_lines"] >= EDGE_THRESHOLD:
        return True, "edge"
    if d["mid_chars"] >= MID_CHARS_THRESHOLD:
        return True, "mid"
    return False, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None, help="只跑前 N 个教学视频")
    ap.add_argument("--frames", type=int, default=4, help="每个视频采样帧数")
    args = ap.parse_args()

    from app.services.ocr_service import get_ocr_service

    svc = get_ocr_service()
    if not svc.available():
        print("OCR 不可用")
        return 1

    teaching = collect_teaching(args.limit)
    oral = collect_oral()
    if not teaching and not oral:
        print("没有可用素材")
        return 1

    print(f"样本：教学 {len(teaching)} 个，口播 {len(oral)} 个；"
          f"每视频 {args.frames} 帧\n")
    print(f"{'视频':<18} {'类型':>6} {'边缘行数':>10} {'中部行数':>10} "
          f"{'中部字符':>10} {'判定':>6} 命中判据")
    print("-" * 80)

    results: list[dict] = []
    for kind, group in (("教学", teaching), ("口播", oral)):
        for label, path in group:
            d = probe(svc, label, path, args.frames)
            d["kind"] = kind
            hit, why = verdict(d)
            d["trigger"] = hit
            d["trigger_by"] = why
            results.append(d)
            flag = "跑" if hit else "跳过"
            print(f"{label:<18} {kind:>6} {d['edge_lines']:>10.1f} "
                  f"{d['mid_lines']:>10.1f} {d['mid_chars']:>10.1f} "
                  f"{flag:>6} {why or '-'}  ({d['elapsed_s']:.0f}s)")

    OUT_JSON.write_text(
        json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    # ---------------- 统计 ----------------
    print("\n" + "=" * 80)
    print("统计")
    print("=" * 80)

    def stats(vals: list[float]) -> str:
        if not vals:
            return "（无）"
        vals = sorted(vals)
        n = len(vals)
        return (f"min={vals[0]:.1f}  p50={vals[n // 2]:.1f}  "
                f"max={vals[-1]:.1f}  n={n}")

    for field, th in (
        ("edge_lines", EDGE_THRESHOLD),
        ("mid_chars", MID_CHARS_THRESHOLD),
        ("mid_lines", None),
    ):
        print(f"\n{field}:")
        for kind in ("教学", "口播"):
            vals = [r[field] for r in results if r["kind"] == kind]
            mark = ""
            if th is not None:
                hit = sum(1 for v in vals if v >= th)
                mark = f"  ≥{th:g} 命中 {hit}/{len(vals)}"
            print(f"  {kind}: {stats(vals)}{mark}")

    # 分离度：教学最小值 vs 口播最大值
    print("\n分离度（教学 min / 口播 max）：")
    for field in ("edge_lines", "mid_chars", "mid_lines"):
        t = [r[field] for r in results if r["kind"] == "教学"]
        o = [r[field] for r in results if r["kind"] == "口播"]
        if t and o:
            gap = min(t) - max(o)
            flag = "完全分离" if gap > 0 else f"重叠 {abs(gap):.1f}"
            print(f"  {field:12s}: {min(t):8.1f} / {max(o):8.1f}  → {flag}")

    # 判据覆盖
    print("\n判据覆盖：")
    t_all = [r for r in results if r["kind"] == "教学"]
    o_all = [r for r in results if r["kind"] == "口播"]
    t_hit = [r for r in t_all if r["trigger"]]
    o_hit = [r for r in o_all if r["trigger"]]
    print(f"  教学命中：{len(t_hit)}/{len(t_all)}"
          f"（若 < 全部，漏掉的属于「该跑但没跑」）")
    print(f"  口播误杀：{len(o_hit)}/{len(o_all)}"
          f"（若 > 0，属于「不该跑却跑了」）")

    print("\n按判据拆开：")
    for why, name in (("edge", "边缘判据"), ("mid", "中部判据")):
        only = [r for r in t_all if r["trigger_by"] == why]
        print(f"  {name}单独命中：{len(only)} 个"
              + (f" —— {', '.join(r['label'] for r in only[:3])}" if only else ""))

    # 只有中部判据能救的（边缘不达标但中部达标）
    rescued = [
        r for r in t_all
        if r["edge_lines"] < EDGE_THRESHOLD and r["mid_chars"] >= MID_CHARS_THRESHOLD
    ]
    print(f"\n中部判据救回的视频（边缘不达标）：{len(rescued)} 个")
    for r in rescued:
        print(f"  {r['label']}: 边缘 {r['edge_lines']:.1f} / 中部字符 {r['mid_chars']:.1f}")

    print(f"\n结果已写入 {OUT_JSON}")
    print("提示：这些视频会真的跑 OCR（每个 20~100 秒），全量约 25 分钟。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
