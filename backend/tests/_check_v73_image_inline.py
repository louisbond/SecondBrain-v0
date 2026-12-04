"""v73（遗留项 #17）：审阅区图片内联渲染，必须 naturalWidth>0。

隔离实例：用 quick-note 建条目 → 写 A 层 md（含行内图片、第 12 行图片）→
把真实 PNG 放进 vault/assets → CDP 打开采集区 → 断言图片真的加载。

只查 img 存在会假绿（src 404 时 DOM 里照样有 img），必须 naturalWidth>0。
"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

import _check_v67_ui as m  # noqa: E402
from cdp_client import Browser  # noqa: E402
from test_isolation import make_isolated_home  # noqa: E402

HOME = make_isolated_home("sb_img_")
m.REAL_HOME = HOME

# 1x1 红色 PNG，合法可解码
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)


async def main() -> int:
    port = m.free_port()
    proc = m.start_server(port)
    base = f"http://127.0.0.1:{port}"
    passed: list[str] = []
    failed: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        (passed if cond else failed).append(label)
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))

    try:
        # 造图片文件（放 vault/assets，后端 /api/upload/file 按相对路径读）
        # 直接用隔离 HOME 的 vault —— 父进程 cfg 单例没设 HOME，不能信。
        await asyncio.sleep(2.0)
        vault = HOME / "vault"
        assets = vault / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        (assets / "inline.png").write_bytes(PNG)

        # 建条目（服务起来后，走 API 不直接写库）
        req = urllib.request.Request(
            f"{base}/api/collect/quick-note",
            data=json.dumps({"text": "图片测试", "title": "图片测试"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            item = json.loads(r.read().decode("utf-8"))
        check("quick-note 建条目成功", bool(item.get("id") or item.get("item_id")), str(item)[:120])

        # 把条目对应的 A 层 md 换成含图片的正文（行内文字+图片、第12行图片）
        body_lines = [
            "---", "title: 图片测试", "---", "", "正文开始。",
            "说明 ![[assets/inline.png]] 续 —— 同一行还有文字。",
            "第7行", "第8行", "第9行", "第10行", "第11行",
            "第12行 ![[assets/inline.png]]",
        ]
        note = Path(item["path"])
        note.write_text("\n".join(body_lines), encoding="utf-8")

        # 重新索引让 md 正文进 A 层
        req = urllib.request.Request(f"{base}/api/settings/reindex", data=b"{}",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
        await asyncio.sleep(1.5)

        async with Browser(width=1440, height=900) as b:
            await b.goto(f"{base}/workbench", settle=6.0)
            await b.wait_for("!!document.querySelector('.nav-item')", 60)
            await asyncio.sleep(3)

            # 点开含图片的条目
            clicked = await b.eval("""(() => {
              const all = [...document.querySelectorAll('button, .item-title, .qp-name')]
              const t = all.find(x => (x.innerText||'').includes('图片测试'))
              if (t) { t.click(); return true }
              return false
            })()""")
            check("找到含图片的条目", bool(clicked))
            await asyncio.sleep(2.5)

            d = await b.eval("""(() => {
              const box = document.querySelector('.rtb-box')
              if (!box) return {found: false}
              const imgs = [...box.querySelectorAll('img.rtb-img')]
              return {
                found: true,
                count: imgs.length,
                widths: imgs.map(i => i.naturalWidth),
                rawShown: (box.innerText || '').includes('![['),
                lineNos: [...box.querySelectorAll('.rtb-ln')].map(e=>e.textContent.trim()),
                text: (box.innerText || '').slice(0, 300)
              }
            })()""")
            print("[图片诊断]", d)
            if d.get("found"):
                check("审阅区渲染出图片", d["count"] >= 2, f"count={d.get('count')}")
                check("图片真的加载了 naturalWidth>0",
                      bool(d["widths"]) and all(w > 0 for w in d["widths"]),
                      f"widths={d.get('widths')}")
                check("图片源码不再显示", not d["rawShown"], d.get("text", "")[:120])
                # 后端读正文时会剥掉 frontmatter，正文第 8 行 = md 第 12 行。
                # 关键是这张图要出现在预览里（旧实现截到 8 行且全文弹窗是纯文本）。
                check("末行图片出现在预览里", "inline.png" in d.get("text", "")[-80:],
                      f"lineNos={d.get('lineNos')}")
            else:
                check("找到内容框", False, "没渲染 .rtb-box")
            errs = b.page_errors + b.console_errors
            check("无页面错误", not errs, str(errs[:2])[:200])
    except Exception as exc:  # noqa: BLE001
        check("脚本执行无异常", False, f"{type(exc).__name__}: {exc}")
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()

    print(f"\n=== {len(passed)} 通过，{len(failed)} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
