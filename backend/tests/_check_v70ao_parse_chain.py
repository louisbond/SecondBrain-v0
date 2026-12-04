"""批次 6 第 1 步真机验证：解析层抽取后，采集链路行为不变（v70ao）。

抽 `url_parser` 是纯重构，**功能必须一模一样**。所以这里用真实 HTTP
打两个接口，对比"抽取前应有的行为"：

1. `POST /api/collect/parse` —— 预览：多个链接、同一链接大小写不同、
   同一个链接重复两次；
2. `POST /api/collect/submit` —— 提交：真去重（第 2 次提交判 duplicate）；
3. **死记录边界**：把某条的 A 层 md 删掉，再解析同一链接，
   必须判"**不**存在"（这是 2026-11-23 用户报的故障）。

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v70ao_parse_chain.py
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []

BV_A = "BV1xx411c7mD"
BV_B = "BV1yy411c7mE"


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
    else:
        FAILED.append((name, detail))
    print(f"  {'✓' if cond else '✗'} {name}" + (f"   [{detail}]" if detail else ""))


def call(base: str, method: str, path: str, payload: dict | None = None,
         timeout: int = 120) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode())
        except Exception:  # noqa: BLE001
            return exc.code, {}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_parse_")
    (home / "config").mkdir(exist_ok=True)
    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home
    port = ui.free_port()
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    if use_exe:
        # 验**打包产物**：新包 `app/services/ingest/` 是不是真进了 PYZ。
        # 源码测过不等于产物里没有 —— 这个项目漏过 trafilatura settings.cfg，
        # 只会静默降级，不打 exe 根本看不出来。
        import os as _os
        import subprocess

        deploy = Path(
            _os.environ.get("SB_EXE_DIR")
            or str(Path(__file__).resolve().parents[2] / ".deploy" / "SecondBrain")
        )
        env = {
            **os.environ,
            "SECOND_BRAIN_HOME": str(home),
            "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
        }
        proc = subprocess.Popen(
            [str(deploy / "SecondBrain.exe"), "--no-browser", "--port", str(port)],
            cwd=str(deploy), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        print("模式：打包产物 exe")
    else:
        proc = ui.start_server(port)
        print("模式：源码 uvicorn")
    base = f"http://127.0.0.1:{port}"

    print("=" * 70)
    print("批次 6 第 1 步：解析层抽取后的采集链路")
    print(f"隔离库：{home}")
    print("=" * 70)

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

        print("\n【1. 预览：多链接 + 大小写】")
        text = (
            f"看看这个 https://www.bilibili.com/video/{BV_A} 很有意思\n"
            f"还有 https://www.bilibili.com/video/{BV_B}\n"
            f"再贴一次 https://www.bilibili.com/video/{BV_A.lower()}"
        )
        st, d = call(base, "POST", "/api/collect/parse", {"text": text})
        items = (d or {}).get("items") or []
        ok("预览接口 200", st == 200, f"HTTP {st}")
        # `parse_links` 是**去重**的（docstring：「按出现顺序，去重」）——
        # 同一链接贴两次只算一条，这是正确行为。所以 3 行文本 = 2 条链接。
        ok("解析出 2 条链接（贴重的那条已去重）", len(items) == 2, f"{len(items)} 条")
        ok("都识别成 bilibili", all(i.get("platform") == "bilibili" for i in items),
           str([i.get("platform") for i in items]))
        ok("每条都有 canonical_url", all(i.get("canonical_url") for i in items))
        # 大小写不同但规范化后应一致（BV 号大小写不敏感）
        canon = {i.get("canonical_url", "").lower() for i in items}
        ok("大小写归一后只有 2 个不同链接", len(canon) == 2, str(canon))
        ok("还没提交时 existing 都是空",
           all(i.get("existing") is None for i in items))

        print("\n【2. 提交 + 真去重】")
        entries = [
            {"url": f"https://www.bilibili.com/video/{BV_A}", "platform": "bilibili"},
            {"url": f"https://www.bilibili.com/video/{BV_B}", "platform": "bilibili"},
        ]
        st, d = call(base, "POST", "/api/collect/submit", {"entries": entries})
        ok("提交接口 200", st == 200, f"HTTP {st}")
        submitted = (d or {}).get("accepted") or []
        dup = (d or {}).get("duplicates") or []
        ok("提交了 2 条（accepted）", len(submitted) == 2, f"{len(submitted)} 条")
        ok("没有误判重复", len(dup) == 0, f"{len(dup)} 条重复")

        # 再交一次 → 全判重复
        time.sleep(1.0)
        st, d = call(base, "POST", "/api/collect/submit", {"entries": entries})
        dup2 = (d or {}).get("duplicates") or []
        ok("重复提交被判重", len(dup2) == 2, f"{len(dup2)} 条")
        ok("判重原因是 exact_duplicate",
           all(x.get("reason") == "exact_duplicate" for x in dup2),
           str([x.get("reason") for x in dup2]))

        print("\n【3. 死记录：md 删了必须能重新采】")
        # ⚠️ 必须先等条目**离开 extracting**。
        #
        # `record_alive` 对 queued/extracting 明确返回 True（还没落盘，
        # 不能用文件判定）。第一版没等就删文件，于是判活是正确的、
        # 我的断言是错的 —— 这不是代码问题。
        db = home / "data" / "secondbrain.db"
        for _ in range(90):
            try:
                with sqlite3.connect(db) as conn:
                    row = conn.execute(
                        "SELECT status FROM items WHERE source_url LIKE ? LIMIT 1",
                        (f"%{BV_A}%",),
                    ).fetchone()
                if row is not None and str(row[0]) not in ("queued", "extracting"):
                    print(f"      条目状态已到 {row[0]}，可以验死记录了")
                    break
            except sqlite3.Error:
                pass
            time.sleep(1.0)

        md_path = ""
        for _ in range(60):
            try:
                with sqlite3.connect(db) as conn:
                    conn.row_factory = sqlite3.Row
                    row = conn.execute(
                        "SELECT id, inbox_path, status FROM items "
                        "WHERE source_url LIKE ? LIMIT 1",
                        (f"%{BV_A}%",),
                    ).fetchone()
                if row is not None and row["inbox_path"]:
                    md_path = str(row["inbox_path"])
                    break
            except sqlite3.Error:
                pass
            time.sleep(0.5)

        if not md_path:
            ok("拿到条目的 md 路径", False, "没找到（可能还在采集，跳过后续）")
        else:
            ok("拿到条目的 md 路径", True, md_path)
            p = Path(md_path)
            if p.is_file():
                p.unlink()
            ok("已删掉 md", not p.is_file(), md_path)

            # 让它变成"有 inbox_path 但文件不在"的死记录
            st, d = call(base, "POST", "/api/collect/parse",
                         {"text": f"https://www.bilibili.com/video/{BV_A}"})
            items = (d or {}).get("items") or []
            ok("解析仍返回这条", len(items) == 1, f"{len(items)} 条")
            if items:
                existing = items[0].get("existing")
                # v71aa（2026-12-01，用户报「删除了的文件再导入还是显示已存在」）：
                #
                # 这里原来是**已知不一致**：`preview` 用的 `existing_map`
                # 全量不过滤，`submit` 才用 `record_alive` 判活。于是死记录
                # 在预览里显示"已存在"，提交时却能采进来 —— 用户看到的
                # 就是"我明明删了，它还说已存在"。
                #
                # 现在两边统一走 `record_alive`，预览也不再标「已存在」。
                # 断言改成**新事实**：死记录不该出现在预览的 existing 里。
                ok(
                    "预览不再标「已存在」（死记录已过滤）",
                    existing is None,
                    f"existing={existing}",
                )

            st, d = call(base, "POST", "/api/collect/submit", {"entries": entries[:1]})
            dup3 = (d or {}).get("duplicates") or []
            ok("死记录可以重新提交（不判重）", len(dup3) == 0, f"{len(dup3)} 条重复")

    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"批次 6 第 1 步真机验证：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
