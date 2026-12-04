"""一次性探查：vault 四层 md 与 items / notes 表的覆盖关系（只读）。

用于确认「md 是不是都在库里」，为恢复方案定边界。
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

# v58：双系统下 D 盘是另一个系统的写法，自动探测当前系统的实际路径
import os as _os

VAULT = next(
    (Path(f"{d}:/AllDocument666/Systems666/ChaoNaoKu")
     for d in "EDFGHIJKLMNOPQRSTUVWXYZ"
     if Path(f"{d}:/AllDocument666/Systems666/ChaoNaoKu").is_dir()),
    Path(_os.environ.get("SECOND_BRAIN_VAULT", "E:/AllDocument666/Systems666/ChaoNaoKu")),
)
_ROOT = next(
    (Path(f"{d}:/AllDocument666/Systems666/SecondBrain")
     for d in "EDFGHIJKLMNOPQRSTUVWXYZ"
     if (Path(f"{d}:/AllDocument666/Systems666/SecondBrain") / "SecondBrain.exe").is_file()),
    Path("E:/AllDocument666/Systems666/SecondBrain"),
)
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
    urls = {str(r[0]) for r in c.execute("select source_url from items")}
    paths = {str(r[0]).replace("\\", "/") for r in c.execute("select note_path from notes")}
    c.close()
    print(f"DB items.source_url: {len(urls)}   DB notes.note_path: {len(paths)}\n")

    hdr = f"{'字节':>8} {'items':>7} {'notes':>7}  文件"
    print(hdr)
    print("-" * 78)
    miss_items = miss_notes = 0
    for f in sorted(VAULT.rglob("*.md")):
        fm = parse_fm(f.read_text(encoding="utf-8", errors="replace"))
        su = fm.get("source_url", "")
        if su:
            in_items = "Y" if su in urls else "缺"
        else:
            in_items = "n/a"
        in_notes = "Y" if f.as_posix() in paths else "缺"
        if in_items == "缺":
            miss_items += 1
        if in_notes == "缺":
            miss_notes += 1
        rel = f.relative_to(VAULT).as_posix()
        print(f"{f.stat().st_size:>8} {in_items:>7} {in_notes:>7}  {rel[:56]}")

    print()
    print(f"items 缺: {miss_items}   notes 缺: {miss_notes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())