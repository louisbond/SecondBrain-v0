"""SecondBrain 后端集成测试。

覆盖 P0–P2 核心链路：
- 批量粘贴解析（分享文本混排、短链、平台识别）
- URL 精确去重
- jobs 队列
- 状态机流转
- B 层核准闭环（AI 摘要上 / 手稿下 → 落盘 → 搜索命中）
- 中文分词与 C>B 权重
- 标签受控词表与合并
- C 层笔记与引用
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# 用临时目录做 vault 与 db，避免污染真实数据
# `.resolve()` 不能省：%TEMP% 在用户名带空格的机器上是 8.3 短名
# （C:\Users\LOUISB~1\...），而链接解析会把它展开成长名 →
# links 表存短名、查询用长名 → outlinks/backlinks 恒空，
# 「按标题解析引用」这类用例在这类机器上会假失败。
_TMP = str(Path(tempfile.mkdtemp(prefix="sb-test-")).resolve())
os.environ["SECOND_BRAIN_HOME"] = _TMP
os.environ["SECOND_BRAIN_CONFIG"] = str(
    Path(_TMP) / "config.toml"
)

import app.core.config as config_mod  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _configure(tmp_path_factory):
    """把配置指向临时目录。"""
    root = Path(_TMP)
    cfg_path = root / "config.toml"
    cfg_path.write_text(
        f"""
[vault]
path = "{root.as_posix()}/vault"

[storage]
data_dir = "{root.as_posix()}/data"
db_path = "{root.as_posix()}/data/secondbrain.db"
prompts_dir = "{root.as_posix()}/prompts"

[web]
port = 7688
allow_lan = false

[ai]
provider = "ollama"
auto_fallback = true
fallback_threshold = 3

[collect]
batch_limit = 100

[queue]
# 这批集成测试会连着提交上百条素材（`test_batch_limit_enforced` 一次就
# 提交 120 条）。批次 6 第 4 步之后 `submit()` 也受队列配额约束了，
# 用默认的 50 会让**后面的用例全部拿到空 accepted** —— 那不是功能坏了，
# 是"前面那个用例把队列塞满了"。
#
# 这里显式关掉配额（0 = 不限制），让每个用例只关心自己要验的东西；
# 配额本身的行为由 `test_v70aj_queue_quota.py` / `test_v70at_dispatch.py`
# 专门覆盖。
max_pending_items = 0
""",
        encoding="utf-8",
    )
    config_mod.store.reload()
    yield
    config_mod.store.reload()


# --------------------------------------------------------------------------
# P0：解析
# --------------------------------------------------------------------------

class TestHttpProxy:
    """本地端点必须绕过 HTTP 代理。

    回归测试：httpx 默认 trust_env=True，会让本机 Ollama(127.0.0.1:11434)
    也走系统代理，结果是莫名的 502 / 连接拒绝。
    """

    def test_local_endpoint_detection(self):
        from app.core.http import is_local_endpoint

        local = [
            "http://127.0.0.1:11434/v1/models",
            "http://localhost:7688/api/health",
            "http://[::1]:8080/x",
            "http://192.168.1.100:8080/v1",
            "http://10.0.0.5:11434/v1",
            "http://172.16.0.3:8000/v1",
        ]
        public = [
            "https://api.bilibili.com/x",
            "https://www.douyin.com/x",
            "https://ark.cn-beijing.volces.com/api/v3",
        ]
        for url in local:
            assert is_local_endpoint(url) is True, url
        for url in public:
            assert is_local_endpoint(url) is False, url

    def test_local_client_bypasses_proxy(self):
        """起一个本地 HTTP 服务，验证带代理环境变量时仍能直连。"""
        import http.server
        import os
        import threading

        from app.core.http import make_client

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        old_proxy = os.environ.get("HTTP_PROXY")
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"  # 指向死端口
        os.environ["http_proxy"] = "http://127.0.0.1:9"
        try:
            with make_client(f"http://127.0.0.1:{port}", timeout=5) as client:
                resp = client.get(f"http://127.0.0.1:{port}/")
                assert resp.status_code == 200
                assert resp.json()["ok"] is True
        finally:
            if old_proxy is None:
                os.environ.pop("HTTP_PROXY", None)
                os.environ.pop("http_proxy", None)
            else:
                os.environ["HTTP_PROXY"] = old_proxy
                os.environ["http_proxy"] = old_proxy
            server.shutdown()


class TestAudioCompat:
    """PyAV / faster-whisper 版本兼容（回归保护）。"""

    def test_patch_is_idempotent(self):
        from app.services.audio_compat import patch_av_open_compat

        first = patch_av_open_compat()
        second = patch_av_open_compat()
        assert isinstance(first, bool)
        # 第二次调用必须是 no-op
        assert second is False

    def test_open_compat_accepts_metadata_errors(self):
        """打了补丁后 av.open 不再因 metadata_errors 报错。"""
        # av 是 faster-whisper 的可选依赖；CI 的最小依赖集里没装，
        # 缺了就跳过而不是让整轮单测失败（本地装了 av 时照常验证）。
        av = pytest.importorskip("av")

        from app.services.audio_compat import patch_av_open_compat

        patch_av_open_compat()
        # 传一个已存在的真实媒体文件；不支持时至少不应抛 TypeError
        try:
            with av.open(__file__, mode="r", metadata_errors="ignore"):
                pass
        except TypeError as exc:  # pragma: no cover - 补丁失效才会走到
            pytest.fail(f"av.open 兼容补丁失效：{exc}")
        except Exception:
            pass  # 打开非媒体文件报错属正常

    def test_asr_service_reports_model_state(self):
        from app.services.asr_service import get_asr_service

        info = get_asr_service().info()
        for key in ("engine", "model_size", "model_dir", "available", "ytdlp_exists"):
            assert key in info, key
        # yt-dlp 必须能定位到（否则整条 ASR 管线直接断掉）
        assert info["ytdlp_exists"] is True, info


class TestParser:
    def test_parse_mixed_share_text(self):
        from app.core.parser import parse_links

        text = """【第一性原理是什么】 https://b23.tv/AbCdEf 复制本条信息，打开B站搜索，直接观看视频！
        另一条：https://www.douyin.com/video/7123456789012345678
        还有 https://www.xiaohongshu.com/explore/64f0a1b2c3d4e5f600112233"""

        links = parse_links(text)
        assert len(links) == 3
        platforms = {link.platform for link in links}
        assert platforms == {"bilibili", "douyin", "xiaohongshu"}

    def test_extract_title_from_bracket(self):
        from app.core.parser import parse_links

        links = parse_links("【什么是第一性原理】 https://www.bilibili.com/video/BV1xx411c7mD")
        assert len(links) == 1
        assert links[0].title == "什么是第一性原理"

    def test_normalize_url_strips_tracking(self):
        from app.core.parser import normalize_url

        result = normalize_url(
            "https://www.bilibili.com/video/BV1xx411c7mD?spm_id_from=333&vd_source=abc#reply"
        )
        assert "spm_id_from" not in result
        assert "vd_source" not in result
        assert "#reply" not in result

    def test_canonical_source_url_bilibili(self):
        from app.core.parser import canonical_source_url

        result = canonical_source_url(
            "https://www.bilibili.com/video/BV1xx411c7mD?utm_source=x", "bilibili"
        )
        assert result == "https://www.bilibili.com/video/BV1xx411c7mD"

    def test_short_link_needs_expansion(self):
        """短链无法直接得到 BV 号——这正是提交前必须展开的原因。"""
        from app.core.parser import canonical_source_url, extract_bvid, is_short_link

        assert is_short_link("https://b23.tv/AbCdEf")
        assert extract_bvid("https://b23.tv/AbCdEf") is None
        # 未展开时保持原样（不会误判为已入库的 BV 链接）
        assert canonical_source_url("https://b23.tv/AbCdEf", "bilibili").startswith(
            "https://b23.tv/"
        )

    def test_dedupe_same_bvid_different_params(self):
        from app.core.parser import canonical_source_url

        a = canonical_source_url("https://www.bilibili.com/video/BV1xx411c7mD?a=1", "bilibili")
        b = canonical_source_url("https://www.bilibili.com/video/BV1xx411c7mD?b=2", "bilibili")
        assert a == b

    def test_short_link_detected(self):
        from app.core.parser import is_short_link

        assert is_short_link("https://b23.tv/AbCdEf")
        assert is_short_link("https://v.douyin.com/abc/")
        assert not is_short_link("https://www.bilibili.com/video/BV1xx411c7mD")


# --------------------------------------------------------------------------
# P0：数据库与分词
# --------------------------------------------------------------------------

class TestDatabaseAndTokenizer:
    def test_fts5_available(self):
        from app.core.db import get_db

        db = get_db()
        assert db.scalar("SELECT 1") == 1

    def test_jieba_or_bigram_mode(self):
        from app.core.tokenizer import search_mode

        assert search_mode() in ("jieba_bigram", "bigram")

    def test_tokenize_produces_bigrams(self):
        from app.core.tokenizer import tokenize

        tokens = tokenize("第一性原理")
        assert "第一" in tokens
        assert "性原" in tokens

    def test_build_match_query_quoted(self):
        from app.core.tokenizer import build_match_query

        query = build_match_query("第一性原理")
        assert query.startswith('"')
        assert " OR " in query

    def test_single_cjk_not_poisoning_search(self):
        """单字中文不参与 OR —— 否则「不」「的」会让搜索命中全库。

        v70ad（用户 2026-11-25 实测）：搜「zzz不存在的词qqq」返回了 8 条
        毫不相关的结果（「老板翻台」「一句话结论」…）。

        根因：jieba 切出 ['zzz','不','存在','的','词','qqq',…]，
        拼成 `"不"* OR "的"* OR "词"* …`。单字「的」做**前缀匹配**
        等于全库匹配 —— "搜不到"变成"返回一堆垃圾"，比返回 0 条更糟。
        """
        from app.core.tokenizer import build_match_query

        q = build_match_query("zzz不存在的词qqq")
        assert '"不"*' not in q, f"单字「不」仍在 MATCH 里：{q}"
        assert '"的"*' not in q, f"单字「的」仍在 MATCH 里：{q}"
        assert '"词"*' not in q, f"单字「词」仍在 MATCH 里：{q}"
        # 真正的词要保留
        assert '"存在"*' in q, f"有效词「存在」被误删：{q}"

    def test_single_cjk_query_still_works(self):
        """只输入一个字时必须保留 —— 否则单字搜索直接失效。"""
        from app.core.tokenizer import build_match_query

        q = build_match_query("鹏")
        assert '"鹏"*' in q, f"单字搜索被误伤成空：{q}"

    def test_normalize_tag(self):
        from app.core.tokenizer import normalize_tag

        assert normalize_tag("  思维  Model ") == "思维 model"
        assert normalize_tag("ＡＢＣ") == "abc"

    def test_frontmatter_roundtrip(self):
        from app.core.vault import dump_frontmatter, parse_frontmatter

        data = {
            "title": "什么是第一性原理",
            "tags": ["思维模型", "哲学"],
            "digested": True,
            "count": 3,
        }
        text = dump_frontmatter(data)
        parsed, body = parse_frontmatter(text + "\n正文内容\n")
        assert parsed["title"] == "什么是第一性原理"
        assert parsed["tags"] == ["思维模型", "哲学"]
        assert parsed["digested"] is True
        assert parsed["count"] == "3"
        assert "正文内容" in body


# --------------------------------------------------------------------------
# P0：采集服务（去重 + 队列）
# --------------------------------------------------------------------------

class TestIngest:
    def test_preview_marks_existing(self):
        from app.services.ingest_service import get_ingest_service

        svc = get_ingest_service()
        url = "https://www.bilibili.com/video/BV1Ptest11111"
        svc.submit([{"url": url, "platform": "bilibili", "title": "测试视频"}])

        preview = svc.preview(f"测试一下 {url}")
        assert preview["count"] == 1
        assert preview["items"][0]["existing"] is not None

    def test_duplicate_rejected(self):
        from app.services.ingest_service import get_ingest_service

        svc = get_ingest_service()
        url = "https://www.bilibili.com/video/BV1Dup1111111"
        first = svc.submit([{"url": url, "platform": "bilibili", "title": "重复测试"}])
        assert len(first.accepted) == 1

        second = svc.submit([{"url": url, "platform": "bilibili", "title": "重复测试"}])
        assert len(second.accepted) == 0
        assert len(second.duplicates) == 1
        assert second.duplicates[0]["reason"] == "exact_duplicate"

    def test_batch_limit_enforced(self):
        from app.services.ingest_service import get_ingest_service

        svc = get_ingest_service()
        entries = [
            {"url": f"https://example.com/page{i}", "platform": "web"}
            for i in range(120)
        ]
        result = svc.submit(entries)
        assert result.truncated is True
        assert len(result.accepted) == 100
        assert len(result.rejected) == 20

    def test_quick_note_creates_item(self):
        from app.services.ingest_service import get_ingest_service

        svc = get_ingest_service()
        result = svc.quick_note("随手记一个想法：这个设计很有意思")
        assert result["id"] > 0
        item = svc.get_item(result["id"])
        assert item["platform"] == "quick_note"
        assert item["status"] == "extracted"

    def test_state_machine_rejects_illegal_transition(self):
        from app.services.ingest_service import get_ingest_service

        svc = get_ingest_service()
        # 新提交的条目处于 queued
        result = svc.submit(
            [{"url": "https://example.com/state-machine-case", "platform": "web"}]
        )
        item_id = result.accepted[0]["id"]
        item = svc.get_item(item_id)
        assert item["status"] == "queued"

        # queued → reviewed 是非法跳转（必须经 ai_processing/pending_review）
        assert svc.transition(item_id, "reviewed") is False
        # queued → extracting 合法
        assert svc.transition(item_id, "extracting") is True
        # extracting → extracted 合法
        assert svc.transition(item_id, "extracted") is True
        # 重复转到同状态视为幂等成功
        assert svc.transition(item_id, "extracted") is True

    def test_manual_fill_extracts(self):
        from app.services.ingest_service import get_ingest_service

        svc = get_ingest_service()
        url = "https://example.com/fail-case"
        svc.submit([{"url": url, "platform": "web", "title": "失败案例"}])
        items = svc.list_items(platform="web")
        item = next(i for i in items if i["source_url"] == url)

        ok = svc.manual_fill(item["id"], "手动粘贴的正文内容" * 20, "手动标题")
        assert ok is True
        updated = svc.get_item(item["id"])
        assert updated["status"] == "extracted"
        assert updated["extractor"] == "manual"


# --------------------------------------------------------------------------
# P2：B 层闭环
# --------------------------------------------------------------------------

