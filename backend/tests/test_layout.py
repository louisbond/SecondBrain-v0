"""排版提示词与基础排版（v48）的单元测试。

排版结果错在哪一行必须可复现 —— 所以基础排版是纯函数，
规则逐条断言。
"""

from __future__ import annotations

import os
import tempfile

import pytest


class TestBasicLayout:
    """基础排版的规则（app/core/text_layout.py）。"""

    def test_removes_share_noise_line(self):
        from app.core.text_layout import basic_layout

        assert "分享" not in basic_layout("分享\n正文内容")

    def test_removes_qrcode_noise_line(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("长按识别二维码\n正文内容")
        assert "二维码" not in out
        assert "正文内容" in out

    def test_removes_copyright_line(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("正文内容\n© 2024 版权所有")
        assert "©" not in out

    def test_keeps_short_normal_sentence(self):
        """短句不能被误当噪声删掉 —— 这是最危险的误删。"""
        from app.core.text_layout import basic_layout

        out = basic_layout("分享\n今天天气不错")
        assert "今天天气不错" in out

    def test_merges_hard_wrapped_sentence(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("这是一句话被\n硬换行拆开了")
        assert out == "这是一句话被硬换行拆开了"

    def test_keeps_paragraph_break_after_sentence_end(self):
        """上一行以句号结尾 → 不该被合并成一段。"""
        from app.core.text_layout import basic_layout

        out = basic_layout("第一段结束了。\n第二段开始了")
        assert "第一段结束了。\n第二段开始了" in out

    def test_collapses_many_blank_lines(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("上段\n\n\n\n\n下段")
        assert "\n\n\n" not in out
        assert "上段" in out and "下段" in out

    def test_dedups_consecutive_duplicate_lines(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("重复的一行\n重复的一行\n别的内容")
        assert out.count("重复的一行") == 1

    def test_strips_trailing_whitespace(self):
        """尾空格要清掉。

        注意与「合并硬换行」规则的优先级：没有句末标点的两行会被接成一句，
        所以这里断言的是「尾空格没了」，而不是「换行还在」。
        """
        from app.core.text_layout import basic_layout

        out = basic_layout("有尾空格   \n下一行")
        assert "有尾空格   " not in out
        assert "有尾空格" in out

    def test_removes_space_between_cjk(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("你好 世界")
        assert out == "你好世界"

    def test_keeps_space_between_latin_words(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("hello world")
        assert out == "hello world"

    def test_empty_input(self):
        from app.core.text_layout import basic_layout

        assert basic_layout("") == ""
        assert basic_layout("   \n  ") == ""

    def test_normalizes_crlf(self):
        from app.core.text_layout import basic_layout

        out = basic_layout("第一行\r\n第二行")
        assert "\r" not in out


class TestLayoutPromptService:
    """排版提示词的增删改查与应用。"""

    @pytest.fixture(autouse=True)
    def _isolated_home(self, monkeypatch):
        """每个用例一个独立的 home 目录。

        **必须用 monkeypatch + teardown 重置单例**：
        `ConfigStore` 和 `Database` 都是进程级单例，一旦用某个 home 初始化
        就固定住了。monkeypatch 只恢复环境变量，恢复不了单例 ——
        后面的用例会读到已初始化的临时目录，表现为一批不相干的用例失败
        （v48 实测：5 个 TestSearch/TestNotes/TestTags 用例跟着红）。
        """
        monkeypatch.setenv("SECOND_BRAIN_HOME", tempfile.mkdtemp())
        from app.core.db import get_db, reset_db

        get_db()  # 首次调用会建库并跑迁移
        yield
        reset_db()
        from app.core import config as _cfg

        _cfg.store._config = None

    def _svc(self):
        from app.services.layout_service import get_layout_prompt_service

        return get_layout_prompt_service()

    def test_builtin_raw_layout_always_listed(self):
        """v58：内置项叫「无」= 不排版（v56 曾叫「原始」，会误导成"抄一遍原文"）。"""
        svc = self._svc()
        names = [x["name"] for x in svc.list()]
        assert "无" in names
        assert "原始" not in names
        assert "基础排版" not in names
        builtin = [x for x in svc.list() if x["builtin"]]
        assert builtin and builtin[0]["name"] == "无"

    def test_rule_templates_listed_in_order(self):
        """v63：内置规则模板三档（规则排版 / 要点清单 / 分节整理）紧跟「无」。"""
        svc = self._svc()
        items = svc.list()
        assert items[0]["name"] == "无"
        tail = [x["name"] for x in items[1:4]]
        assert tail == ["规则排版", "要点清单", "分节整理"], tail
        ids = [x["id"] for x in items[1:4]]
        assert ids == [-2, -3, -4], ids
        # 都是 builtin，且都不能删
        assert all(x["builtin"] for x in items[1:4])
        assert svc.delete(-3) is False

    def test_rule_list_splits_sentences(self):
        """要点清单：每句一条，原文一字不改。"""
        svc = self._svc()
        r = svc.apply("第一句。第二句！\n\n第三句？", prompt_id=-3)
        assert r["mode"] == "rule"
        lines = [ln for ln in r["text"].split("\n") if ln.strip()]
        assert len(lines) == 3, r["text"]
        assert all(ln.startswith("- ") for ln in lines), r["text"]
        for mark in ("第一句", "第二句", "第三句"):
            assert mark in r["text"]

    def test_rule_sections_promotes_short_first_sentence(self):
        """分节整理：短首句提成 ## 小标题，内容原样保留。"""
        svc = self._svc()
        src = "第一段开头一句。后面还有一些解释性内容。\n\n第二段也来了。尾句。"
        r = svc.apply(src, prompt_id=-4)
        assert r["mode"] == "rule"
        assert "## 第一段开头一句" in r["text"]
        assert "后面还有一些解释性内容。" in r["text"]
        assert "第二段也来了" in r["text"]

    def test_rule_sections_falls_back_to_numbered(self):
        """分节整理：首句太长（不像标题）时用「第 N 节」兜底。"""
        svc = self._svc()
        long_src = (
            "这一句话非常非常长而且中间没有句号所以不适合当标题用吧还得再长一点才行"
            "这样肯定超过二十四个字了。"
        )
        r = svc.apply(long_src, prompt_id=-4)
        assert "## 第 1 节" in r["text"][:20], r["text"][:40]

    def test_create_and_delete(self):
        svc = self._svc()
        created = svc.create("我的排版", "请整理成条目")
        assert created["name"] == "我的排版"
        assert any(x["id"] == created["id"] for x in svc.list())
        assert svc.delete(created["id"]) is True
        assert not any(x["id"] == created["id"] for x in svc.list())

    def test_duplicate_name_rejected(self):
        svc = self._svc()
        svc.create("重复名", "a")
        try:
            svc.create("重复名", "b")
        except ValueError:
            pass
        else:
            raise AssertionError("同名排版提示词应当被拒绝")

    def test_builtin_cannot_be_deleted(self):
        svc = self._svc()
        assert svc.delete(0) is False

    def test_apply_raw_keeps_text_verbatim(self):
        """v58：「无」= 不排版，原样返回、不调模型、不产生 layout_text。"""
        svc = self._svc()
        src = "分享\n被硬换行\n拆开的句子"
        r = svc.apply(src, prompt_id=0)
        assert r["ok"] is True
        assert r["mode"] == "none"
        assert r["text"] == src
        assert r["stats"]["before_chars"] == r["stats"]["after_chars"]

    def test_apply_custom_uses_rule_layout_not_model(self, monkeypatch):
        """v62：排版不再调用本地大模型 —— 自定义模板也走规则排版（秒级）。"""
        svc = self._svc()
        tpl = svc.create("自定义规则", "整理段落")

        class FakeAI:
            def complete_text(self, instruction, text, **kwargs):
                raise AssertionError("v62 起排版不允许再调用模型")

        import app.providers.ai_service as ai_mod

        monkeypatch.setattr(ai_mod, "get_ai_service", lambda: FakeAI())
        r = svc.apply("原文一段。原文二段。", prompt_id=tpl["id"])
        assert r["ok"] is True
        assert r["mode"] == "rule"
        assert r["text"] == "原文一段。原文二段。"


class TestLayoutApi:
    """排版提示词的 HTTP 接口。"""

    @pytest.fixture(autouse=True)
    def _isolated_home(self, monkeypatch):
        monkeypatch.setenv("SECOND_BRAIN_HOME", tempfile.mkdtemp())
        yield
        from app.core.db import reset_db

        reset_db()
        from app.core import config as _cfg

        _cfg.store._config = None

    def _client(self):
        from fastapi.testclient import TestClient

        from app.main import app

        return TestClient(app, base_url="http://127.0.0.1")

    def test_list_has_builtin(self):
        c = self._client()
        d = c.get("/api/workbench/layout-prompts").json()
        assert any(x["builtin"] for x in d["prompts"])

    def test_create_delete_flow(self):
        c = self._client()
        r = c.post("/api/workbench/layout-prompts", json={"name": "X", "body": "b"})
        assert r.status_code == 200
        pid = r.json()["prompt"]["id"]
        assert c.delete(f"/api/workbench/layout-prompts/{pid}").status_code == 200

    def test_apply_rejects_empty_text(self):
        c = self._client()
        r = c.post("/api/workbench/layout/apply", json={"text": "  "})
        assert r.status_code == 400

    def test_apply_raw_ok(self):
        """v58：内置「无」不排版（mode=none，文本原样返回）。"""
        c = self._client()
        src = "分享\n正文内容"
        r = c.post(
            "/api/workbench/layout/apply",
            json={"text": src, "prompt_id": 0},
        )
        assert r.status_code == 200
        assert r.json()["text"] == src
        assert r.json()["mode"] == "none"

    def test_select_layout_prompt_persists(self):
        """v56：选中的提示词持久化到配置，重启后自动排版能读到。"""
        c = self._client()
        r = c.post("/api/settings/layout-prompt", json={"prompt_id": 5})
        assert r.status_code == 200
        assert r.json()["layout_prompt_id"] == 5
        s = c.get("/api/settings").json()
        assert s["collect"]["layout_prompt_id"] == 5
