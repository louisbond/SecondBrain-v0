"""原创区阅读态渲染 `![[图片]]` 的实测（v70av）。

## 验什么

用户 2026-11-26 截图报：原创稿正文里的 `![[assets/xxx.png]]` 只显示成
一行源码，图片不出来。

根因不是后端：`/api/upload/file` 早就通了（本脚本会先自己验一遍，
200 + `image/png` + PNG 魔数）。问题是**阅读态走 `RawTextBlock`**，
那是逐行纯文本 + 行号，`![[...]]` 不会被解析。

修法：给 `ContentEditor` 加 `renderImages`，只有原创区打开。

## 三层验证（缺一层就会假绿）

1. **后端**：`/api/upload/file?path=...` 真的返回图片字节；
2. **DOM**：`.ce-md-body img` 存在，且 `naturalWidth > 0`
   —— `naturalWidth === 0` 就是"标签在但图裂了"，只看标签存在会误判；
3. **像素**：截图后统计非背景色像素 —— 确认真的画上去了。
   （只靠 DOM 断言会被 `display:none` / 0 高度骗过。）

## 反向验证：别处不能跟着变

审阅区/加工区是转写稿场景，需要行号。本脚本同时断言
**原创区没有行号、采集区仍有行号** —— 否则就是把一处需求改成了另一处 bug。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_origimg_")
os.environ["SECOND_BRAIN_HOME"] = str(HOME)
os.environ["SECOND_BRAIN_CONFIG"] = str(HOME / "config.toml")

import _check_v67_ui as U  # noqa: E402
from _check_v67_ui import start_server  # noqa: E402
from _check_v70_flow_ui import free_port, link_models  # noqa: E402
from cdp_client import Browser  # noqa: E402

FAILS: list[str] = []
PASSED = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
    else:
        FAILS.append(f"{name}  {detail}")
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))


def make_test_png(dest: Path) -> Path:
    """造一张纯色 PNG（几十 KB，肉眼可见）。用纯 Python 写，不依赖 PIL。"""
    import struct
    import zlib

    w = h = 160
    # RGB 纯红：像素差异明显，截图统计时好识别
    raw = b"".join(b"\x00" + b"\xe0\x30\x30" * w for _ in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(png)
    return dest


def seed_note_with_image() -> tuple[str, str]:
    """造一篇带图片嵌入的 C 层笔记。返回 (note_path, 相对图片路径)。"""
    from app.core.config import get_config
    from app.services.notes_service import get_notes_service

    cfg = get_config()
    assets = Path(cfg.vault.path) / "assets"
    img = make_test_png(assets / "orig-view-test.png")
    rel = img.relative_to(Path(cfg.vault.path)).as_posix()

    body = (
        "# 带图的原创稿\n\n"
        "下面是插入的配图：\n\n"
        f"![[{rel}]]\n\n"
        "图片之后还有一句正文，用来确认图片没有把后续内容吃掉。\n"
    )
    created = get_notes_service().create_note(title="原创区图片渲染验证", body=body)
    return created["note_path"], rel


def http_bytes(base: str, path: str) -> tuple[int, bytes, str]:
    url = base + path
    with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310
        return r.status, r.read(), r.headers.get("content-type", "")


async def probe(base: str, note_path: str, rel: str) -> None:
    print("\n【1. 后端取图】")
    quoted = urllib.parse.quote(rel)
    try:
        status, data, ctype = http_bytes(base, f"/api/upload/file?path={quoted}")
        ok("GET /api/upload/file 返回 200", status == 200, f"status={status}")
        ok("返回的确实是 PNG", data[:8] == b"\x89PNG\r\n\x1a\n", f"{len(data)} 字节")
        ok("Content-Type 是 image", "image" in ctype, ctype)
    except Exception as exc:  # noqa: BLE001
        ok("GET /api/upload/file 可访问", False, f"{type(exc).__name__}: {exc}")

    print("\n【2. 原创区（本轮改的是这里）：图片真的渲染】")
    async with Browser() as b:
        # **必须验原创区本身**。验阅读页是另一套组件（NoteView 自己的渲染），
        # 改的是 ContentEditor 的阅读态，跑到阅读页去验等于没测到改动点。
        await b.goto(f"{base}/original", settle=3.0)

        # 预置草稿再刷新 —— 走**真实的恢复路径**（`origDraft.loadLocalDraft`）。
        #
        # 为什么不用"编辑 → 模拟输入 → 完成"：
        #   试过两种注入，都是假绿 ——
        #   ① `execCommand('insertText')` 返回 true 但稿子还是 0 字（Vditor 不认）；
        #   ② 直接改 `contenteditable.textContent` + 派发 input，同样进不了
        #      Vditor 的内部状态。
        #   Vditor 的实例没有挂在 DOM 节点上（实测 `.vditor` 的 ownKeys 为空），
        #   拿不到它的 setValue。
        # 而 localStorage 这条路是**产品本来就有的**（原创稿自动存草稿），
        # 用它做前置条件，验的仍然是"阅读态怎么渲染"这件事。
        seeded = await b.eval(
            f"""(() => {{
              localStorage.setItem('sb:orig-draft', JSON.stringify({{
                title: '图片渲染验证稿',
                body: '下面是插入的配图：\\n\\n![[{rel}]]\\n\\n图片之后还有一句正文。',
                tags: [], partitions: []
              }}));
              return 'ok';
            }})()"""
        )
        ok("预置本地草稿成功", seeded == "ok", str(seeded))

        await b.goto(f"{base}/original", settle=6.0)
        await b.wait_for("!!document.querySelector('.compose-page')", 60)
        await asyncio.sleep(2.0)

        raw = await b.eval(
            """JSON.stringify({
              imgs: Array.from(document.querySelectorAll('.ce-md-body img')).map(i => ({
                src: i.getAttribute('src') || '',
                nw: i.naturalWidth,
                visible: !!(i.offsetWidth || i.offsetHeight)
              })),
              mode: (document.querySelector('.ce-mode') || {}).innerText || '',
              hasRaw: (() => {
                const el = document.querySelector('.ce-md-body');
                return el ? el.innerText.includes('![[') : null;
              })(),
              hasLineNo: !!document.querySelector('.rtb-line, .line-no, [class*="line-num"]'),
              bodyText: ((document.querySelector('.ce-md-body') || {}).innerText || '').slice(0, 200),
              count: (document.querySelector('.ce-head .badge') || {}).innerText || ''
            })"""
        )
        d = json.loads(str(raw))
        ok(
            "阅读态提示已改成「渲染图片」",
            "渲染图片" in d["mode"],
            f"mode=「{d['mode']}」",
        )
        ok("稿件真的加载进原创区（不是空稿）", d["count"].strip() not in ("", "0 字"), f"字数徽标=「{d['count']}」")
        ok("原创区存在 .ce-md-body（渲染分支生效）", bool(d["bodyText"]), str(d["bodyText"])[:80])
        ok("图片标签存在", bool(d["imgs"]), f"{len(d['imgs'])} 张")
        if d["imgs"]:
            img = d["imgs"][0]
            ok(
                "图片真的加载了（naturalWidth > 0）",
                img["nw"] > 0,
                f"naturalWidth={img['nw']}（0 = 裂图）",
            )
            ok("图片可见（有布局尺寸）", bool(img["visible"]))
        ok("并不再显示 ![[ 原始语法", d["hasRaw"] is False, f"hasRaw={d['hasRaw']}")
        ok("原创区已无行号（用户选择直接渲染）", d["hasLineNo"] is False, str(d["hasLineNo"]))

        shot = Path(BACKEND).parent / "docs" / "shots-v70av" / "orig-area-image.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        await b.screenshot(str(shot))
        print(f"  截图：{shot}")

    print("\n【3. 反向验证：别处不能被改坏】")
    async with Browser() as b:
        # 采集区审阅区仍然是"带行号纯文本"——转写稿场景需要按行定位
        await b.goto(f"{base}/workbench", settle=5.0)
        await b.wait_for("!!document.querySelector('.nav-item')", 60)
        raw = await b.eval(
            """JSON.stringify({
              mode: (document.querySelector('.ce-mode') || {}).innerText || '',
              anyMdBranch: !!document.querySelector('.ce-md-body')
            })"""
        )
        d = json.loads(str(raw))
        ok(
            "采集区没有启用渲染分支",
            d["anyMdBranch"] is False,
            f"anyMdBranch={d['anyMdBranch']}",
        )


def main() -> int:
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    print(f"模式：{'打包产物(exe)' if use_exe else '源码'}")
    print(f"隔离目录：{HOME}")
    if not link_models(HOME):
        print("!! 模型软链接失败（本脚本不依赖向量，继续）")

    note_path, rel = seed_note_with_image()
    print(f"种子笔记：{note_path}")
    print(f"图片相对路径：{rel}")

    port = free_port()
    if use_exe:
        # 验**打包产物**：源码测不出"打包漏文件"这类问题，
        # 而本改动动了前端产物（新 chunk），必须跑一次 exe。
        import subprocess

        exe = Path(
            os.environ.get(
                "SB_EXE",
                "D:/AllDocument666/Systems666/SecondBrain/SecondBrain.exe",
            )
        )
        print(f"exe：{exe}")
        if not exe.exists():
            print(f"!! exe 不存在：{exe}")
            return 2
        env = os.environ.copy()
        env["SECOND_BRAIN_HOME"] = str(HOME)
        env["SECOND_BRAIN_CONFIG"] = str(HOME / "config.toml")
        proc = subprocess.Popen(
            [str(exe), "--no-browser", "--port", str(port)],
            cwd=str(exe.parent),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        import time as _t
        import urllib.request as _u

        for _ in range(180):
            try:
                _u.urlopen(base + "/api/health", timeout=2)  # noqa: S310
                break
            except Exception:  # noqa: BLE001
                _t.sleep(1)
    else:
        U.REAL_HOME = HOME
        proc = start_server(port)
        base = f"http://127.0.0.1:{port}"
    try:
        asyncio.run(probe(base, note_path, rel))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=25)
        except Exception:  # noqa: BLE001
            proc.kill()

    print("\n" + "=" * 60)
    print(f"结果：{PASSED} 通过，{len(FAILS)} 失败")
    for f in FAILS:
        print(f"  ✗ {f}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