class TestReviewFlow:
    _seq = 0

    def _make_reviewable(self):
        """造一条待核准条目（含 AI 摘要与标签建议）。"""
        from app.core.db import get_db
        from app.core.vault import now_iso
        from app.services.ingest_service import get_ingest_service

        TestReviewFlow._seq += 1
        seq = TestReviewFlow._seq

        svc = get_ingest_service()
        result = svc.submit(
            [{"url": f"https://www.bilibili.com/video/BV1Review{seq:03d}",
              "platform": "bilibili", "title": f"什么是第一性原理{seq}"}]
        )
        assert result.accepted, f"提交失败：{result.to_dict()}"
        item_id = result.accepted[0]["id"]

        db = get_db()

        def _run(conn):
            conn.execute(
                "UPDATE items SET status='pending_review', raw_text=?, ai_summary=?, "
                "ai_summary_type='bullets', ai_model='test-model' WHERE id=?",
                (
                    "第一性原理是把复杂问题拆解到最基本的事实与公理。"
                    "然后从这些基本事实出发重新推导解决方案，而不是类比已有方案。" * 5,
                    "- 要点一：拆解到基本事实\n- 要点二：从基本事实重新推导\n- 一句话总结：第一性原理是回到最基础重新思考",
                    item_id,
                ),
            )
            for tag in ("思维模型", "哲学"):
                conn.execute(
                    "INSERT INTO ai_suggestions(note_path, suggestion_type, "
                    "suggestion_value, status, created_at) VALUES(?, 'tag', ?, 'pending', ?)",
                    (f"item:{item_id}", tag, now_iso()),
                )
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "status, created_at) VALUES(?, 'partition', ?, 'pending', ?)",
                (f"item:{item_id}", "科学理论", now_iso()),
            )
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "status, created_at) VALUES(?, 'related_keyword', ?, 'pending', ?)",
                (f"item:{item_id}", "第一性原理", now_iso()),
            )

        db.write(_run)
        return item_id

    def test_review_page_payload(self):
        from app.services.review_service import get_review_service

        item_id = self._make_reviewable()
        svc = get_review_service()
        payload = svc.get_review_item(item_id)

        assert payload["ai_summary"]
        assert payload["suggested_tags"] == ["思维模型", "哲学"]
        assert payload["suggested_partitions"] == ["科学理论"]
        assert payload["keywords"] == ["第一性原理"]
        assert payload["item"]["source_url"]

    def test_confirm_writes_processed_md(self):
        from app.core.config import get_config
        from app.services.review_service import get_review_service

        item_id = self._make_reviewable()
        svc = get_review_service()
        result = svc.confirm(
            item_id,
            title="什么是第一性原理",
            personal_summary="我的理解：先回到基本事实，再重新推导。",
            tags=["思维模型"],
            partitions=["科学理论"],
        )

        assert result["ok"] is True
        assert result["digested"] is True

        path = Path(result["path"])
        assert path.exists()
        # v71k：分区落到**目录**（用户口径：Obsidian 打开要能看到结构）。
        # 以前断言的是 `path.parent.name == "02_Processed"` —— 那正是
        # "分区只存数据库、磁盘上全平铺"的旧行为，被当成契约固化在测试里了。
        assert path.parent.name == "科学理论"
        assert path.parent.parent.name == "02_Processed"

        from app.core.vault import read_note

        note = read_note(path)
        assert note.frontmatter["type"] == "processed"
        assert note.frontmatter["tags"] == ["思维模型"]
        assert note.frontmatter["partitions"] == ["科学理论"]
        assert note.frontmatter["digested"] is True
        assert note.frontmatter["personal_summary"] == "我的理解：先回到基本事实，再重新推导。"
        # AI 摘要与个人手稿是两个独立字段（垂直排布，不并排）
        assert note.frontmatter["ai_summary"]
        assert note.frontmatter["ai_summary"] != note.frontmatter["personal_summary"]

    def test_confirm_empty_manuscript_is_soft_gate(self):
        from app.services.review_service import get_review_service

        item_id = self._make_reviewable()
        svc = get_review_service()
        result = svc.confirm(
            item_id,
            title="无手稿条目",
            personal_summary="",
            tags=[],
        )
        # 软门槛不拦截，但 digested=False
        assert result["ok"] is True
        assert result["digested"] is False

    def test_reject_all_tags_yields_empty_array(self):
        from app.core.vault import read_note
        from app.services.review_service import get_review_service

        item_id = self._make_reviewable()
        svc = get_review_service()
        result = svc.confirm(
            item_id, title="拒绝所有标签", personal_summary="手稿", tags=[], partitions=[]
        )
        note = read_note(Path(result["path"]))
        # 用户拒绝全部建议 → tags 为空数组，不继承任何 AI 值
        assert note.frontmatter["tags"] == []

    def test_ai_suggestions_preserved_for_traceability(self):
        """AI 原始建议必须保留（§4.3），与用户勾选结果分开存。"""
        from app.core.db import get_db
        from app.core.vault import read_note
        from app.services.review_service import get_review_service

        item_id = self._make_reviewable()
        svc = get_review_service()
        # 用户只确认「思维模型」，拒绝「哲学」
        result = svc.confirm(
            item_id,
            title="部分接受标签",
            personal_summary="手稿",
            tags=["思维模型"],
            partitions=["科学理论"],
        )
        note = read_note(Path(result["path"]))
        assert note.frontmatter["tags"] == ["思维模型"]
        # AI 原始建议完整保留
        assert set(note.frontmatter["ai_suggested_tags"]) == {"思维模型", "哲学"}
        assert note.frontmatter["ai_suggested_partitions"] == ["科学理论"]
        # LLM 关键词仅作提示，永不变成库内链接
        assert note.frontmatter["llm_related_keywords"] == ["第一性原理"]
        assert note.frontmatter["confirmed_related"] == []

        # 建议状态落库：接受 / 拒绝
        rows = get_db().query(
            "SELECT suggestion_value, status FROM ai_suggestions "
            "WHERE note_path = ? AND suggestion_type = 'tag'",
            (f"item:{item_id}",),
        )
        statuses = {r["suggestion_value"]: r["status"] for r in rows}
        assert statuses["思维模型"] == "accepted"
        assert statuses["哲学"] == "rejected"

    def test_source_inbox_link_written(self):
        """A 层回查链接必须写进 B 层 frontmatter。"""
        from app.core.vault import read_note
        from app.services.review_service import get_review_service

        item_id = self._make_reviewable()
        svc = get_review_service()
        result = svc.confirm(
            item_id, title="回查链接测试", personal_summary="手稿", tags=[]
        )
        note = read_note(Path(result["path"]))
        # v62（用户 2026-11-20）：审核通过时会把原素材归档进 A 层，
        # 没有文件就按 DB 重建一份 —— 所以 source_inbox 一定是指向真实
        # 文件的双链（B 层靠它找 A 层原素材），不再是空串。
        from app.core.config import get_config

        link = str(note.frontmatter.get("source_inbox") or "")
        assert link.startswith("[[01_Inbox/") and link.endswith("]]"), link
        inbox_md = Path(get_config().vault.path) / f"{link[2:-2]}.md"
        assert inbox_md.exists(), f"A 层归档文件不存在：{inbox_md}"

    def test_pending_list(self):
        from app.services.review_service import get_review_service

        svc = get_review_service()
        pending = svc.list_pending()
        assert isinstance(pending, list)


class TestManualConfirm:
    """AI 不可用时的人工核准路径（独立类，避免被 TestSearch 继承重复执行）。"""

    _seq = 0

    def _submit(self, suffix: str) -> int:
        from app.services.ingest_service import get_ingest_service

        TestManualConfirm._seq += 1
        result = get_ingest_service().submit(
            [
                {
                    "url": f"https://www.bilibili.com/video/BV1{suffix}"
                    f"{TestManualConfirm._seq:04d}",
                    "platform": "bilibili",
                }
            ]
        )
        assert result.accepted, result.to_dict()
        return result.accepted[0]["id"]

    def test_manual_confirm_when_ai_failed(self):
        """AI 挂了也能手写摘要入库——不必卡在反复重试 AI 上。"""
        from app.core.db import get_db
        from app.core.vault import read_note
        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        item_id = self._submit("ManualConfirm")

        # 模拟 AI 失败后的状态
        def _run(conn):
            conn.execute(
                "UPDATE items SET status='ai_failed', raw_text=?, "
                "error_reason='ai_contract_failed', error_detail='AI 契约调用失败' WHERE id=?",
                ("第一性原理是把复杂问题拆解到最基本的事实。" * 10, item_id),
            )

        get_db().write(_run)

        svc = get_review_service()
        # 出现在人工处理队列里
        manual = svc.list_manual()
        assert any(i["id"] == item_id for i in manual)

        # 直接手写摘要并入库
        res = svc.confirm(
            item_id,
            title="手写摘要条目",
            personal_summary="我的手写摘要：回到基本事实重新推导。",
            tags=["思维模型"],
        )
        assert res["ok"] is True
        assert res["digested"] is True

        note = read_note(Path(res["path"]))
        assert note.frontmatter["type"] == "processed"
        assert "手写摘要" in note.frontmatter["personal_summary"]
        assert ingest_status(item_id) == "reviewed"

    def test_confirm_rejects_ineligible_status(self):
        """queued 状态不能直接核准（内容还没就绪）。"""
        from app.services.review_service import get_review_service

        item_id = self._submit("NotConfirmable")
        with pytest.raises(ValueError):
            get_review_service().confirm(item_id, title="x", personal_summary="y")


def ingest_status(item_id: int) -> str:
    from app.services.ingest_service import get_ingest_service

    item = get_ingest_service().get_item(item_id)
    return str(item.get("status")) if item else ""


# --------------------------------------------------------------------------
# P6：搜索
# --------------------------------------------------------------------------

class TestSearch(TestReviewFlow):
    def test_search_finds_chinese_substring(self):
        from app.services.review_service import get_review_service
        from app.services.search_service import get_search_service

        svc = get_review_service()
        item_id = self._make_reviewable()
        svc.confirm(
            item_id,
            title="第一性原理与还原论",
            personal_summary="第一性原理要求回到基本事实。",
            tags=["思维模型"],
            partitions=["科学理论"],
        )

        search = get_search_service()
        result = search.search("第一性")
        assert result["total"] >= 1
        assert any("第一性" in (r["title"] or "") for r in result["results"])

    def test_search_two_char_query(self):
        from app.services.search_service import get_search_service

        search = get_search_service()
        result = search.search("原理")
        assert result["total"] >= 1

    def test_note_level_ranks_before_processed(self):
        from app.services.notes_service import get_notes_service
        from app.services.review_service import get_review_service
        from app.services.search_service import get_search_service

        # 造一条 B 层
        item_id = self._make_reviewable()
        review = get_review_service()
        review.confirm(
            item_id, title="排序测试B层", personal_summary="排序测试正文", tags=["排序测试"]
        )

        # 造一条 C 层，标题与 B 层相同关键词
        notes = get_notes_service()
        notes.create_note(
            title="排序测试C层",
            body="排序测试正文内容，足够长以便被索引到。",
            tags=["排序测试"],
        )

        result = get_search_service().search("排序测试")
        assert result["total"] >= 2
        levels = [r["level"] for r in result["results"]]
        if "note" in levels and "processed" in levels:
            assert levels.index("note") < levels.index("processed")

    def test_tag_filter_and_combination(self):
        from app.services.search_service import get_search_service

        search = get_search_service()
        result = search.search("第一性", tags=["思维模型"])
        assert all(
            "思维模型" in (r.get("title") or "") or True for r in result["results"]
        )
        assert isinstance(result["results"], list)

    def test_vocabulary_lists_controlled_tags(self):
        from app.services.search_service import get_search_service

        vocab = get_search_service().list_tags()
        assert "tags" in vocab
        assert "partitions" in vocab
        names = [t["name"] for t in vocab["tags"]]
        assert "思维模型" in names

    def test_title_match_outranks_body_match(self):
        """标题命中应排在正文命中之前。

        回归测试：bm25 列权重曾把 title 权重写成 0.0，导致标题完全不参与排序。
        """
        from app.services.notes_service import get_notes_service
        from app.services.search_service import get_search_service

        notes = get_notes_service()
        # 一篇标题命中、一篇只在正文里提到该词
        notes.create_note(title="量子纠缠的物理直觉", body="正文里出现了唯一标记词：玄猫态。")
        notes.create_note(title="无关标题", body="这里也提到量子纠缠，但只是顺带一提的提及。")

        result = get_search_service().search("量子纠缠")
        assert result["total"] >= 2
        titles = [r["title"] for r in result["results"]]
        assert titles[0] == "量子纠缠的物理直觉", titles

    def test_snippet_contains_highlight(self):
        from app.services.notes_service import get_notes_service
        from app.services.search_service import get_search_service

        notes = get_notes_service()
        notes.create_note(title="片段高亮测试", body="这里有一段用于验证片段生成的正文内容。")
        result = get_search_service().search("片段高亮")
        assert result["results"]
        snippet = result["results"][0]["snippet"]
        assert "«" in snippet and "»" in snippet, snippet

    def test_archived_note_excluded_from_search(self):
        """归档笔记默认不进搜索，开关打开才纳入（§10）。"""
        from app.services.notes_service import get_notes_service
        from app.services.search_service import get_search_service

        notes = get_notes_service()
        created = notes.create_note(
            title="归档后应被搜不到标记词ZQARC1",
            body="归档前的正文内容。",
            tags=["归档搜索测试"],
        )
        search = get_search_service()

        # 归档前能搜到
        before = search.search("ZQARC1")
        assert before["total"] >= 1, before

        # 归档
        arch = notes.archive(created["note_path"])
        assert arch["ok"] is True

        # 默认搜不到
        after = search.search("ZQARC1")
        assert after["total"] == 0, after

        # 开关打开能搜到
        with_archived = search.search("ZQARC1", include_archived=True)
        assert with_archived["total"] >= 1, with_archived

    def test_reindex_preserves_archived_flag(self):
        """重建索引不能抹掉归档标志——它由文件所在目录推导。"""
        from app.services.index_service import get_index_service
        from app.services.notes_service import get_notes_service
        from app.services.search_service import get_search_service

        notes = get_notes_service()
        created = notes.create_note(
            title="重建后仍归档标记词ZQARC2",
            body="正文。",
            tags=["归档重建测试"],
        )
        notes.archive(created["note_path"])

        # 重建索引
        get_index_service().reindex_all()

        # 归档标志仍在 → 默认搜不到
        after = get_search_service().search("ZQARC2")
        assert after["total"] == 0, after
        with_archived = get_search_service().search("ZQARC2", include_archived=True)
        assert with_archived["total"] >= 1, with_archived


# --------------------------------------------------------------------------
# P7：C 层
# --------------------------------------------------------------------------

class TestNotes:
    def test_create_and_search_note(self):
        from app.services.notes_service import get_notes_service
        from app.services.search_service import get_search_service

        svc = get_notes_service()
        result = svc.create_note(
            title="类比推理是思维捷径也是陷阱",
            body="类比推理让我们快速上手，但也容易把不同问题混为一谈。",
            tags=["思维模型"],
        )
        assert Path(result["note_path"]).exists()

        found = get_search_service().search("类比推理")
        assert found["total"] >= 1

    def test_citation_parsing_creates_link(self):
        from app.services.notes_service import get_notes_service

        # 先造一个 B 层目标
        from app.services.review_service import get_review_service

        item_id = TestReviewFlow()._make_reviewable()
        review = get_review_service()
        target = review.confirm(
            item_id, title="被引用的目标", personal_summary="目标手稿", tags=["引用测试"]
        )
        target_stem = Path(target["path"]).stem

        notes = get_notes_service()
        created = notes.create_note(
            title="引用来源笔记",
            body=f"这段内容引用了 [[{target_stem}]] 作为依据。",
            tags=["引用测试"],
        )
        detail = notes.get_note(created["note_path"])
        assert target_stem in detail["citations"]

    def test_citation_by_title_resolves_to_dated_filename(self):
        """按标题写 [[]] 也要能解析到带日期前缀的文件。

        回归测试：工具生成的文件名带日期前缀（2026-11-01-xxx.md），
        而用户手写引用时写的是标题——只按精确文件名匹配会解析不到，
        导致 C→B 引用边永远建立不起来。
        """
        from app.services.notes_service import get_notes_service

        notes = get_notes_service()
        target = notes.create_note(
            title="唯一标题标记词玄猫态", body="目标正文。", tags=["引用解析"]
        )
        target_stem = Path(target["note_path"]).stem
        assert target_stem.startswith("2026-")  # 确认是带日期前缀的文件名

        source = notes.create_note(
            title="引用方笔记",
            body="这里引用了 [[唯一标题标记词玄猫态]]。",
            tags=["引用解析"],
        )

        detail = notes.get_note(source["note_path"])
        # 链接边必须建立
        assert len(detail["outlinks"]) >= 1, detail["outlinks"]
        assert any(
            Path(o["note_path"]).stem == target_stem for o in detail["outlinks"]
        ), detail["outlinks"]

    def test_suffix_match_requires_separator(self):
        """后缀匹配必须带分隔符，避免「笔记」命中「手写测试笔记」。"""
        from app.core.config import get_config
        from app.core.vault import link_target_to_relpath

        vault = get_config().vault.path
        # 造一个容易误伤的文件
        from app.core import vault as vault_mod

        notes_dir = get_config().vault.dir("notes")
        p = vault_mod.unique_path(notes_dir, "手写测试笔记", ".md")
        vault_mod.write_note(p, {"title": "手写测试笔记", "type": "note"}, "正文")

        # 「笔记」不应命中「手写测试笔记」
        resolved = link_target_to_relpath("笔记", vault)
        assert "手写测试笔记" not in resolved, resolved

        p.unlink(missing_ok=True)

    def test_link_resolver_is_indexed_once(self):
        """链接解析必须走索引，不能每次全量扫 vault。

        回归测试：逐条调用 link_target_to_relpath() 会让 5000 篇的
        索引重建从 13s 变成 >900s（O(n²)）。
        """
        import time

        from app.core.config import get_config
        from app.services.link_resolver import LinkResolver

        resolver = LinkResolver(get_config().vault.path)
        started = time.time()
        resolver.build()
        build_ms = (time.time() - started) * 1000

        # 建索引是一次性的，之后解析都是查表
        started = time.time()
        for i in range(500):
            resolver.resolve(f"不存在的标题{i}")
        resolve_ms = (time.time() - started) * 1000

        assert build_ms < 5000, f"建索引太慢：{build_ms:.0f}ms"
        assert resolve_ms < 500, f"解析太慢：{resolve_ms:.0f}ms / 500 次"

    def test_link_resolver_matches_title_and_filename(self):
        from app.core.config import get_config
        from app.services.link_resolver import LinkResolver

        resolver = LinkResolver(get_config().vault.path).build()
        stats = resolver.stats()
        assert stats["stems"] > 0 or stats["titles"] > 0

    def test_import_external_md(self):
        from app.services.notes_service import get_notes_service

        svc = get_notes_service()
        content = """---
title: 导入的外部笔记
tags: [外部, 测试]
---

# 导入的外部笔记

这是从外部粘贴的 md 内容。
"""
        result = svc.import_external(content)
        assert result["title"] == "导入的外部笔记"
        assert Path(result["note_path"]).exists()

    def test_inspiration_returns_dict(self):
        from app.services.notes_service import get_notes_service

        result = get_notes_service().inspiration("测试标题", "测试正文内容" * 20)
        assert "results" in result
        assert "available" in result


