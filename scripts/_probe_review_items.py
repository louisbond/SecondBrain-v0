"""一次性探查：data/cache/review/*.md 与 items 表的对应关系（只读）。

用途：为 P1「items 不可从 md 反推」提供实证清单。
不改任何东西，只打印。
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

# v58：双系统下 D 盘是另一个系统的写法，自动探测当前系统的部署目录
import os as _os

_ROOT = next(
    (Path(f"{d}:/AllDocument666/Systems666/SecondBrain")
     for d in "EDFGHIJKLMNOPQRSTUVWXYZ"
     if (Path(f"{d}:/AllDocument666/Systems666/SecondBrain") / "SecondBrain.exe").is_file()),
    Path(_os.environ.get("SECOND_BRAIN_APP", "E:/AllDocument666/Systems666/SecondBrain")),
)
REVIEW = _ROOT / "data" / "cache" / "review"
DB = str(_ROOT / "data" / "secondbrain.db")

FM = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n", re.S)


def parse_fm(text: str) -> dict[str, str]:
    m = FM.match(text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def main() -> int:
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    db: dict[str, tuple[int, str]] = {}
    for url, iid, status in c.execute("select source_url, id, status from items"):
        db[str(url)] = (int(iid), str(status))
    c.close()

    print(f"DB items: {len(db)} 条")
    for url, (iid, st) in sorted(db.items(), key=lambda x: x[1][0]):
        print(f"  id={iid:2}  {st:12}  {url[:70]}")

    print()
    hdr = f"{'文件':46} {'字节':>7} {'DB':>8} {'status':12} {'source_url'}"
    print(hdr)
    print("-" * len(hdr))
    orphans: list[tuple[Path, dict[str, str]]] = []
    for f in sorted(REVIEW.glob("*.md")):
        fm = parse_fm(f.read_text(encoding="utf-8"))
        url = fm.get("source_url", "")
        hit = db.get(url)
        mark = f"id={hit[0]}" if hit else "缺失"
        st = hit[1] if hit else "-"
        print(f"{f.name[:44]:46} {f.stat().st_size:>7} {mark:>8} {st:12} {url[:56]}")
        if not hit:
            orphans.append((f, fm))

    print()
    print(f"=== 有 md 但 items 表无对应记录：{len(orphans)} 条 ===")
    for f, fm in orphans:
        print(
            f"  {f.stat().st_size:>7}B  {fm.get('captured_at', '(无 captured_at)'):20}"
            f"  {fm.get('platform', '-'):9} {fm.get('extractor', '-'):16}  {f.name[:50]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())