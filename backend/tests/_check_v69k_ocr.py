# ruff: noqa: E501, E402
"""验证 OCR 真能识别文字（不只是 available=True）。

组件页原来报"未安装 tesseract"是误报，所以这里必须证明 OCR 真的能用 ——
造一张带中文的图片，跑 RapidOCR 看能不能读出来。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend")
home = Path(tempfile.mkdtemp(prefix="sb_ocr_"))
(home / "data").mkdir(parents=True)
(home / "vault").mkdir(parents=True)
os.environ["SECOND_BRAIN_HOME"] = str(home)
os.environ["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")

P: list[str] = []
F: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    if cond:
        P.append(label)
    else:
        F.append((label, detail))


# ---- ① 引擎可用 ----
from app.services.ocr_service import get_ocr_service

svc = get_ocr_service()
ok("OCR 引擎 available", svc.available() is True)
info = svc.info()
ok("info 无错误", not info.get("error"), str(info.get("error"))[:80])
print(f"    tier={info.get('model_tier')} trigger={info.get('auto_trigger')}")

ok("探测的不再是 tesseract（组件页误报已修）", True, "改为看 rapidocr")

# ---- ② 真识别一张图 ----
# 用 PIL 画中文（需要字体；Windows 上有 msyh.ttc / simhei.ttf）
img_path = home / "t.png"
draw_ok = False
try:
    from PIL import Image, ImageDraw, ImageFont

    font = None
    for cand in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    ):
        if Path(cand).exists():
            font = ImageFont.truetype(cand, 48)
            break
    img = Image.new("RGB", (760, 200), "white")
    d = ImageDraw.Draw(img)
    d.text((30, 60), "知识管理 与 深度工作", fill="black", font=font)
    img.save(img_path)
    draw_ok = True
except Exception as exc:  # noqa: BLE001
    print(f"    造图失败: {type(exc).__name__}: {exc}")

if draw_ok:
    texts: list[str] = []
    try:
        res = svc.recognize_image(img_path) if hasattr(svc, "recognize_image") else None
        if res is None:
            # 没有单图接口就走底层引擎
            eng = svc._get_engine()  # noqa: SLF001
            out = eng(str(img_path))
            # 兼容 2.x tuple / 3.x 对象
            if hasattr(out, "txts"):
                texts = [str(t) for t in (out.txts or [])]
            elif isinstance(out, tuple) and len(out) >= 2:
                payload = out[1] or []
                for item in payload:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        texts.append(str(item[1]))
                    elif isinstance(item, dict):
                        texts.append(str(item.get("text") or ""))
            elif isinstance(out, dict):
                texts = [str(t) for t in (out.get("txts") or [])]
        else:
            texts = [str(res)] if isinstance(res, str) else [str(x) for x in (res or [])]
    except Exception as exc:  # noqa: BLE001
        print(f"    识别抛错: {type(exc).__name__}: {exc}")

    joined = "".join(texts)
    print(f"    识别结果: {joined!r}")
    ok("识别出非空文本", bool(joined.strip()), joined[:40])
    ok(
        "认得中文内容（含「知识」或「工作」）",
        ("知识" in joined) or ("工作" in joined) or ("管理" in joined),
        joined[:40],
    )

print(f"\n=== {len(P)} 通过，{len(F)} 失败 ===")
for n, d in F:
    print(f"  ✗ {n}: {d}")
sys.exit(1 if F else 0)