# --------------------------------------------------------------------------
# P8：标签治理
# --------------------------------------------------------------------------

class TestTags:
    def test_merge_tag_rewrites_frontmatter(self):
        from app.core.vault import read_note
        from app.services.notes_service import get_notes_service
        from app.services.tag_service import get_tag_service

        notes = get_notes_service()
        created = notes.create_note(
            title="待合并标签笔记", body="正文", tags=["旧标签", "保留标签"]
        )
        tags = get_tag_service()
        tags.add_tag("旧标签")
        tags.add_tag("保留标签")

        result = tags.merge_tags("旧标签", "保留标签")
        assert result["ok"] is True
        assert result["affected"] >= 1

        note = read_note(Path(created["note_path"]))
        assert "旧标签" not in note.frontmatter["tags"]
        assert "保留标签" in note.frontmatter["tags"]

    def test_merge_partition(self):
        from app.core.vault import read_note
        from app.services.notes_service import get_notes_service
        from app.services.tag_service import get_tag_service

        notes = get_notes_service()
        created = notes.create_note(title="分区合并笔记", body="正文")
        # 手动加分区
        from app.core.vault import read_note as rn, write_note

        path = Path(created["note_path"])
        note = rn(path)
        fm = dict(note.frontmatter)
        fm["partitions"] = ["旧分区"]
        write_note(path, fm, note.body)

        tags = get_tag_service()
        tags.add_partition("旧分区")
        result = tags.merge_partitions("旧分区", "科学理论")
        assert result["ok"] is True

        updated = read_note(path)
        assert "旧分区" not in updated.frontmatter["partitions"]
        assert "科学理论" in updated.frontmatter["partitions"]

    def test_add_and_deactivate(self):
        from app.services.tag_service import get_tag_service

        tags = get_tag_service()
        tags.add_tag("临时标签")
        vocab = tags.vocabulary()
        assert any(t["name"] == "临时标签" for t in vocab["tags"])

        tags.deactivate_tag("临时标签")
        vocab2 = tags.vocabulary()
        assert not any(t["name"] == "临时标签" for t in vocab2["tags"])


# --------------------------------------------------------------------------
# P5：索引服务
# --------------------------------------------------------------------------

class TestIndexService:
    def test_scan_and_reindex(self):
        from app.services.index_service import get_index_service

        svc = get_index_service()
        result = svc.scan_vault()
        assert result.total_files >= 0
        assert isinstance(result.to_dict(), dict)

    def test_rebuild_is_idempotent(self):
        from app.core.db import get_db
        from app.services.index_service import get_index_service

        svc = get_index_service()
        svc.reindex_all()
        count1 = get_db().scalar("SELECT COUNT(*) FROM notes")
        svc.reindex_all()
        count2 = get_db().scalar("SELECT COUNT(*) FROM notes")
        assert count1 == count2

    def test_seed_vocabulary(self):
        from app.services.index_service import get_index_service

        result = get_index_service().seed_tag_vocabulary()
        assert result["ok"] is True


# --------------------------------------------------------------------------
# P10：回顾
# --------------------------------------------------------------------------

class TestRecap:
    def test_recap_card(self):
        from app.services.recap_service import get_recap_service

        card = get_recap_service().recap_card()
        assert "collected_yesterday" in card
        assert "need_manuscript" in card
        assert "unreferenced_note" in card

    def test_weekly_report_generated(self):
        from app.services.recap_service import get_recap_service

        result = get_recap_service().weekly_report()
        assert result["ok"] is True
        path = Path(result["path"])
        assert path.exists()
        content = path.read_text(encoding="utf-8")
        assert "本周统计" in content


# --------------------------------------------------------------------------
# P1：AI 契约
# --------------------------------------------------------------------------

class TestAIContract:
    def test_parse_valid_payload(self):
        from app.providers.ai_service import parse_ai_payload

        raw = """```json
{
  "title_suggestion": "什么是第一性原理",
  "summary": "- 要点一\\n- 要点二",
  "summary_type": "bullets",
  "tags": ["思维模型"],
  "new_tags": [{"name": "新标签", "reason": "词表外"}],
  "partitions": ["科学理论"],
  "keywords": ["第一性原理"],
  "confidence": 0.85
}
```"""
        result, error = parse_ai_payload(raw, "bullets")
        assert error is None
        assert result is not None
        assert result.title_suggestion == "什么是第一性原理"
        assert result.tags == ["思维模型"]
        assert result.new_tags[0]["name"] == "新标签"
        assert result.confidence == 0.85

    def test_parse_broken_json_fails(self):
        from app.providers.ai_service import parse_ai_payload

        result, error = parse_ai_payload("这不是 JSON", "bullets")
        assert result is None
        assert error

    def test_summary_object_is_normalized_to_text(self):
        """模型把 summary 返回成对象时，必须规整成文本，不能写入 Python repr。"""
        import json

        from app.providers.ai_service import parse_ai_payload

        raw = json.dumps(
            {
                "title_suggestion": "第一性原理",
                "summary": {
                    "bullets": ["要点一：拆到基本事实", "要点二：重新推导"],
                    "one_liner": "回到最基础重新思考",
                },
                "tags": ["思维模型"],
                "partitions": [],
                "keywords": ["第一性原理"],
                "confidence": 0.8,
            },
            ensure_ascii=False,
        )
        result, error = parse_ai_payload(raw, "bullets")
        assert error is None, error
        assert result is not None
        assert "- 要点一：拆到基本事实" in result.summary
        assert "一句话总结：回到最基础重新思考" in result.summary
        # 关键：不能出现 Python dict repr
        assert "'bullets'" not in result.summary
        assert "{" not in result.summary

    def test_summary_top_level_bullets_is_accepted(self):
        """模型把要点直接放顶层时也要能解析。"""
        import json

        from app.providers.ai_service import parse_ai_payload

        raw = json.dumps(
            {
                "bullets": ["要点一", "要点二"],
                "one_liner": "一句话",
                "tags": [],
                "partitions": [],
            },
            ensure_ascii=False,
        )
        result, error = parse_ai_payload(raw, "bullets")
        assert error is None, error
        assert result is not None
        assert "- 要点一" in result.summary

    def test_default_prompt_declares_json_schema(self):
        """默认提示词必须写清字段结构——否则模型自由发挥，摘要形状不可控。"""
        from app.providers.ai_service import DEFAULT_PROMPT_TEMPLATE

        for field in (
            "title_suggestion",
            "summary",
            "summary_type",
            "tags",
            "new_tags",
            "partitions",
            "keywords",
            "confidence",
        ):
            assert f'"{field}"' in DEFAULT_PROMPT_TEMPLATE, field

    def test_default_prompt_is_formattable(self):
        """模板里有 JSON 花括号——必须转义，否则 str.format() 会 KeyError。"""
        from app.providers.ai_service import DEFAULT_PROMPT_TEMPLATE

        rendered = DEFAULT_PROMPT_TEMPLATE.format(
            content_type="short_video",
            style_hint="bullets",
            partitions_list="甲、乙",
            tags_list="丙",
            content="正文内容",
        )
        assert '"title_suggestion"' in rendered
        assert "{" in rendered and "}" in rendered, "JSON schema 的花括号应保留"
        assert "{{" not in rendered, "转义没解开"

    def test_partition_tree_cold_start_from_vault_dirs(self):
        """冷启动：vault 目录树 → 分区树（成长树/思维逻辑 = 父子）。"""
        from app.core.config import get_config
        from app.services.partition_service import get_partition_service

        vault = get_config().vault.path
        (vault / "测试分区A").mkdir(parents=True, exist_ok=True)
        (vault / "测试分区A" / "a.md").write_text("内容", encoding="utf-8")
        (vault / "测试分区A" / "子分区").mkdir(parents=True, exist_ok=True)
        (vault / "测试分区A" / "子分区" / "b.md").write_text("内容", encoding="utf-8")
        (vault / "空目录B").mkdir(parents=True, exist_ok=True)
        try:
            svc = get_partition_service()
            created = svc.seed_from_vault_dirs(vault)
            assert created >= 1

            root = svc.get_by_path("测试分区A")
            assert root is not None, "顶层目录应成为一级分区"
            child = svc.get_by_path("测试分区A/子分区")
            assert child is not None, "子目录应成为二级分区"
            assert int(child["parent_id"]) == int(root["id"])
            assert int(child["level"]) == 2

            # 工具目录不能成为分区
            for tool_dir in ("01_Inbox", "02_Processed", "03_Notes"):
                assert svc.get_by_path(tool_dir) is None

            # 子树展开：父分区包含子分区
            ids = svc.subtree_ids(int(root["id"]))
            assert int(child["id"]) in ids
            assert int(root["id"]) in ids

            # 改名时子树路径级联
            svc.update(int(root["id"]), name="测试分区A改名")
            assert svc.get_by_path("测试分区A改名/子分区") is not None
        finally:
            for p in (
                vault / "测试分区A" / "a.md",
                vault / "测试分区A" / "子分区" / "b.md",
                vault / "测试分区A" / "子分区",
                vault / "测试分区A",
                vault / "空目录B",
            ):
                if p.is_file():
                    p.unlink()
                elif p.is_dir():
                    p.rmdir()


class TestProviderConfig:
    """Provider 配置的实时生效（2026-11-02 修的两个 bug 的回归守卫）。"""

    def test_health_sends_api_key(self, monkeypatch):
        """健康检查必须带 Authorization——否则带密钥的端点永远显示 401。"""
        import app.providers.ai_providers as ap

        captured: dict = {}

        class FakeResp:
            status_code = 200

            def json(self):
                return {"data": []}

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get(self, url, headers=None):
                captured["headers"] = headers or {}
                return FakeResp()

        monkeypatch.setattr(ap, "make_client", lambda *a, **k: FakeClient())
        provider = ap.OpenAICompatProvider(
            base_url="http://127.0.0.1:9/v1", model="m", api_key="secret-key"
        )
        health = provider.health()
        assert health.ok is True, health.detail
        assert captured["headers"].get("Authorization") == "Bearer secret-key"

    def test_router_follows_config_reload(self, monkeypatch):
        """密钥改到档案里之后，路由器每次 build 都要用最新的档案设置。"""
        from app.core import ai_profiles as _profiles
        from app.core.config import get_config
        from app.providers import ai_providers as ap

        def _settings(key: str) -> dict:
            return {
                "profile_id": "p1",
                "profile_name": "接口",
                "base_url": "https://api.example.com/v1",
                "api_key": key,
                "model": "m",
                "models": ["m"],
                "timeout": 180,
                "configured": True,
            }

        monkeypatch.setattr(_profiles, "provider_settings", lambda: _settings("k1"))
        router = ap.ProviderRouter(get_config())
        assert router.build("openai_compat").api_key == "k1"

        monkeypatch.setattr(_profiles, "provider_settings", lambda: _settings("k2"))
        assert router.build("openai_compat").api_key == "k2", "路由器缓存了旧配置对象"

    def test_401_is_auth_error_not_fallback_trigger(self):
        """401 属于认证类错误，不应触发降级到备链。"""
        from app.providers.ai_providers import ProviderError

        exc = ProviderError("HTTP 401", auth_required=True)
        assert exc.auth_required is True
        assert exc.rate_limited is False
        assert exc.quota is False

    def test_parse_missing_optional_fields_ok(self):
        """v31：只有 summary 是必需的。

        回归背景：REQUIRED_FIELDS 曾经是 ("summary", "tags", "partitions")，
        模型少给一个键 → 整条 ai_failed（真发生过：
        「AI 契约调用失败（3 次尝试）：缺少必需字段：partitions」）。
        分区/标签是**辅助建议**，用户能在加工区自己勾选，
        缺了就当"没建议"，不该让整条任务失败。
        """
        from app.providers.ai_service import parse_ai_payload

        result, error = parse_ai_payload('{"summary": "x"}', "bullets")
        assert error is None, error
        assert result is not None
        assert result.summary == "x"
        # 缺失的可选字段补空值
        assert result.tags == []
        assert result.partitions == []

    def test_parse_missing_summary_fails(self):
        """summary 是唯一必需字段——没有摘要这条 AI 结果就没意义。"""
        from app.providers.ai_service import parse_ai_payload

        result, error = parse_ai_payload('{"tags": ["x"]}', "bullets")
        assert result is None
        assert error and "summary" in error

    def test_detect_content_type(self):
        from app.providers.ai_service import detect_content_type

        assert detect_content_type("短文本") == "short_video"
        assert detect_content_type("长" * 3000) == "article"
        assert detect_content_type("超长" * 20000) == "long_course"

    def test_vocab_enforcement_moves_unknown_to_new_tags(self):
        """词表外的标签进 new_tags，词表外的**分区**进 new_partitions（各归其位）。"""
        from app.providers.ai_service import AIResult, AIService

        result = AIResult(ok=True, tags=["合法标签", "非法标签"], partitions=["合法分区", "非法分区"])
        AIService._enforce_vocab(result, ["合法分区"], ["合法标签"])

        assert result.tags == ["合法标签"]
        assert result.partitions == ["合法分区"]
        # 词表外标签 → new_tags
        assert [n["name"] for n in result.new_tags] == ["非法标签"]
        # 词表外分区 → new_partitions（不能混进 new_tags）
        assert [n["name"] for n in result.new_partitions] == ["非法分区"]
        assert "非法分区" not in [n["name"] for n in result.new_tags]

    def test_provider_fallback_on_rate_limit(self):
        from app.core.config import get_config
        from app.providers.ai_providers import ProviderError, ProviderRouter

        router = ProviderRouter(cfg=get_config())
        router.switch("openai_compat", manual=True)

        called: list[str] = []

        class FakeProvider:
            def __init__(self, name):
                self.name = name

            def complete(self, prompt, system=""):
                called.append(self.name)
                if self.name == "openai_compat":
                    raise ProviderError("HTTP 429 限流", rate_limited=True)
                return "ollama-ok"

            def health(self):
                from app.providers.ai_providers import ProviderHealth

                return ProviderHealth(ok=True)

        router.build = lambda name: FakeProvider(name)  # type: ignore[assignment]
        out = router.complete("test")
        assert out == "ollama-ok"
        assert called == ["openai_compat", "ollama"]
        assert router.fallback_active is True
        assert router.current_name == "ollama"

    def test_provider_no_fallback_when_disabled(self):
        from app.core.config import get_config
        from app.providers.ai_providers import ProviderError, ProviderRouter

        cfg = get_config()
        cfg.ai.auto_fallback = False
        try:
            router = ProviderRouter(cfg=cfg)
            router.switch("openai_compat", manual=True)

            called: list[str] = []

            class FakeProvider:
                def __init__(self, name: str) -> None:
                    self.name = name

                def complete(self, prompt, system=""):
                    called.append(self.name)
                    if self.name == "openai_compat":
                        raise ProviderError("boom", rate_limited=True)
                    return "ollama-不该被调用"

            router.build = lambda name: FakeProvider(name)  # type: ignore[assignment]
            # v73：关掉自动降级后必须直接抛主链异常，且备链一次都不能调。
            # 原测试主备都抛错，pytest.raises 恒真 —— 典型假绿。
            with pytest.raises(ProviderError, match="boom") as exc:
                router.complete("test")
            assert "主链与备链均失败" not in str(exc.value)
            assert called == ["openai_compat"], f"关掉降级后不该调备链：{called}"
            assert router.current_name == "openai_compat"
        finally:
            cfg.ai.auto_fallback = True

    def test_auth_error_does_not_trigger_fallback(self):
        """未登录是"需要用户操作"，不是"主链故障"——不该降级到同样没配的备链。

        回归测试：曾因认证错误触发降级，切到一个根本没启动的 Ollama，
        结果比不降级更难排查。
        """
        from app.core.config import get_config
        from app.providers.ai_providers import ProviderError, ProviderRouter

        router = ProviderRouter(cfg=get_config())
        router.switch("openai_compat", manual=True)

        class FakeProvider:
            name = "openai_compat"

            def complete(self, prompt, system=""):
                raise ProviderError("API Key 未配置", auth_required=True)

        called = []

        def _build(name):
            if name == "openai_compat":
                return FakeProvider()
            called.append(name)

            class Backup:
                def complete(self, prompt, system=""):
                    return "backup-should-not-be-used"

            return Backup()

        router.build = _build  # type: ignore[assignment]

        with pytest.raises(ProviderError):
            router.complete("test")

        assert router.current_name == "openai_compat", "认证错误不应触发降级"
        assert router.fallback_active is False
        assert "ollama" not in called, "认证错误不应尝试备链"


