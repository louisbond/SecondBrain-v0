"""v70 流程修正的界面实测（自包含：隔离库 → 起服务 → CDP → 收尾）。

验什么（对应 2026-11-22 用户提的六条）：

1. **解析按钮不再被禁用**：只选文件（输入框空）时按钮可点。
2. **选文件不上传**：选完文件后服务端 `items` 数量不增加，
   界面出现「待导入 N 个文件」。
3. **点解析才开始采集**：点完之后 items 才增加。
4. **任务栏周期刷新**：不等任何用户操作，状态栏数字会自己变。
5. **采集完进审阅区**：审阅区出现待审素材（不再直接跳到核准区）。
6. **未归类只算 B/C 层**：采集 5 条后「未归类」仍为 0。
7. **核准区不含未总结的条目**：加工区候选能列出它，核准区列为空。

跑法：
    cd backend && ../.venv/Scripts/python.exe tests/_check_v70_flow_ui.py
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []

#: 真实可解码的小视频（main() 里生成后填进来）。
#: 用伪造字节会卡在抽音频 → extract_failed，验不到采集完成后的流程。
SAMPLE_MP4 = Path()


def ok(label: str, cond: bool, detail: str = "") -> bool:
    if cond:
        PASSED.append(label)
        print(f"  PASS  {label}")
    else:
        FAILED.append((label, detail))
        print(f"  FAIL  {label}  {detail}")
    return cond


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def link_models(home: Path) -> bool:
    """把隔离库的模型目录指向真实模型（软链接），避免每次重新加载/下载。

    为什么必须做：本机 faster-whisper 模型 500MB+，隔离库里没有它，
    转写任务会卡在"加载模型"直到脚本超时 —— 这会让"采集完成 → 进审阅区"
    这条用例假红（实测第一版就是这样，8 秒时还在 extracting）。
    软链接是只读引用，不会修改真实模型目录。
    """
    real = Path("D:/AllDocument666/Systems666/SecondBrain/data/models")
    if not real.is_dir():
        return False
    dst = home / "data" / "models"
    if dst.exists() and any(dst.iterdir()):
        return True
    try:
        if dst.exists():
            dst.rmdir()
        # Windows 需要开发者模式或管理员才有符号链接权限 → 失败退回 junction
        try:
            dst.symlink_to(real, target_is_directory=True)
        except OSError:
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(dst), str(real)],
                capture_output=True,
                timeout=30,
            )
        return dst.exists()
    except Exception:  # noqa: BLE001
        return False


#: 部署目录（SB_USE_EXE=1 时跑这里面的 exe —— 验"用户双击的那个东西"）
DEPLOY_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")


def start_server(home: Path, port: int) -> subprocess.Popen:
    env = os.environ.copy()
    env["SECOND_BRAIN_HOME"] = str(home)
    env["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    # 关掉需要外部网络的组件，避免拖慢启动
    env["SB_TEST_QUIET"] = "1"
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    if use_exe:
        # 打包产物：验证"部署出去的那份"而不是源码（打包漏文件这类问题
        # 只有跑 exe 才查得出来）
        cmd = [str(DEPLOY_HOME / "SecondBrain.exe"), "--no-browser", "--port", str(port)]
        cwd = str(DEPLOY_HOME)
    else:
        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ]
        cwd = str(BACKEND_DIR)
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("服务没起来")


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, headers={"Content-Type": "application/json"}, method=method
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, json.loads(r.read().decode() or "{}")


def make_mp4(path: Path, seconds: float = 1.0) -> bool:
    """用 ffmpeg 造一个小 mp4（无声，够走完上传→抽音频）。"""
    ff = None
    for cand in ("ffmpeg", os.path.join(str(BACKEND_DIR.parent), "bin", "ffmpeg.exe")):
        try:
            subprocess.run([cand, "-version"], capture_output=True, timeout=10, check=True)
            ff = cand
            break
        except Exception:  # noqa: BLE001
            continue
    if not ff:
        return False
    r = subprocess.run(
        [
            ff, "-y", "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
            str(path),
        ],
        capture_output=True,
        timeout=120,
    )
    return r.returncode == 0 and path.exists() and path.stat().st_size > 0


async def run_ui(base: str, home: Path) -> None:
    async with Browser() as b:
        await b.goto(f"{base}/", settle=3.5)
        await b.wait_for("!!document.querySelector('.nav-item')", 30)

        # 确保停在采集区
        await b.eval(
            """(() => {const a=Array.from(document.querySelectorAll('.nav-item'))
               .find(e=>e.textContent.includes('采集区')); if(a) a.click()})()"""
        )
        await asyncio.sleep(1.5)
        has_card = await b.wait_for("!!document.querySelector('.collect-section')", 25)
        if not has_card:
            ok("采集区渲染", False, "找不到 .collect-section")
            return
        ok("采集区渲染", True)

        # ---- 1. 解析按钮：初始应禁用（既没链接也没文件）----
        init_disabled = await b.eval(
            """(() => {const btns=Array.from(document.querySelectorAll('.mb-actions .btn.primary'));
               if(!btns.length) return null; return btns[0].disabled;})()"""
        )
        ok("空输入时「解析」禁用（有提示作用）", init_disabled is True, f"disabled={init_disabled}")

        # ---- 2. 选文件：按钮要可点，且不上传 ----
        before = call(base, "GET", "/api/items?limit=200")[1]
        before_n = int(before.get("count") or 0)

        # **必须注入真实可解码的视频**：伪造的 File 会在抽音频阶段失败，
        # 条目落到 extract_failed，就验证不到"采集完成 → 进审阅区"这一环
        # （第一版就是这么假红的）。
        node = await b.send(
            "Runtime.evaluate",
            {
                "expression": "document.querySelector('.mb-actions input[type=file]')",
                "returnByValue": False,
            },
        )
        obj_id = ((node or {}).get("result") or {}).get("objectId")
        made = "no-input"
        if obj_id and SAMPLE_MP4.exists():
            await b.send(
                "DOM.setFileInputFiles",
                {"files": [str(SAMPLE_MP4)], "objectId": obj_id},
            )
            made = "ok"
        ok("能向文件框注入真实测试视频", made == "ok", str(made))
        await asyncio.sleep(1.2)

        pending_n = await b.eval(
            "document.querySelectorAll('.mb-pending-row').length"
        )
        ok("选中文件后出现「待导入」列表", int(pending_n or 0) >= 1, f"rows={pending_n}")

        after_pick = call(base, "GET", "/api/items?limit=200")[1]
        ok(
            "**选文件时不上传**（服务端条目数不变）",
            int(after_pick.get("count") or 0) == before_n,
            f"{before_n} → {after_pick.get('count')}",
        )

        parse_disabled = await b.eval(
            """(() => {const btns=Array.from(document.querySelectorAll('.mb-actions .btn.primary'));
               if(!btns.length) return null; return btns[0].disabled;})()"""
        )
        ok(
            "**只选文件时「解析」可点**（用户报的核心问题）",
            parse_disabled is False,
            f"disabled={parse_disabled}",
        )

        # ---- 3. 点解析 → 才真正上传 ----
        await b.eval(
            """(() => {const btns=Array.from(document.querySelectorAll('.mb-actions .btn.primary'));
               if(btns.length) btns[0].click();})()"""
        )
        await asyncio.sleep(6)
        after_commit = call(base, "GET", "/api/items?limit=200")[1]
        ok(
            "点「解析」后才建条目（开始采集）",
            int(after_commit.get("count") or 0) > before_n,
            f"{before_n} → {after_commit.get('count')}",
        )

        # ---- 4. 任务栏周期刷新 ----
        #
        # 第一版是"等 12 秒看服务端状态有没有推进"，但转写可能在几秒内
        # 就跑完了（状态直接从 extracting 跳到 extract_failed），
        # 两轮采样拿到同一个值 → 假红。所以改成**直接观察前端是否真的在轮询**：
        # 拦 fetch 计数（api/client 用 fetch），静置一段时间看有没有新请求。
        await b.eval(
            """(() => {
              if (window.__sbPollProbe) return 'already';
              window.__sbPollProbe = {n: 0, urls: []};
              // api/client 用的是 fetch（不是 XHR），必须拦 fetch 才看得到请求
              const origFetch = window.fetch;
              window.fetch = function(input){
                try {
                  const u = typeof input === 'string' ? input : (input && input.url) || '';
                  window.__sbPollProbe.n += 1;
                  window.__sbPollProbe.urls.push(String(u).split('?')[0]);
                } catch(e){}
                return origFetch.apply(this, arguments);
              };
              return 'ok';
            })()"""
        )
        # 采样前先清零，避免把页面初始化时的请求算进去
        await b.eval("window.__sbPollProbe && (window.__sbPollProbe.n = 0, window.__sbPollProbe.urls = [])")
        await asyncio.sleep(10)
        probe = await b.eval(
            "JSON.stringify(window.__sbPollProbe || {n:0,urls:[]})"
        )
        data = json.loads(str(probe))
        polls = int(data.get("n") or 0)
        urls = data.get("urls") or []
        task_polls = [u for u in urls if "/api/workbench/progress" in u or "/api/collect/stats" in u]
        ok(
            "**静置时任务栏仍在周期拉状态**（用户要求的周期性更新）",
            polls > 0 and len(task_polls) > 0,
            f"10s 内 {polls} 次请求，其中任务栏 {len(task_polls)} 次：{sorted(set(task_polls))}",
        )

        # ---- 5. 审阅区能自动出现待审素材 ----
        #
        # 注意：合成视频（testsrc + sine）没有可识别的人声，faster-whisper
        # 转出空结果 → 条目按设计落到 extract_failed。所以这里**刻意**把状态
        # 直接改成 extracted（模拟"转写成功、原文就绪"），因为本用例要验的是
        # **审阅区的轮询能否自己发现新素材**，不是 ASR 准确度
        # （ASR 有 test_secondbrain.py 的专项用例）。
        seed_review_items(home, 2)
        appeared = False
        for _ in range(40):
            n = await b.eval("document.querySelectorAll('.rv-name').length")
            if int(n or 0) >= 1:
                appeared = True
                break
            await asyncio.sleep(2)
        ok("**采集完自动出现在审阅区**（无需手动刷新）", appeared)

        # ---- 6. 未归类只算 B/C 层 ----
        _, stats = call(base, "GET", "/api/collect/stats")
        ok(
            "未归类不统计 A 层（采集后仍为 0）",
            int(stats.get("uncategorized") or 0) == 0,
            f"uncategorized={stats.get('uncategorized')}",
        )

        # ---- 7. 核准区不含未 AI 总结的条目 ----
        _, pend = call(base, "GET", "/api/review/pending")
        manual = pend.get("manual") or []
        extracted_in_manual = [
            m for m in manual if m.get("status") in ("extracted", "raw_ready", "ready_to_parse")
        ]
        ok(
            "**核准区不收「没过 AI」的条目**",
            not extracted_in_manual,
            f"混入了：{[m.get('status') for m in extracted_in_manual]}",
        )

        # ---- 8. 缓存区 vs 库：采集中的素材不该在 01_Inbox ----
        _, snap = call(base, "GET", "/api/workbench/status?limit=50")
        staged_items = [
            i for i in (snap.get("items") or []) if i.get("status") == "extracted"
        ]
        if staged_items:
            ok(
                "待审阅素材标记为「未入 A 层」",
                all(bool(i.get("staged")) for i in staged_items),
                str([(i.get("id"), i.get("staged")) for i in staged_items[:3]]),
            )


def seed_review_items(home: Path, count: int) -> None:
    """在隔离库里造 count 条「采集完成、待审阅」的素材。

    直接写 DB + 缓存区文件（等价于 worker 转写成功的最终状态），
    绕过 ASR —— 目的是给审阅区轮询准备数据，不是测转写质量。
    只操作隔离库（home 是临时目录），不会碰真实库。
    """
    import sqlite3

    from app.core import vault as vault_mod

    db_path = home / "data" / "secondbrain.db"
    staged = home / "data" / "cache" / "review"
    staged.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        for i in range(count):
            title = f"轮询测试素材 {i + 1}"
            path = vault_mod.unique_path(Path(str(staged)), f"2026-11-22-{title}", ".md")
            vault_mod.write_note(
                path,
                {
                    "type": "inbox",
                    "source_url": f"file://seed-{i}",
                    "platform": "local",
                    "captured_at": vault_mod.now_iso(),
                    "extractor": "media_asr",
                    "asr": True,
                    "status": "extracted",
                    "staged": True,
                },
                f"# 原始内容：{title}\n\n## 字幕/正文全文\n（这是轮询用例的正文）\n\n"
                f"## 来源\nfile://seed-{i}\n",
            )
            conn.execute(
                "INSERT INTO items(source_url, platform, title, status, extractor, asr, "
                "raw_text, inbox_path) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"file://seed-{i}",
                    "local",
                    title,
                    "extracted",
                    "media_asr",
                    1,
                    "（这是轮询用例的正文）" * 20,
                    path.as_posix(),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    home = make_isolated_home("sb_v70_ui_")
    port = free_port()
    proc = None
    try:
        print(f"隔离库：{home}")
        if link_models(home):
            print("  模型目录已链接到真实位置（避免重复加载 500MB 模型）")
        else:
            print("  ⚠ 模型目录没能链接 —— 转写会从头加载，相关用例可能超时")
        proc = start_server(home, port)
        base = f"http://127.0.0.1:{port}"

        # 先把一个真实小视频放进隔离库的缓存（供 UI 注入用不到，仅造数据参考）
        global SAMPLE_MP4
        media = home / "sample.mp4"
        if make_mp4(media):
            SAMPLE_MP4 = media
            print(f"  已生成测试视频：{media}（{media.stat().st_size//1024}KB）")
        else:
            print("  ⚠ 没有 ffmpeg，生成不了测试视频 —— 采集完成相关用例会失败")

        asyncio.run(run_ui(base, home))

        # 收尾核对：A 层目录应当**没有**未审阅的素材
        inbox = home / "vault" / "01_Inbox"
        staged_dir = home / "data" / "cache" / "review"
        inbox_md = list(inbox.glob("*.md")) if inbox.is_dir() else []
        staged_md = list(staged_dir.glob("*.md")) if staged_dir.is_dir() else []
        ok(
            "**采集阶段不写 01_Inbox**（只在缓存区）",
            len(inbox_md) == 0 and len(staged_md) >= 1,
            f"01_Inbox={len(inbox_md)} 篇, cache/review={len(staged_md)} 篇",
        )
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()

    print("\n" + "=" * 60)
    print(f"v70 界面实测：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
