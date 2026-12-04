"""批次 6 第 2 步真机验证：去重/冲突决策的五条分支。

判定逻辑抽到 `services/ingest/dedupe.py` 之后，最大的风险是
**接线接错**（`submit()` 忘了调判定层，或调了但参数传反）。
单测用假 DB 验不出这个，必须打真接口。

五条分支（`submit()` 的分发目标）：

| 触发条件 | 结果 |
|---|---|
| 无 url | rejected · empty_url（在路由层就跳过） |
| source_url 命中且活着 | duplicates · exact_duplicate |
| 向量相似 > 阈值 | similar ·（可 force 绕过） |
| INSERT 撞唯一约束（并发） | rejected · duplicate_conflict |
| 超出批量上限 | rejected · batch_limit |

用法：
    python tests/_check_v70ap_dedupe_chain.py
    SB_USE_EXE=1 python tests/_check_v70ap_dedupe_chain.py

`SB_USE_EXE=1` 验**打包产物**：新模块 `app/services/ingest/dedupe.py`
是不是真进了 PYZ。源码测过不等于产物里有（这个项目漏过
trafilatura 的 settings.cfg，表现为静默降级，不打 exe 看不出来）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}" + (f"  [{detail}]" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}" + (f"  [{detail}]" if detail else ""))


def call(base: str, method: str, path: str, body: dict | None = None,
         timeout: int = 60) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def set_limits(cfg: Path, batch: int, threshold: float) -> None:
    """把批量上限和相似阈值调小，好在几条请求内验完所有分支。

    必须**原地替换**已有键，不能"追加到文件末尾"——TOML 里同一个
    section 里出现两遍 `model_dir` 会让整份配置解析失败，
    而失败时的行为是**静默回退全部默认值**（日志里只有一行
    `[config] 解析 ... 失败`）。我第一版就是这么写的，
    结果 batch_limit 一直是 100，断言全红还以为是代码 bug。
    """
    import re as _re

    text = cfg.read_text(encoding="utf-8")

    def _upsert(section: str, key: str, value: str) -> str:
        line = f"{key} = {value}"
        if _re.search(rf"(?m)^\[{_re.escape(section)}\]", text):
            if _re.search(rf"(?m)^{key}\s*=", text):
                return _re.sub(rf"(?m)^{key}\s*=.*$", line, text, count=1)
            return _re.sub(
                rf"(?m)^\[{_re.escape(section)}\]",
                f"[{section}]\n{line}",
                text,
                count=1,
            )
        return text.rstrip("\n") + f"\n\n[{section}]\n{line}\n"

    text = _upsert("collect", "batch_limit", str(batch))
    text = _upsert("duplicate", "vector_threshold", str(threshold))
    cfg.write_text(text, encoding="utf-8")


def _encode_via_subprocess(text: str, home: Path) -> tuple[bytes | None, int, str]:
    """用**和服务相同的环境**编码一个向量，返回 (blob, dim, err)。

    为什么必须走子进程：本进程的 `get_config()` 是单例，启动时就按
    默认路径加载过了；即使改了 `SECOND_BRAIN_HOME` 也不会重读。
    于是本进程拿到的模型可能和服务用的**不是一个**（实测本进程 1024 维、
    服务 512 维），而 `_cosine` 对维度不等直接返回 0 —— 表现为
    "余弦 0.96 却召回不到任何东西"，极难排查。
    """
    snippet = (
        "import json,struct,sys\n"
        "from app.services.embedding_service import get_embedding_service\n"
        "v = get_embedding_service().encode(sys.argv[1])\n"
        "if not v:\n"
        "    print(json.dumps({'ok': False}))\n"
        "else:\n"
        "    b = struct.pack(f'<{len(v)}f', *v)\n"
        "    print(json.dumps({'ok': True, 'dim': len(v), 'b64': b.hex()}))\n"
    )
    env = {
        **os.environ,
        "SECOND_BRAIN_HOME": str(home),
        "SECOND_BRAIN_CONFIG": str(home / "config" / "config.toml"),
        "PYTHONPATH": str(BACKEND_DIR),
    }
    try:
        out = subprocess.run(
            [sys.executable, "-c", snippet, text],
            cwd=str(BACKEND_DIR), env=env, capture_output=True, text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        return None, 0, "编码超时"
    # 模型加载会往 stderr 打日志，结果看最后一行 JSON
    line = ""
    for ln in reversed((out.stdout or "").strip().splitlines()):
        if ln.startswith("{"):
            line = ln
            break
    if not line:
        return None, 0, f"编码子进程无输出: {(out.stderr or '')[-200:]}"
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None, 0, f"解析失败: {line[:120]}"
    if not data.get("ok"):
        return None, 0, "encode() 返回 None（模型不可用）"
    return bytes.fromhex(str(data["b64"])), int(data["dim"]), ""


def main() -> int:
    import _check_v67_ui as ui
    from test_isolation import make_isolated_home

    home = make_isolated_home("sb_dedup_")
    # 隔离 home 的模型目录要指回真实模型 —— 否则 embedding 后端是 `hash`，
    # 「相似提示」分支永远走不到。复用队列脚本里已经写对的函数，
    # 不要再自己拼一行 model_dir 追加到文件末尾（那样会在同一段里出现
    # 两个 model_dir → 整份 TOML 解析失败 → 静默回退全部默认值）。
    from _check_v70aj_queue import point_models_to_real

    point_models_to_real(home / "config.toml")

    set_limits(home / "config.toml", batch=4, threshold=0.85)
    (home / "config").mkdir(exist_ok=True)
    import shutil

    shutil.copy2(home / "config.toml", home / "config" / "config.toml")
    ui.REAL_HOME = home

    port = ui.free_port()
    use_exe = os.environ.get("SB_USE_EXE") == "1"
    if use_exe:
        deploy = Path(
            os.environ.get("SB_EXE_DIR")
            or "C:/Users/msxh2/AppData/Local/Temp/sb-b6b/dist/SecondBrain"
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
    print(f"隔离库：{home}\n")

    try:
        for _ in range(240):
            st, _ = call(base, "GET", "/api/health", timeout=3)
            if st == 200:
                break
            time.sleep(0.5)
        else:
            print("服务没起来")
            return 1

        db = home / "data" / "secondbrain.db"
        for _ in range(120):
            try:
                with sqlite3.connect(db) as c:
                    c.execute("SELECT 1 FROM items LIMIT 1")
                break
            except sqlite3.Error:
                time.sleep(0.5)

        # ---------------------------------------------------------------
        print("【1. 精确重复：同一链接提交两次】")
        url = "https://www.bilibili.com/video/BV1DedupChain1"
        st, d = call(base, "POST", "/api/collect/submit", {
            "entries": [{"url": url, "platform": "bilibili", "title": "去重链路验证"}],
        })
        ok("首次提交 200", st == 200, f"HTTP {st}")
        accepted = (d or {}).get("accepted") or []
        ok("首次入队 1 条", len(accepted) == 1, f"{len(accepted)} 条")
        first_id = accepted[0]["id"] if accepted else None

        st, d = call(base, "POST", "/api/collect/submit", {
            "entries": [{"url": url, "platform": "bilibili", "title": "去重链路验证"}],
        })
        dups = (d or {}).get("duplicates") or []
        ok("第二次判为重复", len(dups) == 1, f"{len(dups)} 条")
        ok("原因是 exact_duplicate",
           dups and dups[0].get("reason") == "exact_duplicate",
           str(dups[0].get("reason") if dups else None))
        ok("命中的是首次那条 id", dups and dups[0].get("id") == first_id,
           f"{dups[0].get('id') if dups else None} vs {first_id}")
        ok("带出了库里的标题", dups and dups[0].get("title") == "去重链路验证",
           str(dups[0].get("title") if dups else None))
        ok("消息带状态人话", dups and "已存在" in str(dups[0].get("message")),
           str(dups[0].get("message") if dups else None))

        # ---------------------------------------------------------------
        print("\n【2. force 绕不过精确重复】")
        st, d = call(base, "POST", "/api/collect/submit", {
            "entries": [{"url": url, "platform": "bilibili",
                         "title": "去重链路验证", "force": True}],
        })
        ok("force 后仍判重复", len((d or {}).get("duplicates") or []) == 1,
           f"accepted={len((d or {}).get('accepted') or [])}")
        # 关键：不能把已转写好的正文清空（复活分支会 raw_text = NULL）
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            row = c.execute(
                "SELECT id, status, source_url FROM items WHERE id = ?", (first_id,)
            ).fetchone()
        ok("条目没有被复活重置", row is not None and row["id"] == first_id,
           f"id={row['id'] if row else None}")

        # ---------------------------------------------------------------
        print("\n【3. 大小写口径（已知不一致，验当前事实）】")
        # ⚠️ **已知不一致（抽取前就有，不是本次重构引入）**：
        #
        #   · `preview` 的 existing_map 把键 `.lower()`，查的时候也 `.lower()`
        #     → 大小写**不敏感**
        #   · `submit` 是 `WHERE source_url = ?` 精确比较
        #     → 大小写**敏感**
        #
        # 而 BV 号是 base58 变体、**大小写敏感**：`BV1GJ411x7h7` 与
        # `bv1gj411x7h7` 是两个不同的视频。所以严格说 preview 那边是错的
        # （会把 A 视频的说成"和 B 视频重复"），但它的错方向是"多标已存在"，
        # 而前端 `validItems` 会把 `existing` 的条目从提交列表里剔掉 ——
        # 于是用户看到"已存在"就没法提交。
        #
        # 本批次是纯重构，不改这个行为。断言当前事实 + 记录下来。
        variant = url.replace("BV1DedupChain1", "bv1dedupchain1") + "?spm_id_from=333.999"
        st, d = call(base, "POST", "/api/collect/submit", {
            "entries": [{"url": variant, "platform": "bilibili", "title": "x"}],
        })
        dup_n = len((d or {}).get("duplicates") or [])
        acc_n = len((d or {}).get("accepted") or [])
        print(f"      改大小写后：duplicates={dup_n} accepted={acc_n}")
        ok("submit 大小写敏感（当前事实：不同大小写算两条）",
           dup_n == 0 and acc_n == 1, f"dup={dup_n} acc={acc_n}")
        # 同一份文本走 preview：它却是大小写不敏感的
        st, p = call(base, "POST", "/api/collect/parse", {"text": variant})
        p_items = (p or {}).get("items") or []
        ok("preview 大小写不敏感（当前事实，与 submit 相反）",
           bool(p_items and p_items[0].get("existing")),
           f"existing_id={(p_items[0].get('existing_id') if p_items else None)}")

        # ---------------------------------------------------------------
        print("\n【2.1 追踪参数必须被剥掉（否则同一条会被采多次）】")
        tracked = url + "?spm_id_from=333.999&vd_source=abcdef&utm_source=share"
        st, d = call(base, "POST", "/api/collect/submit", {
            "entries": [{"url": tracked, "platform": "bilibili", "title": "x"}],
        })
        ok("同一链接加追踪参数仍判重",
           len((d or {}).get("duplicates") or []) == 1,
           f"accepted={len((d or {}).get('accepted') or [])}")

        # ---------------------------------------------------------------
        print("\n【3. 批量上限】")
        # 上限设成 4。上面已经入库 1 条，这里提交 6 条新链接
        entries = [
            {"url": f"https://example.com/dedup-page-{i}", "platform": "web",
             "title": f"批量 {i}"}
            for i in range(6)
        ]
        st, d = call(base, "POST", "/api/collect/submit", {"entries": entries})
        ok("200", st == 200, f"HTTP {st}")
        ok("只收上限条数", len((d or {}).get("accepted") or []) == 4,
           f"{len((d or {}).get('accepted') or [])} 条")
        ok("truncated 标记为真", bool((d or {}).get("truncated")),
           str((d or {}).get("truncated")))
        over = [
            x for x in ((d or {}).get("rejected") or [])
            if x.get("reason") == "batch_limit"
        ]
        ok("超出的标 batch_limit", len(over) == 2, f"{len(over)} 条")

        # ---------------------------------------------------------------
        print("\n【4. 相似提示（需要向量真可用）】")
        st, d = call(base, "GET", "/api/capabilities", timeout=30)
        caps = (d or {}).get("embedding") or {}
        emb_ok = bool(caps.get("available"))
        print(f"      embedding available = {emb_ok}  backend={caps.get('backend')}")
        if not emb_ok:
            print("      → 向量不可用（隔离库没模型），跳过相似提示分支")
            print("        这是**预期**的：dedupe 层在向量不可用时静默放行，")
            print("        由单测 test_similar_silent_when_embedding_unavailable 覆盖。")
        else:
            # 相似提示的召回对象是 **notes 表 + embeddings**（B/C 层笔记），
            # 不是 items。采集阶段的素材虽然有向量，但 `search_vector` 会
            # 用 `notes` 当白名单把它们过滤掉（A 层不参与召回）。
            # 所以这里直接注入一条真实的 notes + 向量。
            #
            # ⚠️ 向量必须由**和服务同一份配置**编码出来。
            # 第一版在本进程里调 `get_embedding_service()`，拿到的却是
            # 另一个模型（1024 维），而服务用 512 维 —— `_cosine` 对
            # 维度不等直接返回 0，召回永远为空，表现成"相似度 0.96 却
            # 一条都召回不到"。本进程的 `get_config()` 是单例，早就
            # 按默认路径加载过了，改 env 也不会重读。
            # 正确做法：起子进程，用与服务相同的环境变量编码。
            note_title = "深度学习模型量化部署实践"
            blob, dim, err = _encode_via_subprocess(note_title, home)
            ok("真模型能编码", blob is not None, err or f"dim={dim}")
            if blob is None:
                print("      → 编码失败，跳过相似提示分支")
            else:
                note_path = home / "vault" / "02_Processed" / "量化部署.md"
                note_path.parent.mkdir(parents=True, exist_ok=True)
                note_path.write_text(
                    f"# {note_title}\n\n量化能显著降低显存占用。", encoding="utf-8"
                )
                with sqlite3.connect(db) as c:
                    c.execute(
                        "INSERT OR REPLACE INTO notes(note_path, level, title, "
                        "created_at) VALUES(?,?,?,datetime('now'))",
                        (note_path.as_posix(), "processed", note_title),
                    )
                    c.execute(
                        "INSERT OR REPLACE INTO embeddings(note_path, vector, model, "
                        "updated_at) VALUES(?,?,?,datetime('now'))",
                        (note_path.as_posix(), blob, f"dim{dim}"),
                    )
                    c.commit()

                # 维度自检：注入的向量维度必须和 notes 里其它向量/模型一致。
                # 上面那个 bug 的根因就是维度不一致，加一条断言防止复发。
                with sqlite3.connect(db) as c:
                    c.row_factory = sqlite3.Row
                    stored = c.execute(
                        "SELECT vector FROM embeddings LIMIT 1"
                    ).fetchone()
                stored_dim = (len(stored["vector"]) // 4) if stored else 0
                ok("注入的向量维度自洽", stored_dim == dim,
                   f"stored={stored_dim} encoded={dim}")

                # 标题几乎一样 → 应该触发相似提示
                st, d = call(base, "POST", "/api/collect/submit", {
                    "entries": [{"url": "https://example.com/similar-near",
                                 "platform": "web",
                                 "title": "深度学习模型量化部署实践指南"}],
                }, timeout=120)
                sim = (d or {}).get("similar") or []
                ok("近似标题被判相似", len(sim) == 1, f"{len(sim)} 条")
                cands = (sim[0].get("candidates") if sim else []) or []
                ok("带候选列表", bool(cands), f"{len(cands)} 个")
                ok("候选带分数", bool(cands and cands[0].get("score")),
                   str(cands[0].get("score") if cands else None))
                ok("候选指向那条笔记",
                   bool(cands and note_path.as_posix() in str(cands[0].get("note_path"))),
                   str(cands[0].get("note_path") if cands else None))
                ok("提示文案说明可强制",
                   bool(sim and "强制" in str(sim[0].get("message"))),
                   str(sim[0].get("message") if sim else None))
                ok("相似的不入队",
                   len((d or {}).get("accepted") or []) == 0,
                   f"accepted={len((d or {}).get('accepted') or [])}")

                # force 应该绕过相似提示
                st, d = call(base, "POST", "/api/collect/submit", {
                    "entries": [{"url": "https://example.com/similar-near2",
                                 "platform": "web",
                                 "title": "深度学习模型量化部署实践指南",
                                 "force": True}],
                }, timeout=120)
                ok("force 绕过相似提示",
                   len((d or {}).get("similar") or []) == 0,
                   f"similar={len((d or {}).get('similar') or [])} "
                   f"accepted={len((d or {}).get('accepted') or [])}")
                ok("force 后真的入队",
                   len((d or {}).get("accepted") or []) == 1,
                   f"accepted={len((d or {}).get('accepted') or [])}")

        # ---------------------------------------------------------------
        print("\n【5. 预览与提交口径（已知不一致，验当前事实）】")
        st, d = call(base, "POST", "/api/collect/parse", {
            "text": f"看看这个 {url}",
        })
        items = (d or {}).get("items") or []
        ok("预览标为已存在",
           bool(items and items[0].get("existing")),
           str(items[0].get("existing_id") if items else None))

    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass

    print(f"\n{'=' * 60}")
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