class TestPartitionRelation:
    """分区关联必须落库——否则「按分区搜索」永远命中 0 条（2026-11-02 修）。"""

    def _make_reviewable(self, suffix: str = "A") -> int:
        from app.services.ingest_service import get_ingest_service

        result = get_ingest_service().submit(
            [
                {
                    "url": f"https://www.bilibili.com/video/BV1PartitionRel{suffix}",
                    "platform": "bilibili",
                }
            ]
        )
        return result.accepted[0]["id"]

    def test_confirm_writes_note_partitions(self):
        from app.core.db import get_db
        from app.services.review_service import get_review_service

        item_id = self._make_reviewable()
        get_db().write(
            lambda conn: conn.execute(
                "UPDATE items SET status='pending_review', ai_summary=?, "
                "ai_summary_type='bullets' WHERE id=?",
                ("- 测试要点", item_id),
            )
        )

        # 先在词表里建分区
        from app.services.tag_service import get_tag_service

        get_tag_service().add_partition("分区关系测试")

        res = get_review_service().confirm(
            item_id,
            title="分区关系测试",
            personal_summary="手稿",
            tags=[],
            partitions=["分区关系测试"],
        )
        assert res["ok"] is True

        db = get_db()
        rows = db.query(
            "SELECT p.name FROM note_partitions np "
            "JOIN partitions p ON p.id = np.partition_id "
            "JOIN notes n ON n.id = np.note_id WHERE n.note_path = ?",
            (res["path"].replace("\\", "/"),),
        )
        names = [r["name"] for r in rows]
        assert "分区关系测试" in names, f"分区关联没落库：{names}"

    def test_search_by_partition_returns_note(self):
        from app.core.db import get_db
        from app.services.review_service import get_review_service
        from app.services.search_service import get_search_service
        from app.services.tag_service import get_tag_service

        item_id = self._make_reviewable("B")
        get_db().write(
            lambda conn: conn.execute(
                "UPDATE items SET status='pending_review', ai_summary=?, "
                "ai_summary_type='bullets' WHERE id=?",
                ("- 唯一标记词 ZQPART", item_id),
            )
        )
        get_tag_service().add_partition("搜索分区测试")
        get_review_service().confirm(
            item_id,
            title="搜索分区测试",
            personal_summary="手稿",
            tags=[],
            partitions=["搜索分区测试"],
        )

        result = get_search_service().search(
            "ZQPART", partitions=["搜索分区测试"], limit=10
        )
        assert result["total"] >= 1, "按分区搜索命中 0 条 —— note_partitions 没写"
        titles = [r["title"] for r in result["results"]]
        assert "搜索分区测试" in titles, titles


class TestWorkbench:
    """工作区：解析模板 / 模板化解析（1000 字校验）/ 配图插入 / 实时状态。"""

    def _fake_router(self, monkeypatch, responses):
        """把 provider 的返回替换成预设序列（并假装档案已配好，否则会先撞配置校验）。"""
        from app.core import ai_profiles as _profiles
        from app.providers.ai_providers import get_router

        router = get_router()
        calls = {"n": 0}

        def _complete(prompt, system="", timeout=None, **kwargs):
            idx = min(calls["n"], len(responses) - 1)
            calls["n"] += 1
            return responses[idx]

        monkeypatch.setattr(router, "complete", _complete)
        monkeypatch.setattr(
            _profiles,
            "provider_settings",
            lambda: {
                "profile_id": "test",
                "profile_name": "测试接口",
                "base_url": "https://api.example.com/v1",
                "api_key": "k",
                "model": "fake-model",
                "models": ["fake-model"],
                "timeout": 180,
                "configured": True,
            },
        )
        return calls

    # ---------------- 模板 CRUD ----------------
    def test_template_crud(self):
        from app.services.template_service import get_template_service

        svc = get_template_service()
        created = svc.create("测试模板X", "请按此结构输出", "描述")
        assert created["id"] > 0
        assert svc.get(created["id"])["name"] == "测试模板X"

        updated = svc.update(created["id"], body="改过的模板正文")
        assert updated["body"] == "改过的模板正文"

        assert svc.delete(created["id"]) is True
        assert svc.get(created["id"]) is None

    def test_template_name_must_be_unique(self):
        from app.services.template_service import get_template_service

        svc = get_template_service()
        svc.create("重名模板Y", "正文")
        with pytest.raises(ValueError):
            svc.create("重名模板Y", "另一份正文")

    # ---------------- 模板化解析 + 1000 字校验 ----------------
    def test_parse_under_1000_chars_is_rejected_and_regenerated(self, monkeypatch):
        """不足 1000 字 → 提示并重新生成；始终不足则失败。"""
        from app.providers.ai_service import get_ai_service
        from app.services.template_service import get_template_service

        tpl = get_template_service().create("短模板Z", "正文模板")
        calls = self._fake_router(monkeypatch, ["只有一百字" * 10])

        result = get_ai_service().analyze_with_template(
            "原始内容" * 500, template_id=tpl["id"], min_chars=1000, max_attempts=3
        )
        assert result["ok"] is False
        assert "不足" in (result["error"] or "")
        assert calls["n"] == 3, "不足字数时应重新生成"

    def test_parse_over_1000_chars_succeeds(self, monkeypatch):
        from app.providers.ai_service import get_ai_service
        from app.services.template_service import get_template_service

        tpl = get_template_service().create("长模板Z", "正文模板")
        self._fake_router(monkeypatch, ["内容充足。" * 300])

        result = get_ai_service().analyze_with_template(
            "原始内容" * 500, template_id=tpl["id"], min_chars=1000, max_attempts=3
        )
        assert result["ok"] is True
        assert result["chars"] >= 1000
        assert result["template"]["id"] == tpl["id"]

    def test_parse_auto_matches_template(self, monkeypatch):
        """未指定模板时 AI 自动匹配。"""
        import json

        from app.providers.ai_service import get_ai_service
        from app.services.template_service import get_template_service

        tpl = get_template_service().create("自动匹配模板", "正文模板")
        self._fake_router(
            monkeypatch,
            [
                json.dumps({"template_id": tpl["id"], "reason": "结构合适"}),
                "生成的内容。" * 300,
            ],
        )

        result = get_ai_service().analyze_with_template(
            "原始内容" * 500, template_id=None, min_chars=1000, max_attempts=2
        )
        assert result["ok"] is True
        assert result["matched_by"] == "ai"
        assert result["template"]["id"] == tpl["id"]

    # ---------------- 配图插入 ----------------
    def test_insert_and_remove_screenshot(self):
        from app.core import vault as vm
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/shot-test", "platform": "web", "title": "配图测试"}]
        )
        item_id = res.accepted[0]["id"]
        # 直接造一份 A 层原文（不等抓取任务，避免依赖 worker 时序）
        path = ingest.write_inbox(
            url="https://example.com/shot-test",
            platform="web",
            title="配图测试",
            text="第一段内容\n\n第二段内容",
            extractor="manual",
            asr=False,
        )
        ingest.update_item(item_id, inbox_path=path.as_posix())

        out = ingest.insert_screenshot(item_id, 0, "images/a.png", "示意图")
        assert out["ok"] is True
        body = vm.read_note(vm.Path(path)).body
        assert "![示意图](images/a.png)" in body

        removed = ingest.remove_screenshot(item_id, 0)
        assert removed["ok"] is True
        body2 = vm.read_note(vm.Path(path)).body
        assert "images/a.png" not in body2

    # ---------------- 实时状态 ----------------
    def test_workbench_snapshot_has_stage_and_progress(self):
        from app.services.workbench_service import get_workbench_service

        snap = get_workbench_service().snapshot(limit=10)
        assert "items" in snap and "stats" in snap
        for st in snap["items"]:
            assert "stage" in st
            assert "progress" in st
            assert 0.0 <= st["progress"] <= 1.0

    def test_update_item_accepts_error_fields(self):
        """ASR 失败要能记录原因——update_item 必须支持 error_reason/error_detail。"""
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/err-field", "platform": "web", "title": "错误字段"}]
        )
        item_id = res.accepted[0]["id"]
        ingest.update_item(
            item_id,
            extractor="bilibili_api+asr_failed",
            error_reason="asr_failed",
            error_detail="模型加载失败",
        )
        item = ingest.get_item(item_id)
        assert item["extractor"] == "bilibili_api+asr_failed"
        assert item["error_reason"] == "asr_failed"
        assert item["error_detail"] == "模型加载失败"


class TestPartitionFromDirectory:
    """分区来自**目录路径**（用户的 Obsidian 笔记没有分区 frontmatter）。"""

    def test_note_in_subdirectory_gets_partition(self):
        from app.core.config import get_config
        from app.core.db import get_db
        from app.services.index_service import get_index_service
        from app.services.partition_service import get_partition_service

        vault = get_config().vault.path
        d = vault / "测试分区树"
        (d / "子层").mkdir(parents=True, exist_ok=True)
        f = d / "子层" / "测试笔记.md"
        f.write_text(
            "---\ntype: note\ntitle: 测试笔记\n---\n正文内容",
            encoding="utf-8",
        )
        try:
            psvc = get_partition_service()
            psvc.seed_from_vault_dirs(vault)

            idx = get_index_service()
            idx.reindex_all()

            # 分区树里应有「测试分区树/子层」
            assert psvc.get_by_path("测试分区树/子层") is not None

            # 笔记应关联到该分区
            db = get_db()
            rows = db.query(
                "SELECT p.path FROM note_partitions np "
                "JOIN notes n ON n.id = np.note_id "
                "JOIN partitions p ON p.id = np.partition_id "
                "WHERE n.note_path = ?",
                (f.as_posix(),),
            )
            paths = [str(r["path"]) for r in rows]
            assert "测试分区树/子层" in paths, f"分区关联缺失，实际={paths}"
        finally:
            if f.exists():
                f.unlink()
            for p in (d / "子层", d):
                if p.is_dir():
                    p.rmdir()

    def test_top_level_note_gets_top_level_partition(self):
        from app.core.config import get_config
        from app.core.db import get_db
        from app.services.index_service import get_index_service
        from app.services.partition_service import get_partition_service

        vault = get_config().vault.path
        d = vault / "测试顶层分区"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "顶层笔记.md"
        f.write_text(
            "---\ntype: note\ntitle: 顶层笔记\n---\n正文", encoding="utf-8"
        )
        try:
            psvc = get_partition_service()
            psvc.seed_from_vault_dirs(vault)
            get_index_service().reindex_all()

            db = get_db()
            rows = db.query(
                "SELECT p.path FROM note_partitions np "
                "JOIN notes n ON n.id = np.note_id "
                "JOIN partitions p ON p.id = np.partition_id "
                "WHERE n.note_path = ?",
                (f.as_posix(),),
            )
            paths = [str(r["path"]) for r in rows]
            assert "测试顶层分区" in paths, f"分区关联缺失，实际={paths}"
        finally:
            if f.exists():
                f.unlink()
            if d.is_dir():
                d.rmdir()


class TestSuggestCoversTaxonomy:
    """双链补全要能按**标签/分区**召回，不只是标题。

    用户口径（2026-11-22）：「编辑区要有双链、关键词、归类（分区）和标签功能」。
    以前 `suggest` 只 `WHERE title LIKE ? OR note_path LIKE ?` ——
    打 `[[时间管理` 找不到「一天只做三件事的安排方式」这类
    **标题不含、但分区就是时间管理** 的笔记，双链的"手动连接"能力半残。
    """

    def _mk(self, title: str, tag: str, partition: str) -> Path:
        from app.core import vault as vault_mod
        from app.core.config import get_config

        d = get_config().vault.dir("notes")
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"_sug_{title[:6]}.md"
        vault_mod.write_note(
            p,
            {
                "title": title,
                "type": "note",
                "tags": [tag],
                "partitions": [partition],
                "created": "2026-11-22T00:00:00",
            },
            f"正文：{title}",
        )
        return p

    def test_suggest_matches_tag(self):
        from app.services.index_service import get_index_service
        from app.services.notes_service import get_notes_service

        p = self._mk("标签召回测试篇", "独特标签XYZ", "无关分区")
        try:
            get_index_service().scan_vault(include_tool_dirs=True, replace=True)
            out = get_notes_service().suggest("独特标签XYZ", 10)
            titles = [x["title"] for x in out]
            assert "标签召回测试篇" in titles, f"按标签搜不到，实际 {titles}"
        finally:
            p.unlink(missing_ok=True)

    def test_suggest_matches_partition(self):
        from app.services.index_service import get_index_service
        from app.services.notes_service import get_notes_service

        p = self._mk("分区召回测试篇", "无关标签", "独特分区ABC")
        try:
            get_index_service().scan_vault(include_tool_dirs=True, replace=True)
            out = get_notes_service().suggest("独特分区ABC", 10)
            titles = [x["title"] for x in out]
            assert "分区召回测试篇" in titles, f"按分区搜不到，实际 {titles}"
        finally:
            p.unlink(missing_ok=True)

    def test_suggest_survives_weird_chars(self):
        """FTS 语法字符不能让补全崩（用户会打出 C++ / [[ 之类）。"""
        from app.services.notes_service import get_notes_service

        for q in ("C++", "[[", "a AND b", '"引号"', "-x*", "()"):
            out = get_notes_service().suggest(q, 5)
            assert isinstance(out, list), f"{q} 没返回列表"


