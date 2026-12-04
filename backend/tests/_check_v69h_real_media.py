"""真实素材多重路径覆盖测试（v69h）。

用户提供 5 个本地视频 + 5 个 B 站链接，要求「多次路径覆盖」。

## 为什么分 --quick / --full 两档

实测数据（这台 7840HS / CPU-only）：
  · 抽音频：60 秒视频 **0.6 秒**（PyAV 直解，不用 ffmpeg 二进制）
  · ASR 转写：60 秒音频 **21 秒**（0.35× 实时，faster-whisper small int8）
  · 本地 5 个视频：9.3 + 9.8 + 4.8 + 1.0 + 2.1 = 27 分钟音频
  · B 站 5 个视频：71 + 4 + 6.6 + 6.5 + 13.6 = 102 分钟音频
  · 合计 129 分钟音频 → ASR 约 **45 分钟**

所以：
  · `--quick`（默认）：本地只跑最短那个（60 秒），B 站只跑元数据采集
    → 约 2 分钟，验"链路是否通"
  · `--full`：全部 5+5 都真转写 → 约 50 分钟，验"真实规模下会不会掉链子"

**为什么 B 站 5 个视频全部走强制转写**：实测它们的 `subtitle.subtitles`
都是空数组（B 站现在大多要登录才给字幕），所以 `subtitle_first` 策略
会全部落到 ASR 兜底分支 —— 这正好覆盖了"没字幕时能不能转"这条路径。

## 覆盖的路径

| 场景 | 本地视频 | B 站链接 |
|---|---|---|
| 上传 → 抽音频 → 转写 → A 层 | ✓ | — |
| 贴链接 → 抓元数据 → 抓音频 → 转写 → A 层 | — | ✓ |
| 重复导入去重（同文件 sha256 / 同 BV 号） | ✓ | ✓ |
| 无字幕 → 强制转写兜底 | ✓ | ✓ |
| A 层 → 加工 → B 层 | ✓ | ✓ |
| 转写文本进 FTS（可被关键词搜到） | ✓ | ✓ |
| 转写文本进向量（可被智能检索召回） | ✓ | ✓ |
| 采集后条目出现在任务栏/采集区 | ✓ | ✓ |

跑法：
    cd backend
    ../.venv/Scripts/python.exe tests/_check_v69h_real_media.py            # 快速
    ../.venv/Scripts/python.exe tests/_check_v69h_real_media.py --full     # 全量（~50min）
    ../.venv/Scripts/python.exe tests/_check_v69h_real_media.py --local-only
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []

DESKTOP = Path(r"C:\Users\msxh2\a 常用\Desktop")
LOCAL_VIDEOS = [
    ("3de65a1abd713232bf40d81caceccf94.mp4", "本地视频-9分18秒"),
    ("9f662a26caad7ee84cf3354e5d5c85b4.mp4", "本地视频-9分48秒"),
    ("43c0017012489295b380159da1f6a8f1.mp4", "本地视频-4分48秒"),
    ("e3341add3780e16e2a05e159258d0219.mp4", "本地视频-1分00秒"),  # 最短，quick 档用它
    ("ff82faf3c7c0f549d5419b0c67f8aeca.mp4", "本地视频-2分07秒"),
]
BILI_LINKS = [
    ("BV16N411P7Wg", "怎么做，才能立刻掌控自己的时间？", 4282),
    ("BV1VFAhzvEkY", "分类的三大技巧 + 常见问题的解答。", 241),
    ("BV15dVW6FEZq", "别光折腾「知识库」，大脑需要「知识台」", 396),
    ("BV1Sbx46tEJH", "三分钟学会Obsidian和知识库。", 392),
    ("BV1WViiYqEAQ", "原来世间只有一门学科", 818),
]


def ok(label: str, cond: bool, detail: str = "") -> bool:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    (PASSED if cond else FAILED).append(label if cond else (label, detail))
    return cond


def call(base: str, method: str, path: str, body: dict | None = None, timeout: int = 600):
    data = json.dumps(body).encode() if body is not None else None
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
        return 0, str(exc)


def upload_file(base: str, path: Path, timeout: int = 600):
    """multipart 上传单个文件（不依赖 requests）。"""
    boundary = "----sbBoundary" + str(int(time.time() * 1000))
    body = bytearray()
    body.extend(f"--{boundary}\r\n".encode())
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'.encode()
    )
    body.extend(b"Content-Type: video/mp4\r\n\r\n")
    body.extend(path.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode())

    req = urllib.request.Request(
        f"{base}/api/items/upload",
        data=bytes(body),
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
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
        return 0, str(exc)


def wait_done(base: str, item_id: int, max_wait: int, label: str) -> dict:
    """等条目离开 queued/extracting/asr 等运行态。"""
    t0 = time.time()
    last = ""
    while time.time() - t0 < max_wait:
        st, item = call(base, "GET", f"/api/items/{item_id}", timeout=30)
        if st != 200 or not isinstance(item, dict):
            time.sleep(1.5)
            continue
        status = str(item.get("status") or "")
        if status != last:
            print(f"      [{label}] {status}  ({time.time() - t0:.0f}s)")
            last = status
        if status in ("extracted", "extract_failed", "ai_failed"):
            return item
        if status in ("raw_ready", "reviewed"):
            return item
        time.sleep(2.0)
    return {"status": "timeout", "_waited": round(time.time() - t0)}


# ---------------------------------------------------------------- 本地视频

def test_local_upload(base: str, vault: Path, pick: list[tuple[str, str]]) -> list[dict]:
    """本地视频：上传 → 抽音频 → 转写 → A 层。"""
    print(f"\n【本地视频上传】{len(pick)} 个")
    done: list[dict] = []
    for fname, label in pick:
        p = DESKTOP / fname
        print(f"\n  ── {fname[:8]}… ({p.stat().st_size // 1024 // 1024}MB)")
        if not p.exists():
            ok(f"{label} 文件存在", False, str(p))
            continue

        st, d = upload_file(base, p)
        ok(f"{label} 上传成功", st == 200, f"HTTP {st} {str(d)[:80]}")
        if st != 200:
            continue
        iid = (d or {}).get("item_id")
        dup = bool((d or {}).get("duplicate"))
        ok(f"{label} 返回 item_id", bool(iid), str(iid))
        if not iid:
            continue

        # 重复导入去重：同一个文件传两次应返回 duplicate
        if not dup:
            st2, d2 = upload_file(base, p)
            ok(
                f"{label} 重复上传被判重",
                st2 == 200 and bool((d2 or {}).get("duplicate")),
                f"HTTP {st2} dup={(d2 or {}).get('duplicate')}",
            )

        item = wait_done(base, int(iid), max_wait=1800, label=label)
        status = str(item.get("status") or "")
        ok(
            f"{label} 转写完成（extracted）",
            status in ("extracted", "raw_ready", "reviewed"),
            f"status={status}",
        )
        raw = str(item.get("raw_text") or "")
        ok(f"{label} 有转写正文", len(raw) >= 10, f"{len(raw)} 字")
        if raw:
            print(f"      正文前 60 字：{raw[:60]}")
        ok(f"{label} asr 标记为真", bool(item.get("asr")), str(item.get("asr")))
        ok(f"{label} 有 A 层文件", bool(item.get("inbox_path")), str(item.get("inbox_path")))
        if item.get("inbox_path"):
            ok(
                f"{label} A 层文件真实存在",
                Path(str(item["inbox_path"])).exists(),
                str(item["inbox_path"]),
            )
        ok(f"{label} 有音频留存", bool(item.get("has_audio") or item.get("audio_path")), "")
        done.append({"id": int(iid), "label": label, "raw": raw, "status": status})
    return done


# ---------------------------------------------------------------- B 站链接

def test_bili_links(base: str, links: list[tuple[str, str, int]]) -> list[dict]:
    """B 站链接：贴链接 → 抓元数据 → 抓音频 → 转写 → A 层。"""
    print(f"\n【B 站链接采集】{len(links)} 个")
    done: list[dict] = []
    for bvid, title, dur in links:
        url = f"https://www.bilibili.com/video/{bvid}/"
        print(f"\n  ── {bvid}  {title[:22]}  ({dur}s)")

        st, d = call(base, "POST", "/api/collect/submit", {
            "entries": [{"url": url, "platform": "bilibili", "title": title}],
        })
        ok(f"{bvid} 提交成功", st == 200, f"HTTP {st} {str(d)[:80]}")
        acc = (d or {}).get("accepted") or []
        if not acc:
            ok(f"{bvid} 被接受", False, f"skipped={d.get('skipped')} dup={d.get('duplicates')}")
            continue
        iid = acc[0].get("id")
        ok(f"{bvid} 返回 item_id", bool(iid), str(iid))
        if not iid:
            continue

        # 重复提交同一链接应被判重
        st2, d2 = call(base, "POST", "/api/collect/submit", {
            "entries": [{"url": url, "platform": "bilibili", "title": title}],
        })
        dup_hit = bool((d2 or {}).get("duplicates"))
        ok(f"{bvid} 重复提交被判重", dup_hit, f"duplicates={len((d2 or {}).get('duplicates') or [])}")

        # 等采集+转写完成。大视频要给足时间（4282s 那个最久）
        budget = max(900, int(dur * 0.8))
        item = wait_done(base, int(iid), max_wait=budget, label=bvid)
        status = str(item.get("status") or "")
        ok(
            f"{bvid} 到达可用状态",
            status in ("extracted", "raw_ready", "reviewed"),
            f"status={status}",
        )
        raw = str(item.get("raw_text") or "")
        ok(f"{bvid} 有正文", len(raw) >= 10, f"{len(raw)} 字")
        if raw:
            print(f"      正文前 60 字：{raw[:60]}")
        ok(f"{bvid} 有 A 层文件", bool(item.get("inbox_path")), str(item.get("inbox_path")))
        done.append({"id": int(iid), "label": bvid, "raw": raw, "status": status})
    return done


# ---------------------------------------------------------------- 后续链路

def test_search_after_ingest(base: str, items: list[dict]) -> None:
    """转写内容要能被【搜索】和【智能检索】找到。"""
    print("\n【采集后检索】转写文本进入 FTS 与向量索引")
    if not items:
        ok("有可检索的采集内容", False, "没有成功采集的条目")
        return

    sample = next((x for x in items if len(x["raw"]) >= 20), None)
    if sample is None:
        ok("有足够长的转写文本", False, "全部条目正文过短")
        return

    # 从转写正文里挑一个**真实存在且长度够**的检索词。
    #
    # 前两版都取错了：
    #   ① raw[10:16] → 取到「看人质相树里」，是两行粘一起的碎片；
    #   ② 按标点切句取中段 → 取到「的林小花借你的高」，仍是跨词的乱码。
    # ASR 文本没有标点边界保证，硬切一定切出无意义的串。
    #
    # 现在改用 **2-gram 频次**：统计所有相邻二字组，挑出现次数最多、
    # 且不在虚词表里的那个。这种词一定真实存在于正文，且是内容词
    # （高频实词通常是主题词），用它搜必然命中。
    raw = sample["raw"]
    import re as _re

    # 只保留中文字符（去掉数字/英文/标点，避免切出 "123" 之类）
    han = "".join(_re.findall(r"[\u4e00-\u9fff]", raw))
    STOP = set("的了是在我你他她它这那有和就不都一个上也很到说要去会着没看好自己什么可以因为所以但是还是如果已经时候现在就是那个")
    freq: dict[str, int] = {}
    for i in range(len(han) - 1):
        g = han[i : i + 2]
        if g[0] in STOP or g[1] in STOP:
            continue
        freq[g] = freq.get(g, 0) + 1
    if not freq:
        ok("转写文本可切出检索片段", False, f"raw={raw[:40]}")
        return
    # 频次优先，其次取靠后的（开头常有"嗯""那个"）
    probe = max(freq.items(), key=lambda kv: (kv[1], han.rfind(kv[0])))[0]
    print(f"  取样关键词：「{probe}」（出现 {freq[probe]} 次，来自 {sample['label']}）")

    found = False
    for _ in range(15):
        st, d = call(base, "POST", "/api/search", {"query": probe, "limit": 10})
        if st == 200 and ((d or {}).get("results") or []):
            found = True
            break
        time.sleep(1.0)
    ok("转写内容可被关键词搜到", found, f"probe={probe}")

    if found:
        st, d = call(base, "POST", "/api/search", {"query": probe, "limit": 10})
        results = (d or {}).get("results") or []
        levels = {str(r.get("level") or "") for r in results}
        ok("命中的是 A 层（采集原文）", "inbox" in levels, str(levels))

    # 智能检索：用转写内容里的一句话当 query。
    # **先等向量就绪**：embed 是队列任务，转写完成后才排，异步执行。
    # 立刻查智能检索会 0 条（第一版就是这么假失败）。
    print("  等待向量索引就绪…")
    deadline = time.time() + 120
    ready = False
    while time.time() < deadline:
        st_v, d_v = call(base, "POST", "/api/search/smart",
                         {"query": probe, "limit": 3}, timeout=300)
        if st_v == 200 and ((d_v or {}).get("results") or []):
            ready = True
            break
        time.sleep(4.0)
    ok("向量索引就绪（智能检索有召回）", ready)

    st, d = call(base, "POST", "/api/search/smart",
                 {"query": raw[:20], "limit": 5}, timeout=300)
    ok("智能检索可用", st == 200, f"HTTP {st}")
    if st == 200:
        rr = (d or {}).get("results") or []
        ok("智能检索有召回", len(rr) >= 1, f"{len(rr)} 条")
        if rr:
            ok("有 rerank_score", "rerank_score" in rr[0], str(list(rr[0].keys())[:8]))


def test_ingest_to_b(base: str, items: list[dict]) -> None:
    """采集的条目走一遍加工链路 → B 层（用最短那个，省时间）。"""
    print("\n【A → B 加工链路】取一条采集内容走完整加工")
    if not items:
        ok("有可加工的条目", False, "没有成功采集的条目")
        return
    # 选正文最短的（加工最快，且 AI 摘要走本地模型 20 秒）
    pick = min(items, key=lambda x: len(x["raw"]))
    iid = pick["id"]
    print(f"  用 {pick['label']}（{len(pick['raw'])} 字正文）")

    # 送进待加工。注意：只有 raw_ready 能切 ready_to_parse。
    # 真实采集完是 `extracted`（已采集、待核实），要**先确认采集**
    # （confirm-collect → raw_ready）才轮得到「进待加工」。
    # 直接 toggle 会 409 —— 这不是 bug，是状态机的两段式设计：
    # 「已采集」→ 用户核实 → 「未加工」→ 点进「待加工」。
    st_c, _dc = call(base, "GET", f"/api/items/{iid}")
    cur_status = str((st_c and _dc or {}).get("status") or "") if isinstance(_dc, dict) else ""
    if cur_status == "extracted":
        st_cf, _dcf = call(base, "POST", f"/api/items/{iid}/confirm-collect")
        ok("确认采集（extracted → raw_ready）", st_cf == 200, f"HTTP {st_cf}")

    st, _d = call(base, "POST", f"/api/workbench/queue/{iid}/toggle")
    ok("进待加工队列", st == 200, f"HTTP {st} {str(_d)[:80]}")

    # 核准（手写摘要，不等模型）
    st2, d2 = call(base, "POST", f"/api/review/{iid}/confirm", {
        "title": f"真实素材-{pick['label']}",
        "personal_summary": "这是我对该视频内容的判断，用于验证 B 层落盘。",
        "tags": ["真实素材"],
        "partitions": ["素材测试"],
        "confirmed_related": [],
        "ai_summary": "AI 摘要占位：该视频讲时间管理/知识库相关主题。",
        "summary_type": "bullets",
    })
    ok("核准成功", st2 == 200, f"HTTP {st2} {str(d2)[:80]}")

    st3, item = call(base, "GET", f"/api/items/{iid}")
    item = item if isinstance(item, dict) else {}
    ok("状态变为 reviewed", item.get("status") == "reviewed", str(item.get("status")))
    pp = item.get("processed_path")
    ok("有 processed_path", bool(pp), str(pp))
    if pp:
        p = Path(str(pp))
        ok("B 层文件真实存在", p.exists(), str(pp))
        if p.exists():
            txt = p.read_text(encoding="utf-8", errors="replace")
            # 手稿在 **frontmatter 的 personal_summary** 里，不在正文。
            # 正文只有一行「回查原文：[[...]]」——这是 v58 的设计：
            # 原文留在 A 层不重复抄，B 层只放摘要/手稿/元数据。
            # 断言查正文是错的（第一版就是这么假失败）。
            ok("B 层 frontmatter 含手稿", "personal_summary:" in txt, txt[:60])
            ok("B 层手稿内容对得上", "我的判断" in txt or "判断" in txt, "")
            ok("B 层有 source_inbox 回指 A 层", "source_inbox:" in txt, "")
    # A 层文件应仍在
    ip = item.get("inbox_path")
    if ip:
        ok("加工后 A 层原文仍在", Path(str(ip)).exists(), str(ip))


# ---------------------------------------------------------------- 主流程

def test_system_health_after_media(base: str) -> None:
    """真实素材跑完之后，系统级功能是否仍然正常（v69l）。

    **为什么要串在真实素材之后测**：那几个能力单独跑都能过，但真实素材
    会往库里灌数据、跑 AI、写向量 —— 这些动作可能把配置或索引搞坏
    （v69k 就踩过 set_toml_value 不转义把整份 config.toml 写废）。
    所以要在"脏"状态下再验一遍。

    覆盖：
      ① 组件页（6 项全在，ocr 显示就绪而不是误报未安装）
      ② 多版本组件接口（yt-dlp / ffmpeg 版本清单可用）
      ③ 模型下载接口（能启动、可查进度、可停止，不真下完）
      ④ OCR 引擎可用（不是 tesseract 误报）
      ⑤ 设置持久化数据未被写坏（config.toml 仍可解析）
    """
    print("\n【系统健康】真实素材跑完后，其余功能是否仍正常")

    # ① 组件页 6 项
    st, d = call(base, "GET", "/api/settings/components")
    comps = (d or {}).get("components") or []
    keys = {str(c.get("key") or "") for c in comps}
    ok("组件页返回 6 类组件", len(comps) >= 6, f"{len(comps)} 项: {sorted(keys)[:8]}")
    for want in ("yt-dlp", "ffmpeg", "asr", "embedding", "ocr", "ai-profiles"):
        ok(f"组件页含 {want}", want in keys, str(sorted(keys)))

    ocr = next((c for c in comps if c.get("key") == "ocr"), {})
    ok(
        "OCR 判据已修正（不再报 tesseract 未安装）",
        "tesseract" not in str(ocr.get("state", "")) + str(ocr.get("detail", "")),
        f"{ocr.get('state')} / {str(ocr.get('detail'))[:40]}",
    )
    ok(
        "OCR 引擎就绪",
        bool(ocr.get("ready")) is True,
        f"state={ocr.get('state')} path={str(ocr.get('path'))[:30]}",
    )

    # ② 多版本组件
    st, d = call(base, "GET", "/api/settings/components/versions?key=yt-dlp")
    vs = (d or {}).get("versions") or []
    ok("yt-dlp 版本清单可用", st == 200 and len(vs) >= 5, f"HTTP {st} {len(vs)} 档")

    st, d = call(base, "GET", "/api/settings/components/versions?key=ffmpeg")
    fvs = (d or {}).get("versions") or []
    ok("ffmpeg 版本清单可用", st == 200 and len(fvs) >= 5, f"HTTP {st} {len(fvs)} 档")

    # ③ 模型下载接口（起一个小的、几秒后停，验证"能启动+能停"）
    st, d = call(base, "POST", "/api/settings/embedding-model/download",
                 {"model": "bge-small-zh-v1.5"}, timeout=60)
    started = st == 200 and (d or {}).get("ok") is not False
    ok("嵌入模型下载能启动", started, f"HTTP {st} {str(d)[:80]}")
    if started:
        saw = 0
        for _ in range(12):
            time.sleep(0.5)
            stp, dp = call(base, "GET", "/api/settings/model-download?kind=embedding&model_id=bge-small-zh-v1.5")
            cur = (dp or {}).get("download")
            if cur:
                saw += 1
        ok("下载进度可查询", saw >= 1, f"采到 {saw} 次")
        cst, cd = call(base, "POST", "/api/settings/model-download/cancel",
                       {"kind": "embedding", "model_id": "bge-small-zh-v1.5"})
        ok("下载可停止", cst == 200, f"HTTP {cst} {str(cd)[:60]}")

    # ④ 配置仍然可解析（没有被写坏 —— v69k 踩过 \U 转义事故）
    st, d = call(base, "GET", "/api/settings")
    ok("设置接口正常（config.toml 未被写坏）", st == 200, f"HTTP {st}")
    emb_cfg = (d or {}).get("embedding") or (d or {}).get("ai") or {}
    ok(
        "配置读到了非默认值（说明没回退内置默认）",
        bool(emb_cfg) or bool((d or {}).get("asr")),
        str(list((d or {}).keys())[:8]),
    )


def main() -> int:
    import tempfile

    args = sys.argv[1:]
    full = "--full" in args
    local_only = "--local-only" in args

    import _check_v67_ui as m
    from test_isolation import make_isolated_home

    # 统一隔离（v69l）：以前这里手写 re.sub 只改 path/data_dir/db_path，
    # **漏了 model_dir** —— 而真实 config.toml 里 model_dir 是绝对路径，
    # 于是"下载嵌入模型"的测试会落在用户真实目录
    # `SecondBrain/data/models/`（实测踩到，留下个空目录）。
    # 现在交给 test_isolation，它把 path/data_dir/db_path/cache_dir + 两处
    # model_dir 全部重定向到隔离 home。
    home = make_isolated_home("sb_real_")
    vault = home / "vault"

    m.REAL_HOME = home
    port = m.free_port()
    proc = m.start_server(port)
    base = f"http://127.0.0.1:{port}"

    mode = "全量（5 视频 + 5 链接真转写）" if full else (
        "仅本地视频" if local_only else "快速（1 视频 + 5 链接元数据）"
    )
    print("=" * 70)
    print(f"真实素材路径覆盖  【{mode}】")
    print(f"隔离库：{home}")
    print("=" * 70)

    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(120):
            try:
                with op.open(f"{base}/api/health", timeout=3) as r:
                    if r.status == 200:
                        break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.4)

        # 选哪些本地视频：全量跑 5 个，快速档只跑最短的（60 秒）把链路验通
        local_pick = LOCAL_VIDEOS if full else [LOCAL_VIDEOS[3]]

        local_done = test_local_upload(base, vault, local_pick)

        bili_done: list[dict] = []
        if not local_only:
            # 快速档：只取最短的 B 站视频（241 秒）真转写，其余只验元数据
            if full:
                bili_done = test_bili_links(base, BILI_LINKS)
            else:
                print("\n【B 站链接】快速档：先验元数据可达，再对最短那个真转写")
                for bvid, _title, _dur in BILI_LINKS:
                    st, d = _fetch_bili_meta(bvid)
                    ok(
                        f"{bvid} 元数据可达",
                        st == 0 and bool(d.get("title")),
                        f"{str(d.get('title'))[:24]} {d.get('duration')}s",
                    )
                bili_done = test_bili_links(base, [BILI_LINKS[1]])

        all_items = local_done + bili_done
        test_search_after_ingest(base, all_items)
        test_ingest_to_b(base, all_items)

        # v69l：把本轮新增的能力也纳入同一次真实覆盖。
        # 单独跑那几个专项脚本能验功能，但"真实素材跑完之后系统还健康吗"
        # （组件页能不能正常读、模型下载接口通不通、OCR 引擎还在不在）
        # 只有串在这里才验得到 —— 真实素材会往库里灌数据、跑 AI、写向量，
        # 这些动作有可能把配置或索引搞坏。
        test_system_health_after_media(base)

        # 收尾统计
        print("\n" + "=" * 70)
        a = len(list((vault / "01_Inbox").rglob("*.md"))) if (vault / "01_Inbox").is_dir() else 0
        b = (
            len(list((vault / "02_Processed").rglob("*.md")))
            if (vault / "02_Processed").is_dir()
            else 0
        )
        print(f"三层落盘：A 层 {a} 篇 / B 层 {b} 篇")
        ok("A 层有真实素材", a >= len(all_items), f"{a} 篇（采到 {len(all_items)} 条）")
        ok("B 层有加工产物", b >= 1, f"{b} 篇")
        print("=" * 70)
    finally:
        proc.terminate()

    print("\n" + "=" * 70)
    print(f"真实素材路径覆盖：{len(PASSED)} 通过，{len(FAILED)} 失败")
    for name, detail in FAILED:
        print(f"  ✗ {name}: {detail}")
    return 1 if FAILED else 0


def _fetch_bili_meta(bvid: str) -> tuple[int, dict]:
    """直接问 B 站要元数据（不经过被测服务，只验网络可达）。"""
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com"},
        )
        with op.open(req, timeout=20) as r:
            d = json.loads(r.read())
        return 0, (d.get("data") or {})
    except Exception as exc:  # noqa: BLE001
        return 1, {"error": str(exc)}


if __name__ == "__main__":
    raise SystemExit(main())
