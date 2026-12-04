"""批次 7 验收：两处工具栏的几何必须一致（v70an）。

原计划的验收标准是「用 `_real_ui_test.py` 量几何坐标对比」。这里直接量
**同一组 CSS 类**在采集区审阅与加工区核准两页的实际渲染尺寸：

| 指标 | 为什么重要 |
|---|---|
| `.rv-names` 的高度 | 固定 76px；如果一处被 `flex:1` 压成 30px，说明 CSS 顺序错了 |
| `.rv-name` 的首个胶囊高度 | 折两行时应该 ~34px；被 nowrap 压成一行说明折行没生效 |
| 胶囊的 max-width | 520px；一处 220 说明旧样式没删干净 |
| `.rv-ops` 相对 `.rv-names` 的纵向位置 | 操作行必须在上（order:1） |
| 字号 / 圆角 / 内边距 | 视觉一致性的硬指标 |

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v70an_toolbar_parity.py
    SB_EXE=1 ...  # 验打包产物
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

DEPLOY = Path(os.environ.get("SB_EXE_DIR") or "D:/AllDocument666/Systems666/SecondBrain")
OUT = BACKEND_DIR.parent / "docs" / "shots-v70an"

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []

#: 量什么。每一项都在两页各取一次，然后比对。
MEASURE_JS = """
JSON.stringify((() => {
  const bar = document.querySelector('.rv-bar');
  const names = document.querySelector('.rv-names');
  const chip = document.querySelector('.rv-name');
  const ops = document.querySelector('.rv-ops');
  const left = document.querySelector('.rv-ops-left');
  const right = document.querySelector('.rv-ops-right');
  const cs = (el) => el ? getComputedStyle(el) : null;
  const box = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)};
  };
  const ncs = cs(names), ccs = cs(chip);
  return {
    bar: box(bar),
    names: box(names),
    chip: box(chip),
    ops: box(ops),
    left: box(left),
    right: box(right),
    namesHeight: ncs ? ncs.height : '',
    namesOverflowY: ncs ? ncs.overflowY : '',
    chipMaxWidth: ccs ? ccs.maxWidth : '',
    chipFontSize: ccs ? ccs.fontSize : '',
    chipRadius: ccs ? ccs.borderRadius : '',
    chipPadding: ccs ? ccs.padding : '',
    chipClamp: ccs ? ccs.webkitLineClamp : '',
    barFlexDir: cs(bar) ? cs(bar).flexDirection : '',
    opsOrder: cs(ops) ? cs(ops).order : '',
    namesOrder: ncs ? ncs.order : '',
    chipCount: document.querySelectorAll('.rv-name').length
  };
})())
"""


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
    else:
        FAILED.append((name, detail))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"   [{detail}]" if detail else ""))


def seed(home: Path) -> None:
    """造 3 条素材，标题**必须真的超出 2 行**才能验到折行逻辑。

    第一版用的 42 字标题在 484px 宽、12px 字号下正好一行放得下 ——
    量出来的高度 27px（单行），"折行"这一项其实是假绿。
    现在用 110 字，约 3 行，必然被 `-webkit-line-clamp: 2` 截到 2 行，
    高度会明显大于单行。
    """
    inbox = home / "vault" / "01_Inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    db = home / "data" / "secondbrain.db"
    long_title = (
        "22岁中国小伙大三辍学用赵长鹏的8000万天使投资做出海AI产品年营收破亿的真实故事"
        "他是安徽富阳小城走出来的00后从小就对计算机着迷高中毕业自学编程大学读到大三退学"
        "然后拿到币安创始人的第一笔钱开始做AI出海工具三年做到年营收破亿"
    )
    conn = sqlite3.connect(db)
    try:
        for i in range(3):
            md = inbox / f"演示{i}.md"
            md.write_text(f"# 原始内容：{long_title}\n\n正文\n", encoding="utf-8")
            conn.execute(
                "INSERT INTO items(source_url, platform, title, status, raw_text, "
                "inbox_path, extractor, created_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"file://demo{i}",
                    "local",
                    long_title,
                    "pending_review",
                    "演示正文",
                    md.as_posix(),
                    "file_upload",
                    time.strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
        conn.commit()
    finally:
        conn.close()


async def main() -> int:
    import _check_v67_ui as ui
    from cdp_client import Browser
    from test_isolation import make_isolated_home

    OUT.mkdir(parents=True, exist_ok=True)
    home = make_isolated_home("sb_parity_")
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()

    use_exe = os.environ.get("SB_EXE") == "1"
    if use_exe:
        env = {
            **os.environ,
            "SECOND_BRAIN_HOME": str(home),
            "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
        }
        proc = subprocess.Popen(
            [str(DEPLOY / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
            cwd=str(DEPLOY), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        print("模式：打包产物 exe")
    else:
        proc = ui.start_server(port)
        print("模式：源码 uvicorn")
    base = f"http://127.0.0.1:{port}"
    print(f"隔离库：{home}")

    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(150):
            try:
                with op.open(f"{base}/api/health", timeout=3) as r:
                    if r.status == 200:
                        break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.4)

        for _ in range(120):
            try:
                with sqlite3.connect(home / "data" / "secondbrain.db") as c:
                    c.execute("SELECT 1 FROM items LIMIT 1")
                break
            except sqlite3.Error:
                time.sleep(0.5)
        seed(home)
        time.sleep(2.0)

        async with Browser() as b:
            print("\n【采集区审阅 /workbench】")
            await b.goto(f"{base}/workbench", settle=5.0)
            await asyncio.sleep(1.5)
            a = json.loads(str(await b.eval(MEASURE_JS)))
            print("   " + json.dumps(a, ensure_ascii=False))
            await b.screenshot(str(OUT / "01-采集区审阅.png"))

            print("\n【加工区核准 /process】")
            await b.goto(f"{base}/process", settle=5.0)
            await asyncio.sleep(1.5)
            bb = json.loads(str(await b.eval(MEASURE_JS)))
            print("   " + json.dumps(bb, ensure_ascii=False))
            await b.screenshot(str(OUT / "02-加工区核准.png"))

        print("\n【两处一致性】")
        ok("两页都渲染出工具栏", bool(a.get("names")) and bool(bb.get("names")),
           f"names={'有' if a.get('names') else '无'}/{'有' if bb.get('names') else '无'}")
        if not (a.get("names") and bb.get("names")):
            return 1

        for key in (
            "namesHeight",
            "namesOverflowY",
            "chipMaxWidth",
            "chipFontSize",
            "chipRadius",
            "chipPadding",
            "chipClamp",
            "barFlexDir",
            "opsOrder",
            "namesOrder",
        ):
            ok(f"{key} 一致", a.get(key) == bb.get(key), f"{a.get(key)} vs {bb.get(key)}")

        # 关键：文件名区高度必须是 76px（不是被 flex:1 压扁的 30px）
        ok("文件名区高度 = 76px", a.get("namesHeight") == "76px", str(a.get("namesHeight")))
        # 胶囊必须折行（line-clamp 2），max-width 520
        ok("胶囊允许折两行", str(a.get("chipClamp")) == "2", str(a.get("chipClamp")))
        ok("胶囊 max-width = 520px", a.get("chipMaxWidth") == "520px", str(a.get("chipMaxWidth")))
        # 操作行在文件名行**上方**（order 生效）
        ok(
            "操作行在文件名上方（采集区）",
            a["ops"]["y"] < a["names"]["y"],
            f"ops.y={a['ops']['y']} names.y={a['names']['y']}",
        )
        ok(
            "操作行在文件名上方（核准区）",
            bb["ops"]["y"] < bb["names"]["y"],
            f"ops.y={bb['ops']['y']} names.y={bb['names']['y']}",
        )
        # 折行验证：**必须真的折**。单行胶囊约 27px（12px 字号 + 4px 上下内边距
# + 行高），折两行约 44~48px。断言 > 34 才能区分"真折了"和"一行放得下"。
        ok(
            "超长标题真的折成两行",
            int(a["chip"]["h"]) >= 34,
            f"{a['chip']['h']}px（单行约 27px）",
        )
        ok(
            "折行在两处一致",
            int(a["chip"]["h"]) == int(bb["chip"]["h"]),
            f"{a['chip']['h']} vs {bb['chip']['h']}",
        )

        # 左右两段：右段必须靠右（left.x + left.w <= right.x）
        if a.get("left") and a.get("right"):
            ok(
                "右段在左段右侧（采集区）",
                a["left"]["x"] + a["left"]["w"] <= a["right"]["x"] + 2,
                f"{a['left']['x'] + a['left']['w']} <= {a['right']['x']}",
            )
        ok("胶囊数量一致（3 条素材）", a["chipCount"] == 3 and bb["chipCount"] == 3,
           f"{a['chipCount']} vs {bb['chipCount']}")

    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"批次 7 几何一致性：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