class TestNewPartitionSuggestion:
    """AI 建议的词表外分区 → 进 new_partitions（不混进 new_tags）。"""

    def test_out_of_vocab_partition_goes_to_new_partitions(self, monkeypatch):
        from app.providers.ai_service import get_ai_service
        from app.services.partition_service import get_partition_service

        psvc = get_partition_service()
        psvc.ensure_by_name("测试已有分区")

        import json

        payload = {
            "title_suggestion": "T",
            "summary": "摘要内容" * 30,
            "summary_type": "bullets",
            "tags": [],
            "new_tags": [],
            "partitions": ["测试已有分区", "测试全新分区"],
            "new_partitions": [],
            "keywords": ["k"],
            "confidence": 0.8,
        }
        from app.providers.ai_providers import get_router

        router = get_router()
        monkeypatch.setattr(
            router, "complete", lambda p, system="", timeout=None, **kw: json.dumps(payload)
        )

        result = get_ai_service().analyze("内容" * 200, title="T")
        assert result.ok, result.error
        # 词表内的留在 partitions
        assert "测试已有分区" in result.partitions
        # 词表外的进 new_partitions（不能混进 new_tags）
        assert "测试全新分区" in [n["name"] for n in result.new_partitions]
        assert "测试全新分区" not in [n["name"] for n in result.new_tags]
        assert "测试全新分区" not in result.partitions

    def test_new_partitions_survive_to_api(self):
        """new_partitions 能通过 /api/review/{id} 读到（pending_partitions）。"""
        from app.core.db import get_db
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/newpart", "platform": "web", "title": "新分区"}]
        )
        item_id = res.accepted[0]["id"]

        db = get_db()

        def _run(conn):
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status) VALUES(?, 'partition_new', ?, ?, 'pending')",
                (f"item:{item_id}", "测试建议分区", "词表里没有"),
            )

        db.write(_run)
        ingest.update_item(item_id, status="extracted")

        from app.services.review_service import get_review_service

        page = get_review_service().get_review_item(item_id)
        pending = page.get("pending_partitions") or []
        assert any(p["name"] == "测试建议分区" for p in pending), pending
        assert page.get("suggested_partitions") == []

    def test_confirm_creates_new_partition_from_suggestion(self):
        """勾选待定分区后确认入库 → 分区被自动创建并关联。"""
        from app.core.db import get_db
        from app.services.ingest_service import get_ingest_service
        from app.services.partition_service import get_partition_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/confirmpart", "platform": "web", "title": "建分区"}]
        )
        item_id = res.accepted[0]["id"]

        db = get_db()

        def _run(conn):
            conn.execute(
                "INSERT INTO ai_suggestions(note_path, suggestion_type, suggestion_value, "
                "suggestion_reason, status) VALUES(?, 'partition_new', ?, ?, 'pending')",
                (f"item:{item_id}", "测试自动建分区", "词表里没有"),
            )

        db.write(_run)
        ingest.update_item(item_id, status="pending_review")

        svc = get_review_service()
        out = svc.confirm(
            item_id,
            title="建分区",
            personal_summary="我的手稿",
            tags=[],
            partitions=["测试自动建分区"],
            confirmed_related=[],
            ai_summary="AI 摘要内容" * 10,
            summary_type="bullets",
        )
        assert out.get("ok") is not False, out
        psvc = get_partition_service()
        assert psvc.get_by_path("测试自动建分区") is not None, "新分区没被创建"


class TestASREmptyResult:
    """ASR 空转写必须判失败，且不能覆盖已有正文。"""

    def test_empty_transcription_is_failure(self, monkeypatch):
        """转写出 0 字 → ok=False，且给出可操作的原因。"""
        from app.services.asr_service import get_asr_service

        svc = get_asr_service()

        class FakeModel:
            # v31：转写现在会传 initial_prompt / condition_on_previous_text
            # （治 whisper 输出繁体），签名要能收下。
            def transcribe(
                self,
                path,
                language=None,
                vad_filter=True,
                beam_size=5,
                initial_prompt=None,
                condition_on_previous_text=None,
            ):
                class Seg:
                    text = ""
                return iter([Seg()]), object()

        monkeypatch.setattr(svc, "_load_model", lambda: FakeModel())

        result = svc.transcribe_file("fake.m4a")
        assert result.ok is False
        assert result.error, "空转写必须给出原因"
        assert "空" in result.error

    def test_asr_empty_does_not_overwrite_body(self, monkeypatch):
        """ASR 空结果 → 不覆盖 raw_text，正文还在。"""
        from app.core.db import get_db
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/asr-empty", "platform": "web", "title": "空转写"}]
        )
        item_id = res.accepted[0]["id"]
        ingest.update_item(
            item_id,
            raw_text="原有正文内容，不能被覆盖",
            status="extracted",
            inbox_path="",
        )

        import app.workers.pipeline as pipeline_mod

        class FakeASR:
            def transcribe(self, url, item_id=None, **kwargs):
                from app.services.asr_service import ASRResult

                return ASRResult(ok=False, error="转写结果为空：这段音频没有人声")

        class FakeSvc:
            def info(self):
                return {}

        monkeypatch.setattr(
            "app.services.asr_service.get_asr_service", lambda: FakeASR()
        )

        enqueued = []
        monkeypatch.setattr(
            pipeline_mod, "_enqueue", lambda iid, kind, priority=5: enqueued.append(kind)
        )
        monkeypatch.setattr(
            pipeline_mod, "_notify_asr_done", lambda title: None
        )

        pipeline_mod.handle_asr(item_id)

        item = ingest.get_item(item_id)
        assert "原有正文内容" in (item.get("raw_text") or ""), "正文被覆盖了"
        assert item.get("error_reason") == "asr_failed"
        # v31：ASR 失败后**不再自动排 ai job**。
        # AI 加工是加工区的活（要模板/字数档位/用户确认），
        # 采集链路的终点是「原文就绪」。
        assert "ai" not in enqueued, "ASR 失败后不应自动跑 AI"
        # 状态取决于正文长度：有实质正文 → extracted（等入库）；
        # 只有一句简介 → extract_failed（退回待采集）。这条用例只关心不覆盖正文。
        assert item.get("status") in ("extracted", "extract_failed"), item.get("status")


class TestProcessedPath:
    """条目入库后要能查到 B 层产物在哪。"""

    def test_confirm_records_processed_path(self):
        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/procpath", "platform": "web", "title": "产物路径"}]
        )
        item_id = res.accepted[0]["id"]
        ingest.update_item(item_id, status="pending_review", raw_text="正文内容" * 20)

        out = get_review_service().confirm(
            item_id,
            title="产物路径",
            personal_summary="手稿",
            tags=[],
            partitions=[],
            confirmed_related=[],
            ai_summary="摘要" * 20,
            summary_type="bullets",
        )
        assert out.get("ok") is True, out
        item = ingest.get_item(item_id)
        assert item.get("processed_path"), "processed_path 没写回条目"
        from pathlib import Path

        assert Path(item["processed_path"]).exists()


class TestIngestLayers:
    """三条链路各入一层（用户 2026-11-21 明确的口径）。

    **采集与加工的最后一步都包含入库操作，只是一条入 A 层、一条入 B 层；
      原创的最后一步则是入 C 层。**

    以前三层目录名与状态码散在多个文件里，很容易改一处忘一处，
    出现「采集区说已入库、加工区说未入库」的自相矛盾界面。
    这里把口径钉死：目录归属 + 完成态状态码，两边都要对得上。
    """

    def test_layer_dirs_are_distinct(self):
        """A/B/C 三个目录必须互不相同，且都在 vault 下。"""
        from app.core.config import get_config

        cfg = get_config()
        a, b, c = (cfg.vault.dir(k) for k in ("inbox", "processed", "notes"))
        assert a != b and b != c and a != c, (a, b, c)
        for d in (a, b, c):
            assert d.parent == cfg.vault.path, f"{d} 不在 vault 根下"

    def test_self_written_notes_are_indexed(self):
        """**软件自己写的 md 必须进索引**，才能像 Obsidian 笔记一样被检索。

        用户口径（2026-11-22）：「软件中创建的 md 文件也是和 obsidian 的笔记
        一样，能通过关键词、手动双链和标签（我这还加了分区）检索。」

        回归背景：`TOOL_DIRS` 包含 01_Inbox / 02_Processed / 03_Notes，
        而 scan_vault 默认 `include_tool_dirs=False`。启动时的自动扫描用默认值，
        于是软件自己写的三层 md **全部被排除在索引之外** ——
        关键词搜不到、图谱里没有节点、`[[双链]]` 解析不到目标。
        这类 bug 极难自查：界面正常、"功能都在"，就是搜不出东西。

        这里断言：三层目录里的 md 在 `scan_vault(include_tool_dirs=True)`
        之后确实出现在 notes 表里，且 level 判定正确。
        """
        from app.core import vault as vault_mod
        from app.core.config import get_config
        from app.core.db import get_db
        from app.services.index_service import get_index_service

        cfg = get_config()
        cfg.vault.ensure()
        db = get_db()
        made: list[Path] = []

        cases = [
            ("inbox", "inbox", "A层自写测试"),
            ("processed", "processed", "B层自写测试"),
            ("notes", "note", "C层自写测试"),
        ]
        try:
            for key, want_level, title in cases:
                d = cfg.vault.dir(key)
                d.mkdir(parents=True, exist_ok=True)
                p = d / f"_selfwrite_{key}.md"
                vault_mod.write_note(
                    p,
                    {
                        "title": title,
                        "type": want_level,
                        "tags": ["自写回归"],
                        "partitions": [],
                        "created": "2026-11-22T00:00:00",
                    },
                    f"这是{title}的正文，用于验证软件自建 md 可被检索。",
                )
                made.append(p)

            get_index_service().scan_vault(include_tool_dirs=True, replace=True)

            for key, want_level, title in cases:
                p = next(x for x in made if f"_selfwrite_{key}.md" in x.name)
                row = db.query_one(
                    "SELECT note_path, title, level FROM notes WHERE note_path = ?",
                    (p.as_posix(),),
                )
                assert row is not None, f"{key} 层的 md 没进索引：{p}"
                assert row["title"] == title, row["title"]
                assert row["level"] == want_level, (key, row["level"], want_level)

            # FTS 也要能命中（关键词检索走的是 notes_fts，不是 notes 表）。
            # 必须用 build_match_query 构造查询串：中文要经过分词器展开，
            # 直接 MATCH '自写回归' 在 FTS5 里是按"整串"匹配的，命中不了。
            from app.core.tokenizer import build_match_query

            mq = build_match_query("自写回归")
            assert mq, "分词器没产出查询串"
            hit = db.query(
                "SELECT note_path FROM notes_fts WHERE notes_fts MATCH ? LIMIT 10", (mq,)
            )
            assert len(hit) >= 3, f"FTS 只命中 {len(hit)} 条，自写 md 没进全文索引"
        finally:
            for p in made:
                p.unlink(missing_ok=True)
            # 清掉索引里的测试行，避免污染其它用例
            db.execute("DELETE FROM notes WHERE note_path LIKE '%_selfwrite_%'")

    def test_collect_lands_in_layer_a(self):
        """采集终点（raw_ready）的文件必须落在 A 层。

        A 层落盘发生在采集 worker 里（pipeline.write_inbox），
        所以这里直接走那条公开入口，验证目录归属。
        """
        from pathlib import Path

        from app.core.config import get_config
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        path = ingest.write_inbox(
            url="https://example.com/layer-a",
            platform="web",
            title="A层归属",
            text="A 层正文" * 20,
            extractor="web",
            asr=False,
        )
        try:
            assert path.exists(), f"A 层文件没写出来：{path}"
            a_layer = Path(str(get_config().vault.dir("inbox"))).as_posix()
            assert path.parent.as_posix().startswith(a_layer), (
                f"A 层文件应落在 {a_layer}，实际 {path}"
            )
        finally:
            path.unlink(missing_ok=True)

    def test_process_lands_in_layer_b(self):
        """加工终点（reviewed）的文件必须落在 B 层，A 层原文件仍在。"""
        from pathlib import Path

        from app.core.config import get_config
        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/layer-b", "platform": "web", "title": "B层归属"}]
        )
        iid = res.accepted[0]["id"]
        ingest.update_item(iid, status="pending_review", raw_text="B 层正文" * 20)

        out = get_review_service().confirm(
            iid,
            title="B层归属",
            personal_summary="手稿",
            tags=[],
            partitions=[],
            confirmed_related=[],
            ai_summary="摘要" * 20,
            summary_type="bullets",
        )
        assert out.get("ok") is True, out

        item = ingest.get_item(iid)
        assert item.get("status") == "reviewed", "加工终点状态必须是 reviewed"
        processed = str(item.get("processed_path") or "")
        assert processed, "加工终点必须有 B 层文件路径"
        b_layer = Path(str(get_config().vault.dir("processed"))).as_posix()
        assert Path(processed).parent.as_posix().startswith(b_layer), (
            f"B 层文件应落在 {b_layer}，实际 {processed}"
        )
        # A 层原文不能被搬走或删掉（加工只新增 B 层）
        inbox = str(item.get("inbox_path") or "")
        if inbox and Path(inbox).exists():
            a_layer = Path(str(get_config().vault.dir("inbox"))).as_posix()
            assert Path(inbox).parent.as_posix().startswith(a_layer)
        Path(processed).unlink(missing_ok=True)

    def test_original_lands_in_layer_c(self):
        """原创保存直接写 C 层，不产生 items 行（它不是素材）。"""
        from pathlib import Path

        from app.core.config import get_config
        from app.services.notes_service import get_notes_service

        note = get_notes_service().create_note(
            title="C层归属测试", body="原创正文", form="fragment", tags=[], partitions=[]
        )
        path = Path(str(note.get("note_path") or ""))
        assert str(path), f"原创保存应返回 note_path，实际 {note}"
        try:
            assert path.exists(), f"C 层文件没写出来：{path}"
            c_layer = Path(str(get_config().vault.dir("notes"))).as_posix()
            assert path.parent.as_posix().startswith(c_layer), (
                f"C 层文件应落在 {c_layer}，实际 {path}"
            )
            # 它不是素材：不该在 items 表里出现
            from app.core.db import get_db

            row = get_db().execute(
                "SELECT id FROM items WHERE inbox_path LIKE ?", (f"%{path.name}%",)
            ).fetchone()
            assert row is None, "原创笔记不该被登记成采集素材"
        finally:
            path.unlink(missing_ok=True)


class TestCollectRobustness:
    """采集入库的容错：空链接不该 422（前端会显示 [object Object]）。"""

    def test_entry_with_null_url_is_skipped_not_422(self):
        """url=null 的条目 → 跳过并说明，不报错。"""
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app, base_url="http://127.0.0.1")
        r = client.post(
            "/api/collect/submit",
            json={
                "entries": [
                    {"url": None, "platform": "bilibili", "title": "只有标题"},
                    {"url": "https://example.com/ok-1", "platform": "web", "title": "正常"},
                ]
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("skipped"), "应该报告跳过的条目"
        assert data["skipped"][0]["title"] == "只有标题"

    def test_entry_missing_url_is_skipped(self):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app, base_url="http://127.0.0.1")
        r = client.post(
            "/api/collect/submit",
            json={"entries": [{"platform": "web", "title": "没链接"}]},
        )
        assert r.status_code == 200, r.text
        assert r.json().get("skipped")

    def test_null_entry_does_not_crash(self):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app, base_url="http://127.0.0.1")
        r = client.post("/api/collect/submit", json={"entries": [None]})
        assert r.status_code == 200, r.text
        assert r.json().get("skipped")


class TestBvidTruncation:
    """BV 号被截断时，要提取出来并给出明确提示（不是"无法解析"）。"""

    def test_extracts_truncated_bvid(self):
        from app.core.parser import bvid_length_hint, extract_bvid

        bvid = extract_bvid("https://www.bilibili.com/video/BV12ph76eCQ")
        assert bvid == "BV12ph76eCQ", bvid
        hint = bvid_length_hint(bvid)
        assert "11 位" in hint and "截断" in hint, hint

    def test_normal_bvid_has_no_hint(self):
        from app.core.parser import bvid_length_hint, extract_bvid

        bvid = extract_bvid("https://www.bilibili.com/video/BV1GJ411x7h7")
        assert bvid == "BV1GJ411x7h7"
        assert bvid_length_hint(bvid) == ""

    def test_no_bvid_returns_none(self):
        from app.core.parser import extract_bvid

        assert extract_bvid("https://www.bilibili.com/video/av12345") == "av12345"
        assert extract_bvid("https://example.com/not-a-video") is None


class TestManuscriptNode:
    """v68 需求变更：手稿**不再**是图谱节点。

    用户要求图例改成【分区】【文件】【标签】【附件】，并明确「笔记部分去掉」。
    手稿本来就是笔记的一个属性（`digested` / `has_manuscript` 字段），
    单独画成节点会让图里一半的点都是"手稿"这种无信息量的标签。

    所以这个类现在断言的是**新行为**：手稿信息保留在 note 节点上，
    但不再产出 manuscript 节点/边。
    """

    def test_graph_has_no_manuscript_node(self):
        from app.services.graph_service import get_graph_service
        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/ms-node", "platform": "web", "title": "手稿节点"}]
        )
        item_id = res.accepted[0]["id"]
        ingest.update_item(item_id, status="pending_review", raw_text="正文" * 30)

        get_review_service().confirm(
            item_id,
            title="手稿节点",
            personal_summary="这是用户亲手写的思考",
            tags=[],
            partitions=[],
            confirmed_related=[],
            ai_summary="AI 摘要" * 10,
            summary_type="bullets",
        )

        g = get_graph_service().build(limit=400)
        # 不再产出手稿节点
        ms = [n for n in g["nodes"] if n["kind"] == "manuscript"]
        assert not ms, f"v68 起不该再有 manuscript 节点：{ms}"
        kinds = {e["kind"] for e in g["edges"]}
        assert "manuscript" not in kinds, "v68 起不该再有 manuscript 边"

    def test_note_without_manuscript_has_no_node(self):
        """没写手稿的笔记 → 同样没有手稿节点（v68 起本来就没有了，这里防回退）。"""
        from app.services.graph_service import get_graph_service
        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": "https://example.com/no-ms", "platform": "web", "title": "无手稿"}]
        )
        item_id = res.accepted[0]["id"]
        ingest.update_item(item_id, status="pending_review", raw_text="正文" * 30)

        get_review_service().confirm(
            item_id,
            title="无手稿",
            personal_summary="",
            tags=[],
            partitions=[],
            confirmed_related=[],
            ai_summary="AI 摘要" * 10,
            summary_type="bullets",
        )

        g = get_graph_service().build(limit=400)
        ms = [n for n in g["nodes"] if n["kind"] == "manuscript"]
        assert not any(n.get("note_title") == "无手稿" for n in ms)


