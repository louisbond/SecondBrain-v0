"""批次 8.2 界面截图：素材卡上的失败说明块（v70al）。

用**部署目录的 exe**跑，HOME 用隔离库：需要一条失败条目，
而用户的真实库里不该为了截图造失败数据。

造三种典型失败（写入被拒 / 没读到人声 / 未知码），逐个选中截图，
验证「标题是人话、建议能读懂、按钮摆在该摆的地方」。
"""

from __future__ import annotations

import asyncio
import json
import os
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

from cdp_client import Browser  # noqa: E402

#: 边打包边改过代码时用 `SB_EXE` 指到新产物，免得拿旧 exe 截图
DEPLOY = Path(os.environ.get("SB_EXE") or "D:/AllDocument666/Systems666/SecondBrain")
OUT = BACKEND_DIR.parent / "docs" / "shots-v70al"

#: 三条典型失败：具体异常 / 业务语义 / 未知码兜底
CASES = [
    (
        "演示-写入被拒.mp4",
        "extract_failed",
        "extract_failed",
        "PermissionError: [WinError 5] 拒绝访问。: "
        "'D:\\AllDocument666\\SecondBrain\\data\\cache\\incoming\\new_34882308.mp4'",
    ),
    (
        "演示-没读到人声.mp4",
        "extracted",
        "asr_failed",
        "本地转写没识别出任何语音（可能只有背景音乐）",
    ),
    (
        "演示-未知原因.mp4",
        "extract_failed",
        "brand_new_code",
        "RuntimeError: 解析器内部断言失败",
    ),
]


def seed(home: Path) -> list[int]:
    db = home / "data" / "secondbrain.db"
    ids: list[int] = []
    conn = sqlite3.connect(db)
    try:
        for title, status, reason, detail in CASES:
            cur = conn.execute(
                "INSERT INTO items(source_url, platform, title, status, error_reason, "
                "error_detail, extractor, created_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"file://demo-{title}",
                    "local",
                    title,
                    status,
                    reason,
                    detail,
                    "file_upload",
                    time.strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
            ids.append(int(cur.lastrowid or 0))
        conn.commit()
    finally:
        conn.close()
    return ids


async def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    OUT.mkdir(parents=True, exist_ok=True)
    home = make_isolated_home("sb_failui_")
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    env = {
        **os.environ,
        "SECOND_BRAIN_HOME": str(home),
        "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
    }
    proc = subprocess.Popen(
        [str(DEPLOY / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
        cwd=str(DEPLOY),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    ready = False
    for _ in range(150):
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):  # noqa: S310
                ready = True
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    if not ready:
        print("服务没起来")
        proc.terminate()
        return 1

    try:
        # 迁移建表后才能插
        for _ in range(120):
            try:
                with sqlite3.connect(home / "data" / "secondbrain.db") as conn:
                    conn.execute("SELECT 1 FROM items LIMIT 1")
                break
            except sqlite3.Error:
                time.sleep(0.5)
        ids = seed(home)
        print("造了 3 条失败素材：", ids)
        # 让后端缓存（1.2s）过期
        time.sleep(2.0)

        async with Browser() as b:
            await b.goto(f"{base}/workbench", settle=4.0)
            for idx in range(1, len(ids) + 1):
                picked = await b.eval(
                    f"""(() => {{
                      const rows = Array.from(document.querySelectorAll('.rv-name'));
                      const hit = rows.find(r => (r.textContent || '').includes('演示-'));
                      const all = rows.map(r => r.textContent.trim().slice(0, 20));
                      // 逐条点：按索引找第 {idx-1} 个"演示-"
                      const demos = rows.filter(r => (r.textContent || '').includes('演示-'));
                      if (demos[{idx-1}]) {{
                        demos[{idx-1}].click();
                        return JSON.stringify({{ok: true, all}});
                      }}
                      return JSON.stringify({{ok: false, all}});
                    }})()"""
                )
                print(f"  第 {idx} 条：{picked}")
                await asyncio.sleep(2.2)
                got = await b.eval(
                    """(() => {
                      const el = document.querySelector('.fn');
                      if (!el) return '';
                      return el.innerText.replace(/\\n/g, ' | ');
                    })()"""
                )
                print(f"      失败块：{got}")
                await b.screenshot(str(OUT / f"0{idx}-失败-{idx}.png"))

            # 一条总览图（三条都在列表里）
            await b.screenshot(str(OUT / "01-审阅区总览.png"))
    finally:
        proc.terminate()

    print(f"截图目录：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
