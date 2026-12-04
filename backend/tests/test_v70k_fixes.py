"""v70k 六条修复的回归测试。"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
FE = BACKEND_DIR.parent / "frontend" / "src"


def _read(rel: str) -> str:
    return (FE / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- ① AI 接口面板
def test_ai_panel_uses_existing_api_name() -> None:
    """`settingsApi.getAiProfileList` 不存在，实际是 `getAiProfiles`。

    用户报「读取接口失败：ce.getAiProfileList is not a function」。
    这类"改名了但调用方没跟上"的问题，只有静态检查抓得住。
    """
    client = _read("api/client.js")
    assert "getAiProfiles:" in client, "client.js 里没有 getAiProfiles"
    assert "getAiProfileList:" not in client, "client.js 不应有 getAiProfileList"

    panel = _read("components/AiProfilePanel.vue")
    assert "getAiProfileList" not in panel, (
        "AiProfilePanel 还在调不存在的 getAiProfileList —— 会报 is not a function"
    )
    assert "getAiProfiles()" in panel


# ---------------------------------------------------------------- ② 候选区刷新
def test_candidate_list_resubscribes() -> None:
    """候选区必须能刷新，否则 AI 总结完它还留着那条。

    用户报「ai总结完的文件要从候选区移到核准区，但候选区的文件还在」。
    根因：`loadCandidates()` 只在 onMounted 调一次，之后再没刷新过。
    """
    src = _read("views/process/ParseSection.vue")
    assert "loadCandidates()" in src, "候选区没有加载"
    assert "onDataChanged" in src, "候选区没有订阅数据变化 —— 总结完不会刷新"
    assert "onUnmounted" in src, "订阅要退订，否则组件卸载后还在拉"


def test_candidate_whitelist_excludes_summarized() -> None:
    """候选区只认 raw_ready / ready_to_parse，不能含 pending_review。"""
    src = _read("composables/review/useParsePanel.js")
    assert "new Set(['raw_ready', 'ready_to_parse'])" in src, (
        "候选区白名单被改了 —— 总结完的条目会继续留在候选区"
    )


# ---------------------------------------------------------------- ④ 保存 vs 入库
def test_original_save_does_not_create_note() -> None:
    """「保存」只能落本地草稿，不许直接写库。

    用户 2026-11-23：「编辑里面的【保存】按钮逻辑改为保存文件状态，而不是入库」。
    """
    view = _read("views/OriginalView.vue")
    assert (
        'del="saveLocalDraft()"' in view
        or '@save="saveLocalDraft()"' in view
        or '@save="onSaveDraft()"' in view
    ), "ContentEditor 的 @save 必须绑到 saveLocalDraft（或其仍调用它的包装），而不是入库函数"
    # v71ap：包装函数必须仍先存本地草稿
    if '@save="onSaveDraft()"' in view:
        assert "function onSaveDraft()" in view and "saveLocalDraft()" in view
    # 入库必须是独立函数，且在按钮上触发
    assert "saveDraftNote" in view, "没有独立的入库函数"
    assert "稿件入库" in view, "「编辑」左边没有【稿件入库】按钮"

    draft = _read("composables/origDraft.js")
    assert "localStorage.setItem" in draft, "草稿没有落 localStorage"


def test_original_note_commit_writes_c_layer() -> None:
    """入库才写 C 层（notesApi.create）。"""
    draft = _read("composables/origDraft.js")
    assert "notesApi.create" in draft, "入库没有调用 notesApi.create"


# ---------------------------------------------------------------- ⑤ 图谱面板折叠
def test_graph_controls_collapsible() -> None:
    """图谱调节面板要能隐藏（用户要求，滑块挡住画布）。"""
    src = _read("components/graph/GraphControls.vue")
    assert "collapsed" in src, "面板没有折叠状态"
    assert "gctl-fold" in src, "没有折叠把手"


# ---------------------------------------------------------------- ⑥ 僵尸记录
def test_dead_record_not_treated_as_duplicate() -> None:
    """源文件已删的僵尸记录不能被判「已存在」。

    用户报：「源文件已被删除的任务，这里显示已存在，逻辑有问题」。
    实测他库里 id=3/5 的 md 已缺失，但 source_url 占着 → 永远采不进来。

    v70ap：判定逻辑搬到了 `services/ingest/dedupe.py`（批次 6 第 2 步），
    所以断言位置跟着搬 —— 但**强度提高**：原来只查 `ingest_service.py`
    里有没有那一行字符串，现在同时要求
      ① 判定层真的调了 `record_alive`（不是把死记录当成命中），
      ② `submit()` 真的走判定层（否则判定写了也没人调），
      ③ 死记录的复活逻辑还在。
    """
    dedupe_src = (
        BACKEND_DIR / "app" / "services" / "ingest" / "dedupe.py"
    ).read_text(encoding="utf-8")
    assert "record_alive" in dedupe_src, "判定层没有活记录判定"
    # 必须真的"活才返回命中"，而不是查到了就算
    assert "return entry if record_alive(entry) else None" in dedupe_src, (
        "命中死记录时没有判活 —— 死记录会被当成「已存在」"
    )

    ingest_src = (BACKEND_DIR / "app" / "services" / "ingest_service.py").read_text(
        encoding="utf-8"
    )
    # `submit()` 必须真的走判定层 —— 判定写了没人调等于没写
    assert "dedupe.evaluate(" in ingest_src, (
        "submit() 没有调用 dedupe.evaluate —— 判定层形同虚设"
    )
    # 死记录要能复活，不能撞唯一约束后静默返回 None
    assert "原地复活" in ingest_src or "UPDATE items SET platform" in ingest_src, (
        "死记录撞唯一约束后没有复活逻辑 —— 采集会静默失败"
    )


# ---------------------------------------------------------------- ② 核准区标题
def test_review_lists_have_readable_title() -> None:
    """核准区三个列表都要带 display_title（否则显示哈希）。"""
    src = (BACKEND_DIR / "app" / "services" / "review_service.py").read_text(
        encoding="utf-8"
    )
    assert "_decorate_title" in src, "没有给核准区补可读标题"
    assert src.count("return self._decorate_title(rows)") >= 3, (
        "pending / manual / ai_failed 三个列表都要补标题"
    )

    card = _read("views/process/ReviewCard.vue")
    assert "display_title" in card, "核准卡没有优先用 display_title"