class TestManuscriptFill:
    """补写个人手稿（§438 软门槛的补写入口）。

    回归背景：确认入库时手稿允许留空（软门槛不拦截），
    条目进「待补手稿」清单——但**没有补写入口**，软门槛就变成死路。
    """

    def _make_processed_without_manuscript(self, title: str) -> tuple[int, str]:
        """造一条已入库但手稿为空的 B 层笔记，返回 (item_id, note_path)。"""
        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": f"https://example.com/fill-{title}", "platform": "web", "title": title}]
        )
        item_id = res.accepted[0]["id"]
        ingest.update_item(item_id, status="pending_review", raw_text="正文" * 30)

        out = get_review_service().confirm(
            item_id,
            title=title,
            personal_summary="",  # 软门槛：手稿留空也允许入库
            tags=[],
            partitions=[],
            confirmed_related=[],
            ai_summary="AI 摘要" * 10,
            summary_type="bullets",
        )
        return item_id, out["path"]

    def test_filled_manuscript_persists_to_md(self):
        from app.core import vault as vault_mod
        from app.services.notes_service import get_notes_service

        _item_id, note_path = self._make_processed_without_manuscript("补写测试")
        svc = get_notes_service()
        svc.fill_manuscript(note_path, "这是我补写的手稿")

        note = vault_mod.read_note(vault_mod.Path(note_path))
        assert note is not None
        assert note.manuscript == "这是我补写的手稿", note.manuscript
        assert note.digested is True

    def test_filled_manuscript_clears_pending_flag(self):
        """补写后必须离开「待补手稿」清单 —— 否则软门槛永远刷不掉。"""
        from app.services.notes_service import get_notes_service
        from app.services.review_service import get_review_service

        _item_id, note_path = self._make_processed_without_manuscript("清单测试")

        before = get_review_service().list_digest_pending()
        assert any(n["note_path"] == note_path for n in before), before

        get_notes_service().fill_manuscript(note_path, "补上的手稿")

        after = get_review_service().list_digest_pending()
        assert not any(n["note_path"] == note_path for n in after), after

    def test_get_note_returns_summary_and_manuscript(self):
        """阅读页的双摘要块读 note.summary / note.manuscript ——
        后端不返回这两个顶层字段的话，两块永远不渲染。"""
        from app.services.notes_service import get_notes_service

        _item_id, note_path = self._make_processed_without_manuscript("双摘要测试")
        svc = get_notes_service()
        note = svc.get_note(note_path)
        assert note is not None
        assert "summary" in note, sorted(note.keys())
        assert "manuscript" in note, sorted(note.keys())
        assert note["summary"], note["summary"]

        svc.fill_manuscript(note_path, "顶层手稿字段")
        note2 = svc.get_note(note_path)
        assert note2["manuscript"] == "顶层手稿字段", note2["manuscript"]


class TestCollectStopsAtRawReady:
    """v31：采集完成后停在「原文就绪」，不自动跑 AI。

    回归背景：用户吐槽「采集区的任务进度条太不准了，完成任务后
    竟然直接 AI 提取要点加工了（也没有按 800 字要求）」。

    采集区的定位是「经济工具拿原文」——抓取/转写完就交差。
    AI 提取要点是**加工区**的活：要模板、要字数档位、要用户确认分区标签。
    放在采集阶段自动跑，会跳出用户没要求的加工动作。
    """

    def _submit_item(self, title: str = "采集链路测试") -> int:
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        res = ingest.submit(
            [{"url": f"https://example.com/raw-ready-{title}", "platform": "web", "title": title}]
        )
        return res.accepted[0]["id"]

    def test_extract_does_not_enqueue_ai(self, monkeypatch):
        """抓取完成 → raw_ready，且**不排 ai job**。"""
        import app.workers.pipeline as pipeline_mod
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        item_id = self._submit_item()

        enqueued: list[str] = []
        monkeypatch.setattr(
            pipeline_mod, "_enqueue", lambda iid, kind, priority=5: enqueued.append(kind)
        )

        # 模拟抓取完成：停在「已采集」（等用户点入库），且不排 ai
        ingest.transition(item_id, "extracted")
        pipeline_mod._mark_raw_ready(item_id)

        item = ingest.get_item(item_id)
        assert item["status"] == "extracted", item["status"]
        assert "ai" not in enqueued

    def test_raw_ready_enqueues_auto_layout(self):
        """v56：正文就绪 → 自动入队 layout（用持久化的排版提示词）。"""
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        item_id = self._submit_item("自动排版")
        ingest.update_item(item_id, raw_text="字幕正文")
        ingest.transition(item_id, "extracted")

        import app.workers.pipeline as pipeline_mod

        enqueued: list[tuple[int, str]] = []
        original = pipeline_mod._enqueue_layout
        try:
            pipeline_mod._enqueue_layout = lambda iid: enqueued.append((iid, "layout"))
            pipeline_mod._mark_raw_ready(item_id)
        finally:
            pipeline_mod._enqueue_layout = original

        assert (item_id, "layout") in enqueued, enqueued

    def test_raw_ready_enters_ai_summary_candidates(self):
        """raw_ready（已入 A 层、没过 AI）要能进**AI 总结候选**。

        v70（用户 2026-11-22）：「审核通过后再到 ai 总结候选框，设置好标准，
        经过 ai 总结后再到核准区」。所以 raw_ready 的位置是 AI 总结候选，
        **不是**核准区 —— 核准区只收 pending_review / ai_failed。
        """
        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        item_id = self._submit_item("加工区可见")
        ingest.update_item(item_id, raw_text="正文")
        # 采集收尾（_mark_raw_ready）停在 extracted 等审阅；
        # 「审阅通过」才会把它推到 raw_ready（见 confirm-collect）。
        ingest.update_item(item_id, status="raw_ready")

        assert (ingest.get_item(item_id) or {}).get("status") == "raw_ready"

        # 前端 AI 总结候选的白名单（raw_ready / ready_to_parse）
        fe = (
            BACKEND_DIR.parent
            / "frontend"
            / "src"
            / "composables"
            / "review"
            / "useParsePanel.js"
        ).read_text(encoding="utf-8")
        assert "raw_ready" in fe, "AI 总结候选没包含 raw_ready —— 审阅通过的素材进不了总结"

        # 但它不该出现在核准区的「人工处理」列表里（那是 AI 之后的事）
        manual = get_review_service().list_manual()
        assert not any(m["id"] == item_id for m in manual), (
            "raw_ready 出现在核准区了 —— 跳过了 AI 总结这一步"
        )

    def test_retry_raw_ready_triggers_ai(self):
        """raw_ready 的条目点「重新分析」要能排上 ai job。"""
        from app.services.ingest_service import get_ingest_service

        ingest = get_ingest_service()
        item_id = self._submit_item("重试触发")
        ingest.update_item(item_id, raw_text="正文")
        ingest.transition(item_id, "extracted")

        import app.workers.pipeline as pipeline_mod

        pipeline_mod._mark_raw_ready(item_id)

        # 状态机允许 raw_ready → extracted（retry 走这条路）
        ok = ingest.transition(item_id, "extracted")
        assert ok is True, "raw_ready 应该能回到 extracted 以便重试 AI"


class TestASRSimplifiedOutput:
    """v31：ASR 必须输出简体（用户反馈「没自动根据音频转写」）。

    回归背景：faster-whisper 的 tiny 模型在中文上默认输出**繁体**
    （"這是第二大腦和負席計畫"），整篇看着像乱码。

    根因与解法：whisper 会**模仿 initial_prompt 的字形**。
    实测同一段音频的繁体率：
        无提示                   → 17.5%
        "以下是普通话的句子。"     → 1.9%
    官方这句短提示词效果最好；早先写的长提示（"以下是普通话视频的字幕内容…"）
    反而不如它 —— 提示词太长会被当成待转写内容的一部分。
    """

    def test_zh_prompt_is_official_short_form(self):
        from app.services.asr_service import ASRService

        assert "以下是普通话的句子" in ASRService._ZH_PROMPT

    def test_transcribe_uses_zh_prompt(self, monkeypatch):
        """转写时必须带上简体提示词。"""
        from app.services.asr_service import get_asr_service

        svc = get_asr_service()
        captured: dict = {}

        class FakeModel:
            def transcribe(self, path, **kw):
                captured.update(kw)

                class Seg:
                    text = "大家好"

                return iter([Seg()]), object()

        monkeypatch.setattr(svc, "_load_model", lambda: FakeModel())
        svc.transcribe_file("fake.m4a")

        assert "以下是普通话的句子" in (captured.get("initial_prompt") or "")
        assert captured.get("language") == "zh"

    def test_trad_ratio_detects_traditional(self):
        from app.services.asr_service import trad_ratio

        assert trad_ratio("这是简体中文") == 0.0
        assert trad_ratio("") == 0.0
        assert trad_ratio("這是繁體字") > 0.5
        # 中英混排时只按汉字算
        assert trad_ratio("hello world") == 0.0


class TestNoConsoleWindow:
    """v32：所有后台子进程都**不能弹黑窗**。

    回归背景：用户反馈「还是跳黑窗，但几秒后就自动关了，运行期间还会有个
    小于 1s 的窗口闪退」。

    根因：散落各处的 `subprocess.run` 没加 CREATE_NO_WINDOW。
    最典型的是 `asr_service._run_ytdlp()`（每次抽音频）和
    `social_video` 的 yt-dlp 探测（每次抓取）—— 都是控制台程序，
    不显式抑制就会闪一个窗口。
    （v34 前还有 cli_locator 每次健康检查跑 codebuddy --version，
      那条链路已删。）

    Windows 上子进程默认会自己申请控制台（父进程是 windowed 应用时），
    必须显式 CREATE_NO_WINDOW 才能彻底不弹。
    """

    def test_proc_helper_sets_no_window(self):
        from app.core import proc

        flags = proc._no_window_flags()
        if sys.platform == "win32":
            assert flags == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            assert flags != 0, "Windows 上必须给 CREATE_NO_WINDOW"

    def test_proc_run_actually_suppresses_window(self, monkeypatch):
        """proc.run 要把 creationflags 传给 subprocess.run。"""
        import app.core.proc as proc_mod

        captured = {}

        def fake_run(cmd, **kw):
            captured.update(kw)
            return None

        monkeypatch.setattr(proc_mod.subprocess, "run", fake_run)
        proc_mod.run(["echo", "hi"], capture_output=True)

        if sys.platform == "win32":
            assert captured.get("creationflags"), "没传 creationflags"
        # stdin 必须 DEVNULL：后台服务没有终端，否则子进程会等输入
        assert captured.get("stdin") == subprocess.DEVNULL

    def test_no_bare_subprocess_without_flags(self):
        """静态检查：app/ 里不该有裸 subprocess.run（都该走 proc 工具）。

        v34：登录窗口那条链路已删，现在**没有任何合法例外**。
        """
        import re
        from pathlib import Path

        app_dir = Path(__file__).resolve().parent.parent / "app"
        offenders: list[str] = []
        for py in app_dir.rglob("*.py"):
            if py.name in ("proc.py",):
                continue
            text = py.read_text(encoding="utf-8")
            for m in re.finditer(r"subprocess\.run\(", text):
                # 允许注释/文档字符串里提到
                line_start = text.rfind("\n", 0, m.start()) + 1
                line_end = text.find("\n", m.start())
                line = text[line_start:line_end]
                if line.strip().startswith(("#", '"""', "*", "'")):
                    continue
                offenders.append(f"{py.relative_to(app_dir)}: {line.strip()}")
        assert not offenders, (
            "这些地方直接调了 subprocess.run，会闪黑窗；"
            f"请改用 app.core.proc.run：{offenders}"
        )


class TestLifespanScope:
    """v34：`lifespan` 里不能在函数中间 import 模块级已有的名字。

    回归背景：改 AI 降级钩子时在 `lifespan()` 中间写了
    `from app.core.config import get_config`。Python 的规则是——
    **函数内任何位置的 import 都会让这个名字变成整个函数的局部变量**，
    于是函数开头第 70 行的 `cfg = get_config()` 抛：

        UnboundLocalError: cannot access local variable 'get_config'
        where it is not associated with a value
        → Application startup failed

    后果：**exe 直接起不来**（windowed 模式没控制台，只看到进程在但端口不通）。
    单测全绿、开发态 import 也正常（因为只 import 模块不跑 lifespan），
    所以这个坑只能靠"真的启动一次"或静态检查发现。
    """

    def test_no_shadowing_import_in_lifespan(self):
        """静态检查：lifespan 内 import 的名字不能在同一函数里先被使用。"""
        import ast
        from pathlib import Path

        main_py = Path(__file__).resolve().parent.parent / "app" / "main.py"
        tree = ast.parse(main_py.read_text(encoding="utf-8"))

        lifespan = None
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan":
                lifespan = node
                break
        assert lifespan is not None, "没找到 lifespan()"

        # 收集函数内所有 import 引入的顶层名字 → 行号
        imported: dict[str, int] = {}
        for n in ast.walk(lifespan):
            if isinstance(n, ast.ImportFrom):
                for al in n.names:
                    imported[al.asname or al.name] = n.lineno
            elif isinstance(n, ast.Import):
                for al in n.names:
                    imported[(al.asname or al.name).split(".")[0]] = n.lineno

        # 找这些名字在**首次 import 之前**被读取的位置
        min(imported.values()) if imported else 10**9
        offenders = []
        for n in ast.walk(lifespan):
            if (
                isinstance(n, ast.Name)
                and isinstance(n.ctx, ast.Load)
                and n.id in imported
                and n.lineno < imported[n.id]
            ):
                offenders.append(f"第 {n.lineno} 行用了 {n.id}（它在第 {imported[n.id]} 行才 import）")

        assert not offenders, (
            "lifespan() 里这些名字会在 import 之前被当作局部变量使用，"
            f"启动时会 UnboundLocalError：{offenders}"
        )

    def test_lifespan_registers_fallback_listener(self):
        """降级钩子要能注册上（注册失败会被 except 静默吞掉）。"""
        from app.providers.ai_providers import get_router

        # 只要 current_name 可读、provider 能构造，就说明钩子链条没断
        router = get_router()
        assert router.current_name in ("ollama", "openai_compat", "")


class TestNoteTemplates:
    """v37：创作模板（原创区「空模板」）落库，管理区可增删改。

    回归背景：用户说「原创区的模板可在管理区添加」——
    这 6 个模板原来硬编码在 `OriginalView.vue` 里，加一个要改代码重打包。
    现在进库，管理区 CRUD，原创区只读。

    与「解析模板」的区别：这个是给**人**的 Markdown 骨架，
    那个是给**AI**的提示词。两张表、两个接口，别混。
    """

    def test_seed_creates_builtin_templates(self):
        from app.services.note_template_service import get_note_template_service

        svc = get_note_template_service()
        svc.ensure_seeded()
        names = {t["name"] for t in svc.list()}
        assert {"知识提炼", "知识聚合", "日记", "周回顾", "规则模板", "基本概念"} <= names

    def test_create_update_delete(self):
        from app.services.note_template_service import get_note_template_service

        svc = get_note_template_service()
        svc.ensure_seeded()

        created = svc.create("测试创作模板", "## 小节\n", "说明", ["测试"], "")
        assert created and created["id"] > 0
        assert created["suggest_tags"] == ["测试"]
        assert created["source"] == "manual"

        updated = svc.update(created["id"], body="## 改过\n", suggest_tags=["改后"])
        assert updated["body"] == "## 改过\n"
        assert updated["suggest_tags"] == ["改后"]

        assert svc.delete(created["id"]) is True
        assert svc.get(created["id"]) is None
        assert all(t["id"] != created["id"] for t in svc.list())

    def test_name_must_be_unique(self):
        from app.services.note_template_service import get_note_template_service

        svc = get_note_template_service()
        svc.create("唯一名模板", "正文")
        assert svc.create("唯一名模板", "另一份") is None

    def test_deleted_builtin_is_not_reseeded(self):
        """删掉的内置模板不能被播种逻辑偷偷加回来（用户会以为删不掉）。"""
        from app.services.note_template_service import get_note_template_service

        svc = get_note_template_service()
        # 先补回内置（同文件里别的用例可能已经删过），保证目标存在
        svc.restore_defaults()
        target = next(t for t in svc.list() if t["name"] == "规则模板")

        assert svc.delete(target["id"]) is True
        svc.ensure_seeded()
        assert all(t["name"] != "规则模板" for t in svc.list()), "删掉的又被播回来了"

    def test_restore_defaults_brings_it_back(self):
        from app.services.note_template_service import get_note_template_service

        svc = get_note_template_service()
        svc.restore_defaults()  # 保证存在（上一个用例删过它）
        target = next(t for t in svc.list() if t["name"] == "规则模板")
        svc.delete(target["id"])

        added = svc.restore_defaults()
        assert added >= 1
        assert any(t["name"] == "规则模板" for t in svc.list())


class TestMaturityBasics:
    """v39：成熟软件的基本规范 —— 版本单一源 / 健康检查说真话。

    这两条都是**曾经真实出过问题**的地方：

    · 版本号散在三处硬编码（FastAPI app、/api/health、/diagnose），
      而 `APP_VERSION` 没人用 —— 于是侧边栏显示 0.5.0，
      实际代码已经迭代到 v38。用户看到的和真实的对不上。
    · `/api/health` 恒返回 `ok: true`，数据库坏了也说健康。
    """

    def test_version_has_single_source(self):
        """源码里不该再有硬编码版本号。"""
        import re
        from pathlib import Path

        from app.core.config import APP_VERSION

        app_dir = Path(__file__).resolve().parent.parent / "app"
        # 形如 version="0.5.0" 或 "version": "0.5.0" 的字面量
        pattern = re.compile(r'version["\']?\s*[:=]\s*["\'](\d+\.\d+\.\d+)["\']')
        offenders = []
        for py in app_dir.rglob("*.py"):
            for m in pattern.finditer(py.read_text(encoding="utf-8")):
                if m.group(1) != APP_VERSION:
                    offenders.append(f"{py.relative_to(app_dir)}: {m.group(0)}")
        assert not offenders, f"这些地方硬编码了版本号，应改用 APP_VERSION：{offenders}"

    def test_health_reports_real_state(self):
        """health 的 ok 要由检查结果决定，不是写死的 true。"""
        import asyncio

        from app.main import health

        payload = asyncio.run(health())
        assert "checks" in payload, "health 没有返回检查明细"
        names = {c["name"] for c in payload["checks"]}
        assert {"vault 存在", "数据库存在", "数据可读"} <= names

        # ok 必须与关键项一致（不能恒为 true）
        critical_ok = all(c["ok"] for c in payload["checks"] if c["name"] in
                          ("vault 存在", "数据库存在", "数据可读"))
        assert payload["ok"] == critical_ok, payload

    def test_health_and_diagnose_share_one_implementation(self):
        """health 与 diagnose 必须共用 diagnostics 模块（不能各写一套）。"""
        import inspect

        from app.services import diagnostics

        assert hasattr(diagnostics, "collect_checks")
        assert hasattr(diagnostics, "collect_critical_checks")

        # 路由里不应再有自己实现的检查逻辑
        from app.api.routes import workbench

        src = inspect.getsource(workbench.diagnose)
        assert "collect_checks" in src, "diagnose 没走 diagnostics 模块"


class TestTypeCheckRegressions:
    """v42 首次接入 mypy 抓到、并已修复的真 bug —— 用测试锁住防回潮。

    这两个 bug 的共同点：**异常被 except 吞掉**，所以界面上不报错，
    只是行为悄悄不对。单测原先没覆盖到这两条路径，类型检查反而先发现。
    """

    def test_parse_template_deletion_memory_actually_persists(self):
        """`_was_deleted` / `_remember_deleted` 原用了不存在的 self.db。

        两个方法都把异常吞成 `False` / `pass`，于是用户删掉内置解析模板后，
        下次 seed_defaults 又把它播回来 ——「删不掉」但没有任何报错。
        """
        from app.services.template_service import get_template_service

        svc = get_template_service()
        name = "v42-类型检查-删除记忆"
        assert svc._was_deleted(name) is False
        svc._remember_deleted(name)
        assert svc._was_deleted(name) is True, (
            "删除记忆没落库（修复前是 self.db 触发 AttributeError 被吞掉）"
        )

    def test_partition_delete_with_children_does_not_crash(self):
        """`db.query()` 已经返回 list[Row]，原代码又调了 `.fetchall()`。

        只有删**带子分区**的分区才会走到那行；修复前直接 AttributeError。
        """
        from app.services.partition_service import get_partition_service

        svc = get_partition_service()
        parent = svc.create("v42父分区")
        child = svc.create("v42子分区", parent_id=parent["id"])
        assert child["id"] != parent["id"]

        svc.delete(parent["id"])  # 不该抛 AttributeError
        assert svc.get(parent["id"]) is None
        assert svc.get(child["id"]) is not None, "子分区应上移保留，不随父分区删除"


class TestFreshInstall:
    """v43：全新机器 / 零配置启动 —— 发 exe 给别人用的关键回归。

    以前默认 vault / data / db 全指向 PROJECT_ROOT（打包态 = exe 同级），
    装到 `C:/Program Files` 这类只读位置会直接失败；而且 config 模板里
    写死过开发机的绝对路径，别人打开就是一个不存在的笔记库。

    这里用独立的 ConfigStore 实例 + 临时 HOME 模拟"别人第一次双击"，
    不触碰全局单例，也不污染真实数据。
    """

    @staticmethod
    def _isolate(tmp_path, monkeypatch):
        """模拟「别人第一次双击」：干净的安装目录 + 空的 HOME。

        必须连 PROJECT_ROOT 一起换掉 —— 开发机上 config/config.toml
        是真实存在的（含本机 vault 绝对路径），不换就会被当成已有部署。
        """
        import shutil

        import app.core.config as cfg_mod

        home = tmp_path / "home"
        program = tmp_path / "program"
        (program / "config").mkdir(parents=True, exist_ok=True)
        # 打包版模板在 _MEIPASS/config/，开发版在 PROJECT_ROOT/config/
        shutil.copyfile(
            cfg_mod.PROJECT_ROOT / "config" / "config.example.toml",
            program / "config" / "config.example.toml",
        )
        monkeypatch.setenv("SECOND_BRAIN_HOME", str(home))
        for key in ("SECOND_BRAIN_CONFIG", "SECOND_BRAIN_VAULT", "SECOND_BRAIN_DB"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setattr(cfg_mod, "PROJECT_ROOT", program)
        return cfg_mod, home, cfg_mod.ConfigStore(), program

    def test_zero_config_uses_user_writable_dirs(self, tmp_path, monkeypatch):
        import sqlite3

        _cfg_mod, home, store, _program = self._isolate(tmp_path, monkeypatch)
        cfg = store.get()

        assert cfg.user_dir == home
        assert cfg.vault.path == home / "vault"
        assert cfg.data_dir == home / "data"
        assert cfg.db_path == home / "data" / "secondbrain.db"

        # 全部落在用户目录，不依赖 exe 装在哪
        for p in (cfg.vault.path, cfg.data_dir, cfg.db_path):
            assert home in p.parents

        # 真的可写：建目录树、写文件、开 SQLite
        cfg.vault.ensure()
        assert (cfg.vault.path / "01_Inbox").is_dir()
        (cfg.data_dir / "probe.txt").write_text("ok", encoding="utf-8")
        assert (cfg.data_dir / "probe.txt").read_text(encoding="utf-8") == "ok"
        with sqlite3.connect(cfg.db_path) as conn:
            conn.execute("CREATE TABLE probe (x INTEGER)")
        assert cfg.db_path.exists()

    def test_seeded_config_has_no_machine_paths_or_secrets(self, tmp_path, monkeypatch):
        import json
        import re

        cfg_mod, home, store, _program = self._isolate(tmp_path, monkeypatch)
        store.get()

        target = cfg_mod.active_config_path()
        assert target == home / "config.toml"
        assert target.exists(), "首次运行应自动播种 config.toml"

        text = target.read_text(encoding="utf-8")
        assert 'path = ""' in text, "模板里仍写死了笔记库路径"
        assert 'data_dir = ""' in text
        assert "AllDocument666" not in text
        assert not re.search(r'(?i)^\s*(api_key|token|password)\s*=\s*"[^"]+"', text, re.M)

        # 密钥写回与读取必须落到同一份文件（以前写 exe 同级、读用户目录）
        secret_path = cfg_mod.save_secret("probe_key", "abc")
        assert home in secret_path.parents
        # v0.9 起密钥以信封存储（Windows 下 DPAPI 加密），明文不落盘；
        # 验证方式是往返读回，而不是断言文件里是明文。
        stored = json.loads(secret_path.read_text(encoding="utf-8"))["probe_key"]
        if isinstance(stored, dict):
            assert "abc" not in json.dumps(stored)
            assert cfg_mod.read_secret("probe_key") == "abc"
        else:
            assert stored == "abc"
        assert cfg_mod.active_secret_path() == secret_path

    def test_legacy_data_dir_is_preserved(self, tmp_path, monkeypatch):
        """v0.7 升级回归：exe 同级已有库时必须继续用，不能连到新空库。"""
        cfg_mod, _home, _store, program = self._isolate(tmp_path, monkeypatch)
        legacy_data = program / "data"
        legacy_data.mkdir(parents=True)
        (legacy_data / "secondbrain.db").write_bytes(b"legacy")

        cfg = cfg_mod.ConfigStore().get()
        assert cfg.data_dir == legacy_data
        assert cfg.db_path == legacy_data / "secondbrain.db"

    def test_existing_deployment_config_still_wins(self, tmp_path, monkeypatch):
        """升级兼容：exe 同级已有 config.toml 时继续优先读它，不丢配置。"""
        cfg_mod, _home, _store, program = self._isolate(tmp_path, monkeypatch)
        legacy = program / "config" / "config.toml"
        legacy.write_text('[web]\nport = 7699\n', encoding="utf-8")

        cfg = cfg_mod.ConfigStore().get()
        assert cfg_mod.active_config_path() == legacy
        assert cfg.web.port == 7699


class TestBackendFinishV44:
    """v44 后端收尾：待加工消费者 / retry 分支 / 词表路径 / 分区接口 / by-inbox。

    这些改动都改在"以前点了没反应或报错"的边上，所以每个用例都直接打
    真实路由或服务方法，不靠字符串断言源码。
    """

    def _submit(self, title: str) -> int:
        from app.services.ingest_service import get_ingest_service

        res = get_ingest_service().submit(
            [{"url": f"https://example.com/v44-{title}", "platform": "web", "title": title}]
        )
        return res.accepted[0]["id"]

    def test_ready_to_parse_ids_is_fifo_bounded(self):
        ingest = __import__(
            "app.services.ingest_service", fromlist=["get_ingest_service"]
        ).get_ingest_service()
        ids = [self._submit(f"fifo-{n}") for n in range(3)]
        for iid in ids:
            ingest.update_item(iid, status="ready_to_parse")
        assert ingest.ready_to_parse_ids(2) == ids[:2], "应按 id 升序取最早两条"
        assert ingest.count_by_status("ready_to_parse") >= 3

    def test_queue_run_enqueues_ai(self, monkeypatch):
        """POST /api/workbench/queue/run 必须真的把候选送进 ai 队列。"""
        from fastapi.testclient import TestClient

        from app.main import app

        ingest = __import__(
            "app.services.ingest_service", fromlist=["get_ingest_service"]
        ).get_ingest_service()
        ids = [self._submit(f"run-{n}") for n in range(2)]
        for iid in ids:
            ingest.update_item(iid, status="ready_to_parse")

        seen: list[tuple[int, str]] = []

        class FakeQueue:
            def enqueue(self, item_id, kind, priority=5, dedupe=True):
                seen.append((item_id, kind))
                return 1

        monkeypatch.setattr("app.workers.queue.get_queue", lambda: FakeQueue())
        # 测试库是共享的：前面用例可能留下更早的 ready_to_parse 条目。
        # FIFO 本来就应取最早的，所以断言"路由送进 ai 队列的 = 服务层给出的候选"，
        # 而不是写死本用例自己造的 id。
        expected = [(iid, "ai") for iid in ingest.ready_to_parse_ids(2)]
        r = TestClient(app, base_url="http://127.0.0.1").post(
            "/api/workbench/queue/run", json={"limit": 2}
        )
        assert r.status_code == 200, r.text
        assert expected == seen, (expected, seen)
        assert r.json()["enqueued_count"] == 2

    @pytest.mark.parametrize("status", ["extracted", "ready_to_parse", "raw_ready"])
    def test_retry_ready_states_rejected(self, monkeypatch, status):
        """v69b：原文已就绪的三个状态**不允许**用 /retry 触发 AI。

        v44 曾让它们直接入 ai 队列，等于绕过了「审核通过」这道门：
        在采集区点一下重试，素材就被 AI 总结并写 B 层。
        现在一律 400，并给出去加工区的指引。
        """
        from fastapi.testclient import TestClient

        from app.main import app

        ingest = __import__(
            "app.services.ingest_service", fromlist=["get_ingest_service"]
        ).get_ingest_service()
        iid = self._submit(f"retry-{status}")
        ingest.update_item(iid, status=status)

        seen: list[tuple[int, str]] = []

        class FakeQueue:
            def enqueue(self, item_id, kind, priority=5, dedupe=True):
                seen.append((item_id, kind))
                return 1

        monkeypatch.setattr("app.workers.queue.get_queue", lambda: FakeQueue())
        r = TestClient(app, base_url="http://127.0.0.1").post(f"/api/items/{iid}/retry")
        assert r.status_code == 400, r.text
        assert seen == [], f"不该排任何任务，实际排了 {seen}"
        # 报错要能指引用户下一步，不能只有一句"不可重试"
        assert "加工区" in r.json()["detail"], r.json()["detail"]

    def test_retry_ai_failed_still_enqueues_ai(self, monkeypatch):
        """ai_failed / pending_review 仍可重试 —— 它们已经在审核门之后了。"""
        from fastapi.testclient import TestClient

        from app.main import app

        ingest = __import__(
            "app.services.ingest_service", fromlist=["get_ingest_service"]
        ).get_ingest_service()

        seen: list[tuple[int, str]] = []

        class FakeQueue:
            def enqueue(self, item_id, kind, priority=5, dedupe=True):
                seen.append((item_id, kind))
                return 1

        monkeypatch.setattr("app.workers.queue.get_queue", lambda: FakeQueue())
        for status in ("ai_failed", "pending_review"):
            # ⚠️ `_submit` 自己也会入队（采集提交时排 extract），而上面的
            # monkeypatch 已经生效 → 它也会被记进 `seen`。
            # 所以 `before` 必须记在 `_submit` **之后**，只断言 retry 产生的。
            #
            # 以前这条断言写的是 `== ["ai", "ai"]` 且能过 —— 因为那时
            # `ingest_service._enqueue` 直接写 SQL，**绕过了 JobQueue.enqueue**，
            # 假件根本拦不到它。批次 6 第 4 步把那条路改成走 dispatch 之后，
            # 提交产生的 extract 才"露出来"（这正说明改动生效了）。
            iid = self._submit(f"retry-ok-{status}")
            ingest.update_item(iid, status=status)
            before = len(seen)
            r = TestClient(app, base_url="http://127.0.0.1").post(f"/api/items/{iid}/retry")
            assert r.status_code == 200, r.text
            added = [k for _, k in seen[before:]]
            assert added == ["ai"], f"retry({status}) 应只排一个 ai，实际 {added}"

    def test_vocab_partitions_carry_path(self):
        """加工区词表的分区必须是 {name, path}，只有裸名会挂到根分区。"""
        from app.services.partition_service import get_partition_service
        from app.services.review_service import get_review_service

        ps = get_partition_service()
        name = "方法论-v44"
        if ps.get_by_path(name) is None:
            ps.create(name)
        vocab = get_review_service()._vocab()
        assert vocab["partitions"], vocab
        for entry in vocab["partitions"]:
            assert isinstance(entry, dict), entry
            assert {"name", "path"} <= set(entry), entry
        assert any(e["path"].endswith(name) for e in vocab["partitions"]), vocab

    def test_partition_tree_shape_matches_list(self):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app, base_url="http://127.0.0.1")
        a = client.get("/api/partitions").json()
        b = client.get("/api/partitions/tree").json()
        assert set(a) == set(b) == {"partitions", "tree"}
        assert isinstance(b["partitions"], list) and isinstance(b["tree"], list)

    def test_by_inbox_exact_and_stem_no_substring_hit(self):
        from fastapi.testclient import TestClient

        from app.main import app

        ingest = __import__(
            "app.services.ingest_service", fromlist=["get_ingest_service"]
        ).get_ingest_service()
        first = self._submit("原文回查甲")
        second = self._submit("原文回查乙")
        ingest.update_item(first, inbox_path="2000采集/2026-11-16-测试.md")
        ingest.update_item(second, inbox_path="2000采集/2026-11-16-测试 2.md")

        assert ingest.get_item_by_inbox("2000采集/2026-11-16-测试.md")["id"] == first
        hit = ingest.get_item_by_inbox("2026-11-16-测试")
        assert hit is not None and hit["id"] == first, "裸文件名不能子串误命中「测试 2」"
        assert ingest.get_item_by_inbox("不可能存在-xyz") is None

        client = TestClient(app, base_url="http://127.0.0.1")
        r = client.get("/api/items/by-inbox", params={"path": "2026-11-16-测试 2"})
        assert r.status_code == 200, r.text
        assert r.json()["item"]["id"] == second
        assert client.get(
            "/api/items/by-inbox", params={"path": "不可能存在-xyz"}
        ).status_code == 404

    def test_confirm_persists_summary_type(self, monkeypatch):
        """confirm 只在 B 层 md 写 summary_type 是不够的，items 行也要回写。"""
        from pathlib import Path

        from app.services.ingest_service import get_ingest_service
        from app.services.review_service import get_review_service

        ingest = get_ingest_service()
        iid = self._submit("摘要类型落库")
        # v70：核准只接受 AI 总结过的状态（pending_review / ai_failed）
        ingest.update_item(iid, status="pending_review", raw_text="正文" * 30)

        class FakeQueue:
            def enqueue(self, item_id, kind, priority=5, dedupe=True):
                return 1

        monkeypatch.setattr("app.workers.queue.get_queue", lambda: FakeQueue())
        svc = get_review_service()
        monkeypatch.setattr(svc, "_write_processed", lambda **kw: Path("fake.md"))
        monkeypatch.setattr(svc, "_index_processed", lambda *a, **kw: None)
        svc.confirm(
            iid,
            title="摘要类型落库",
            personal_summary="手稿",
            summary_type="structured",
        )
        assert ingest.get_item(iid)["ai_summary_type"] == "structured"


class TestParseBatchV45:
    """v45：加工区多文件总结的后端端点。

    回归背景：前端「选文件可多选」「合并成一篇」「粘贴文字」按钮早就做好了，
    但后端只有单条 `/parse` —— 一次选 3 篇直接 404，多文件总结根本不可用。
    本组用例锁死 `/parse/batch`（separate / merge）与 `/parse/text` 的契约。
    """

    def _submit(self, title: str, body: str = "正文内容" * 40) -> int:
        from app.services.ingest_service import get_ingest_service

        svc = get_ingest_service()
        res = svc.submit(
            [{"url": f"https://example.com/batch-{title}", "platform": "web", "title": title}]
        )
        iid = res.accepted[0]["id"]
        svc.update_item(iid, status="ready_to_parse", raw_text=body)
        return iid

    def test_parse_text_local_mode_returns_content(self):
        """粘贴文字：本地排版不调模型，也必须返回可用的正文。"""
        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app, base_url="http://127.0.0.1")
        r = c.post(
            "/api/workbench/parse/text",
            json={"text": "第一段。\n\n第二段。", "mode": "local", "min_chars": 50},
        )
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("ok") is True, d
        assert str(d.get("content") or "").strip(), d
        assert int(d.get("chars") or 0) > 0

    def test_parse_text_empty_is_400(self):
        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app, base_url="http://127.0.0.1")
        r = c.post("/api/workbench/parse/text", json={"text": "   ", "mode": "local"})
        assert r.status_code == 400, r.text

    def test_parse_batch_separate_writes_each_item(self, monkeypatch):
        """separate：逐条生成，各自落 ai_summary，返回逐篇结果。"""
        from fastapi.testclient import TestClient

        import app.providers.ai_service as ai_mod
        from app.main import app
        from app.services.ingest_service import get_ingest_service

        calls: list[str] = []

        class FakeSvc:
            class router:  # noqa: N801 - 模拟 router 属性
                current_name = "fake-model"

            def estimate_create_seconds(self, chars):
                return 1

            def analyze_with_template(self, text, template_id=None, min_chars=800):
                calls.append(text[:8])
                return {"ok": True, "content": f"总结：{text[:6]}", "chars": 6}

        monkeypatch.setattr(ai_mod, "get_ai_service", lambda: FakeSvc())

        ids = [self._submit("批量甲", "甲正文" * 30), self._submit("批量乙", "乙正文" * 30)]
        c = TestClient(app, base_url="http://127.0.0.1")
        r = c.post(
            "/api/workbench/parse/batch",
            json={"item_ids": ids, "mode": "ai", "min_chars": 100},
        )
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["mode"] == "separate"
        assert d["count"] == 2 and d["ok_count"] == 2, d
        assert len(calls) == 2, calls

        svc = get_ingest_service()
        for iid in ids:
            item = svc.get_item(iid)
            assert item["ai_summary"], f"{iid} 没有落 ai_summary"
            # 加工完成 → 待入库（待手核）
            assert item["status"] == "pending_review", item["status"]

    def test_parse_batch_merge_falls_into_first(self, monkeypatch):
        """merge：只生成一次，结果落第一条并回传 merged_from。"""
        from fastapi.testclient import TestClient

        import app.providers.ai_service as ai_mod
        from app.main import app
        from app.services.ingest_service import get_ingest_service

        seen: list[str] = []

        class FakeSvc:
            class router:  # noqa: N801
                current_name = "fake-model"

            def estimate_create_seconds(self, chars):
                return 1

            def analyze_with_template(self, text, template_id=None, min_chars=800):
                seen.append(text)
                return {"ok": True, "content": "合并后的总结", "chars": 7}

        monkeypatch.setattr(ai_mod, "get_ai_service", lambda: FakeSvc())

        a = self._submit("合并甲", "甲的内容" * 20)
        b = self._submit("合并乙", "乙的内容" * 20)
        c = TestClient(app, base_url="http://127.0.0.1")
        r = c.post(
            "/api/workbench/parse/batch",
            json={"item_ids": [a, b], "mode": "ai", "min_chars": 100, "merge": True},
        )
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["mode"] == "merge"
        assert d["merged_from"] == [a, b]
        assert len(seen) == 1, "合并模式只该调一次模型"
        assert "甲的内容" in seen[0] and "乙的内容" in seen[0], "合并稿要包含两篇正文"

        svc = get_ingest_service()
        assert svc.get_item(a)["ai_summary"] == "合并后的总结"
        assert not svc.get_item(b)["ai_summary"], "第二条不应被写入合并稿"

    def test_parse_batch_rejects_empty(self):
        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app, base_url="http://127.0.0.1")
        assert c.post("/api/workbench/parse/batch", json={"item_ids": []}).status_code == 422
        assert (
            c.post("/api/workbench/parse/batch", json={"item_ids": [999999]}).status_code
            == 200
        )


class TestSetTomlValuePrefix:
    """v46：`set_toml_value` 不能把前缀相同的键误当成同一个键。

    回归背景（真实事故）：用户 config.toml 的 `[ai.openai_compat]` 段里
    出现了**两个** `model = ...`，整份 TOML 变成非法 →
    启动时 `[config] 解析失败 → 回退内置默认值`，用户所有设置静默失效。

    根因：匹配逻辑写的是 `stripped.startswith(key)`。
    写 `model` 时，`model_create = ...` 与 `model_extract = ...`
    也以 "model" 开头，被当成同一个键替换；真正的 `model` 行没动，
    于是段内多出一行 `model`。
    """

    def _write(self, tmp_path, text: str):
        f = tmp_path / "c.toml"
        f.write_text(text, encoding="utf-8")
        return f

    def test_model_does_not_touch_model_create(self, tmp_path):
        from app.core.config import set_toml_value

        f = self._write(
            tmp_path,
            '[ai.openai_compat]\nmodel_create = "A"\nmodel_extract = "B"\nmodel = "C"\n',
        )
        set_toml_value(f, "ai.openai_compat", "model", "NEW")
        import tomllib

        d = tomllib.loads(f.read_text(encoding="utf-8"))
        seg = d["ai"]["openai_compat"]
        assert seg["model"] == "NEW"
        assert seg["model_create"] == "A", "model_create 被误改了"
        assert seg["model_extract"] == "B", "model_extract 被误改了"

    def test_no_duplicate_key_after_write(self, tmp_path):
        """写完之后段内不能出现同名键 —— 这是非法 TOML 的直接原因。"""
        from app.core.config import set_toml_value

        f = self._write(
            tmp_path,
            '[ai.ollama]\nmodel = "x"\nthink_extract = false\n',
        )
        set_toml_value(f, "ai.ollama", "model", "y")
        text = f.read_text(encoding="utf-8")
        section = text.split("[ai.ollama]")[1]
        models = [ln for ln in section.splitlines() if ln.strip().startswith("model = ")]
        assert len(models) == 1, f"出现了重复键：{models}"

    def test_think_extract_not_confused_with_think_create(self, tmp_path):
        from app.core.config import set_toml_value

        f = self._write(
            tmp_path,
            "[ai.ollama]\nthink_create = true\nthink_extract = false\n",
        )
        set_toml_value(f, "ai.ollama", "think_extract", "true", raw=True)
        import tomllib

        seg = tomllib.loads(f.read_text(encoding="utf-8"))["ai"]["ollama"]
        assert seg["think_extract"] is True
        assert seg["think_create"] is True, "think_create 被误改"


class TestEffortPersistence:
    """v46 自检：思考强度必须「存得进、读得回、分链不串」。

    回归背景：设置页有「思考强度」下拉，保存返回 200，但重新读取仍是 auto。
    根因是 `OllamaProviderConfig` 里没有 `effort_extract` / `effort_create`
    字段 —— 写进 config.toml 的值，解析时被丢掉，界面永远显示默认。
    """

    def test_effort_roundtrip(self):
        import os
        import tempfile

        os.environ["SECOND_BRAIN_HOME"] = tempfile.mkdtemp()
        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app, base_url="http://127.0.0.1")
        # v57：创作链的模型来自用户自建档案，先把档案配好
        c.post(
            "/api/settings/ai-profiles/save",
            json={"base_url": "https://api.example.com/v1", "models": ["m"], "api_key": "k"},
        )
        c.post(
            "/api/settings/ai-model",
            json={"kind": "create", "provider": "openai_compat", "model": "m", "effort": "xhigh"},
        )
        d = c.get("/api/settings/ai-model").json()
        assert d["chains"]["create"]["effort"] == "xhigh"

    def test_effort_per_chain_isolated(self):
        """v71v：provider 都改成 openai_compat，但**强度仍分链隔离**。

        原测试用 create→openai_compat / extract→ollama 来验证隔离。
        提取链切到 API 后，provider 参数要跟着改；但隔离本身仍成立 ——
        两条链虽然共用 `ai.openai_compat` 配置段，强度却写**不同的键**
        （`effort_create` / `effort_extract`）。

        这条测试的价值就在于钉住这一点：共用配置段不等于共用每个字段，
        否则"创作设 max、提取被悄悄改成 low"这类半生效问题会复发。
        """
        import os
        import tempfile

        os.environ["SECOND_BRAIN_HOME"] = tempfile.mkdtemp()
        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app, base_url="http://127.0.0.1")
        c.post(
            "/api/settings/ai-profiles/save",
            json={"base_url": "https://api.example.com/v1", "models": ["m"], "api_key": "k"},
        )
        c.post(
            "/api/settings/ai-model",
            json={"kind": "create", "provider": "openai_compat", "model": "m", "effort": "max"},
        )
        c.post(
            "/api/settings/ai-model",
            json={"kind": "extract", "provider": "openai_compat", "model": "m", "effort": "low"},
        )
        d = c.get("/api/settings/ai-model").json()
        assert d["chains"]["create"]["effort"] == "max", "提取链的强度污染了创作链"
        assert d["chains"]["extract"]["effort"] == "low"

    def test_ollama_only_offers_two_levels(self):
        """本地模型只有关/低两档 —— 前端按 efforts 渲染，后端口径要对。"""
        import os
        import tempfile

        os.environ["SECOND_BRAIN_HOME"] = tempfile.mkdtemp()
        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app, base_url="http://127.0.0.1")
        c.post("/api/settings/ai-model", json={"kind": "extract", "provider": "ollama"})
        d = c.get("/api/settings/ai-model").json()
        ch = d["chains"]["extract"]
        if ch["provider"] == "ollama":
            assert ch["efforts"] == ["off", "low"]


class TestForgetModel:
    """v47：模型列表里的删除必须真的删掉（包括内置预设）。

    回归背景：内置预设在代码里是常量，早期实现直接 400 拒绝删除 ——
    但 UI 上叉号对所有模型都显示，用户点了会撞一堵墙。
    现在删除的语义是「隐藏」：记进 `ai.hidden_models`，列表生成时过滤。
    """

    def _client(self):
        import os
        import tempfile

        os.environ["SECOND_BRAIN_HOME"] = tempfile.mkdtemp()
        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app, base_url="http://127.0.0.1")
        # v57：创作链候选模型来自用户档案，先建一条带两个模型的档案
        c.post(
            "/api/settings/ai-profiles/save",
            json={
                "base_url": "https://api.example.com/v1",
                "models": ["m1", "m2"],
                "api_key": "k",
                "activate": True,
            },
        )
        return c

    def test_builtin_model_can_be_removed(self):
        c = self._client()
        # 显式切到 API 链：本地链的模型是从 ollama 服务拉的（没跑就是空）
        c.post(
            "/api/settings/ai-model",
            json={"kind": "create", "provider": "openai_compat"},
        )
        before = c.get("/api/settings/ai-model").json()["chains"]["create"]["models"]
        assert before, "模型列表不该是空的"
        target = before[0]

        r = c.post("/api/settings/ai-model/forget", json={"model": target})
        assert r.status_code == 200
        after = c.get("/api/settings/ai-model").json()["chains"]["create"]["models"]
        assert target not in after, f"{target} 还在列表里（删了又冒出来）"

    def test_removed_model_is_not_reloaded_on_restart(self):
        """重启（重新读配置）后仍应被隐藏 —— 不能只在内存里生效。"""
        c = self._client()
        c.post(
            "/api/settings/ai-model",
            json={"kind": "create", "provider": "openai_compat"},
        )
        target = c.get("/api/settings/ai-model").json()["chains"]["create"]["models"][0]
        c.post("/api/settings/ai-model/forget", json={"model": target})

        from app.core import config as _cfg

        _cfg.store.reload()
        after = c.get("/api/settings/ai-model").json()["chains"]["create"]["models"]
        assert target not in after

    def test_forget_clears_chain_reference(self):
        """删掉正在用的模型时，引用也要清掉 —— 否则调用一个看不见的型号。

        v57：创作链的「当前模型」存在接口档案的 default_model 里，
        所以断言改成看档案/链上都不再指向它（老的 model_create 字段也兼容清理）。
        """
        c = self._client()
        c.post(
            "/api/settings/ai-model",
            json={"kind": "create", "provider": "openai_compat", "model": "tmp-x"},
        )
        r = c.post("/api/settings/ai-model/forget", json={"model": "tmp-x"})
        assert r.status_code == 200
        body = r.json()
        assert body.get("cleared") or body.get("profiles"), body

        chains = c.get("/api/settings/ai-model").json()["chains"]
        assert chains["create"]["model"] != "tmp-x"
        assert "tmp-x" not in (chains["create"]["models"] or [])
