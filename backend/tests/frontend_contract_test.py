"""前端 ↔ 后端 契约测试。

**为什么需要这个文件**：
v30 的控件审计发现「采集区点入库永远失败」，根因是
前端 `collectApi.submit({entries: [...]})` 与 client.js 里的
`submit(entries, forceSimilar)` 签名不一致 → 请求体被包成
`{entries: {entries: [...]}}` → 后端 422「Input should be a valid list」。

同类 bug 的特征：
- 前端 HTTP 200/422，页面看起来"点了没反应"；
- 原有 5 个测试套件**全绿**（它们只打后端，不碰前端 payload）。

所以这里做一件它们都不做的事：
**静态解析前端源码里构造的 payload 字段名，与后端 Pydantic 模型的字段比对。**

字段对不上 → 直接失败，不等到运行时才 422。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_SRC = BACKEND_DIR.parent / "frontend" / "src"
sys.path.insert(0, str(BACKEND_DIR))


def _read(rel: str) -> str:
    path = FRONTEND_SRC / rel
    if not path.exists():
        raise AssertionError(f"前端源码不存在：{path}")
    return path.read_text(encoding="utf-8")


def _read_containing(call: str) -> tuple[str, str]:
    """在整个前端源码里找包含某个**调用**的文件，返回 (相对路径, 源码)。

    v41 的教训：以前用例把路径写死（`views/ProcessView.vue`），
    把核准逻辑抽到 composable 之后，明明 payload 一个字没改，
    测试却报 `ValueError: substring not found`。
    **契约测试关心的是 payload 字段，不该关心代码放在哪个文件。**
    这里改成按调用点定位，以后再搬文件也不会假失败。
    """
    for path in sorted(FRONTEND_SRC.rglob("*")):
        if path.suffix not in (".vue", ".js", ".ts"):
            continue
        text = path.read_text(encoding="utf-8")
        if call in text:
            return str(path.relative_to(FRONTEND_SRC)), text
    raise AssertionError(f"前端源码里找不到调用 {call}")


def _model_fields(model_name: str) -> set[str]:
    """取后端 Pydantic 模型的字段名集合。"""
    from app.api.routes import collect, notes, review, workbench

    for mod in (collect, notes, review, workbench):
        model = getattr(mod, model_name, None)
        if model is not None:
            return set(model.model_fields.keys())
    raise AssertionError(f"找不到后端模型 {model_name}")


def _payload_keys_after(src: str, call: str) -> set[str]:
    """取 `xxxApi.yyy({ ... })` 调用里对象字面量的顶层 key。

    要同时认得两种写法：
      { title: x, body: y }        显式 key
      { title: x, body }           ES6 简写（key = 变量名）
    """
    idx = src.index(call)
    # 从调用处找到配平的 { }
    start = src.index("{", idx)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                block = src[start : i + 1]
                break
    else:
        raise AssertionError(f"{call} 的对象字面量没配平")

    # 顶层 key：depth == 1 时，形如 `key:` 或 `key` 后跟 `,` / `}`
    keys: set[str] = set()
    d = 0
    token = re.compile(
        r"[{}]|\[\s*([A-Za-z_][A-Za-z0-9_]*)\s*\.\.\.\s*\]"  # 展开：[...x]
        r"|([A-Za-z_][A-Za-z0-9_]*)\s*:"                          # 显式 key
        r"|([A-Za-z_][A-Za-z0-9_]*)\s*(?=[,}])"                  # 简写 key
    )
    for m in token.finditer(block):
        tok = m.group(0)
        if tok == "{":
            d += 1
            continue
        if tok == "}":
            d -= 1
            continue
        if d != 1:
            continue
        if m.group(1):      # [...spread]
            keys.add(m.group(1))
        elif m.group(2):    # key:
            keys.add(m.group(2))
        elif m.group(3):    # 简写 key
            keys.add(m.group(3))
    return keys


class TestFrontendContract:
    """前端 payload 字段必须与后端请求模型一致。"""

    def test_collect_submit_payload_matches_model(self):
        """采集区入库：entries 必须是**数组**（不是被包了双层）。"""
        backend_fields = _model_fields("SubmitRequest")
        assert "entries" in backend_fields

        _, src = _read_containing("collectApi.submit(")
        keys = _payload_keys_after(src, "collectApi.submit(")
        assert keys, "没解析到 collectApi.submit 的 payload 字段"

        # 请求体顶层必须只有后端认识的字段
        extra = keys - backend_fields
        assert not extra, (
            f"采集区入库 payload 有后端不认识的字段 {extra}；"
            f"后端 SubmitRequest 只接受 {sorted(backend_fields)}"
        )
        assert "entries" in keys, f"采集区入库 payload 缺 entries：{keys}"

    def test_client_submit_signature_matches_caller(self):
        """client.js 的 submit 签名必须与调用方传参形态一致。

        回归背景：老签名 `submit(entries, forceSimilar)`，
        调用方传了 `{entries: [...]}` → 双层包裹 → 422。
        """
        src = _read("api/client.js")
        m = re.search(
            r"submit:\s*\(([^)]*)\)\s*=>\s*api\.post\(\s*'/api/collect/submit'\s*,\s*([^)]+)\)",
            src,
        )
        assert m, "client.js 里找不到 collectApi.submit 的定义"

        params, body_expr = m.group(1).strip(), m.group(2).strip()

        # body 必须直接用参数（透传），不能是 {entries: <param>} 这种再包装
        assert params in body_expr, (
            f"submit 的请求体 {body_expr!r} 没直接透传参数 {params!r}；"
            "再包一层会让后端收到 {entries: {entries: [...]}} → 422"
        )

        _, caller = _read_containing("collectApi.submit(")
        keys = _payload_keys_after(caller, "collectApi.submit(")
        # 调用方传的应该是「entries 数组本身」或「整个请求体」，
        # 两种都不该出现"submit 里再包一层"
        assert "entries" in keys or keys == set(), keys

    def test_note_create_payload_matches_model(self):
        """原创区保存：正文字段名必须与 CreateNoteRequest 一致。

        回归背景：前端传 `content`，后端模型是 `body`
        → 正文被静默丢弃，存出来的 md 只有 frontmatter。
        """
        backend_fields = _model_fields("CreateNoteRequest")
        assert "body" in backend_fields

        _, src = _read_containing("notesApi.create(")
        keys = _payload_keys_after(src, "notesApi.create(")
        assert "title" in keys, keys
        assert "body" in keys, (
            f"原创区保存 payload 缺 body 字段：{keys}；"
            f"后端 CreateNoteRequest 接受 {sorted(backend_fields)}"
        )
        assert "content" not in keys, (
            "前端传了 content，后端 CreateNoteRequest 不认（正文会静默丢失）"
        )

    def test_review_confirm_payload_matches_model(self):
        """加工区确认入库：payload 字段必须与 ConfirmRequest 一致。"""
        backend_fields = _model_fields("ConfirmRequest")
        _, src = _read_containing("reviewApi.confirm(")
        keys = _payload_keys_after(src, "reviewApi.confirm(")
        extra = keys - backend_fields
        assert not extra, f"确认入库 payload 有后端不认识的字段 {extra}"
        assert "title" in keys and "tags" in keys, keys

    def test_fill_manuscript_payload_matches_model(self):
        """补写手稿：note_path 走请求体（路径里会被贪婪路由抢先命中）。"""
        backend_fields = _model_fields("ManuscriptIn")
        assert {"note_path", "manuscript"} <= backend_fields

        src = _read("api/client.js")
        m = re.search(r"fillManuscript:\s*\(([^)]*)\)\s*=>", src)
        assert m, "client.js 里找不到 fillManuscript"
        # 参数名是 path + manuscript，而后端模型要 note_path
        assert "note_path" in src, "client.js 没传 note_path"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))


def test_task_bar_states_are_real_item_statuses():
    """任务栏七组列出的 states 必须都是后端真实存在的 item 状态。

    v0.13 的教训：`collecting` 组写了 `states: ['extracting', 'asr']`，
    但 `asr` 是 **job kind**（任务类型），不是 item 状态 —— 后端
    STATUS_LABELS 里根本没有它。计数恒为 0，看不出错，正是「假开关」。
    这里用静态解析守住，避免以后再往里塞 job kind 或拼错的状态名。
    """
    from app.services.ingest_service import STATUS_LABELS

    # v71j 重构：`STAGES` 从 useGlobalTasks.js 抽到了 taskStages.js
    # （那个文件 728 行超了 700 硬上限，拆成独立纯逻辑模块）。
    # 这里跟着改来源；解析方式不变 —— 仍然只扫 `states:[...]` 字面量。
    src = _read("composables/taskStages.js")
    start = src.index("const STAGES")
    # 结尾用 `\n]` 定界（STAGES 是一个顶层数组字面量），
    # 不要再依赖后面某个变量的名字 —— 抽出文件后那几个变量也搬走了。
    end = src.index("\n]", start)
    block = src[start:end]

    used: set[str] = set()
    for group in re.findall(r"states:\s*\[([^\]]*)\]", block):
        used.update(re.findall(r"['\"]([\w_]+)['\"]", group))

    assert used, "没解析到任务栏的 states，测试本身失效了"
    unknown = used - set(STATUS_LABELS)
    assert not unknown, (
        f"任务栏引用了后端不存在的 item 状态：{sorted(unknown)}；"
        f"后端真实状态：{sorted(STATUS_LABELS)}"
    )


def test_no_import_of_nonexistent_config_symbols():
    """后端模块不能 from app.core.config import 不存在的名字。

    v0.14 的教训：`settings.py` 两处写 `from app.core.config import get_store`，
    但 config.py 只有模块级单例 `store` 和 `get_config()`。结果是：
      · 设置本地 ASR 模型目录 → 500（用户必踩）
      · 模型下载完成后刷新缓存 → ImportError 被 except 吞掉，界面显示旧值
    静态检查比运行时更早发现，且覆盖所有模块。
    """
    import ast

    from app.core import config as config_mod

    backend = FRONTEND_SRC.parent.parent / "backend"
    problems: list[str] = []
    for path in sorted((backend / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.module != "app.core.config":
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                if not hasattr(config_mod, alias.name):
                    problems.append(
                        f"{path.relative_to(backend)}:{node.lineno} "
                        f"import 了不存在的 {alias.name}"
                    )
    assert not problems, "配置模块引用错误：\n  " + "\n  ".join(problems)


def test_boot_scan_is_plain_callable():
    """启动索引刷新是 Thread(target=...) 用的，不能是 asynccontextmanager。

    v0.14 的教训：`_boot_scan` 被 `@asynccontextmanager` 装饰后，
    线程调用它只会创建一个上下文管理器对象，**函数体一次都不执行** ——
    用户要的「登录时自动刷新看板/周报索引」是假功能。
    """
    import inspect

    import app.main as main_mod

    fn = main_mod._boot_scan
    assert not inspect.isasyncgenfunction(fn), "不能是 async generator"
    assert callable(fn)
    # 装饰器包装出来的对象不是普通函数，线程调它不会执行函数体
    assert inspect.isfunction(fn), f"_boot_scan 被装饰器包成了 {type(fn)}"

def test_original_archive_suggest_payload_matches_backend():
    """原创区「生成建议」的 payload 字段必须和后端模型一致（v66）。

    以前这类 bug 的表现很轻：按钮点了、转圈、然后没有任何建议 ——
    因为字段名写错被 FastAPI 当默认值吃掉了（title=""、body=""），
    后端返回 400，前端只 toast 一句就过去了。
    """
    rel, src = _read_containing("archiveSuggest")
    assert "archive-suggest" in src, f"{rel} 没打到 /api/notes/archive-suggest"
    # 取 `archiveSuggest:` 之后到第一个 `}` 之间的对象字面量。
    # v71l：改成**跨行**解析 —— 加 timeout 参数时这行被拆成多行，
    # 原来"只在一行里找"的写法直接 StopIteration（测试比功能更脆）。
    idx = src.index("archiveSuggest")
    start = src.index("api.post", idx)
    brace = src.index("{", start)
    body_literal = src[brace : src.index("}", brace) + 1]
    sent = set(re.findall(r"(\w+)\s*:", body_literal))
    # 后端 Pydantic 模型字段
    from app.api.routes.notes import ArchiveSuggestRequest

    expect = set(ArchiveSuggestRequest.model_fields)
    assert sent == expect, f"字段不一致：前端 {sorted(sent)}，后端 {sorted(expect)}"


def test_adapter_panel_removed_from_stats_but_probe_kept():
    """v67：看板的「平台适配能力」已按用户要求移除，但后端 probe 接口保留。

    用户原话：「去掉平台适配能力模块」。

    这个面板是开发期用来诊断"某平台能不能抓到正文"的工具，日常使用没有价值，
    而且点一次「实测」就打一个外网请求。所以前端整块撤掉，组件文件删除。

    但 **后端 `/api/settings/adapters/probe` 必须保留**：排查采集问题
    （比如某平台改版导致抓不到正文）时还要用它，删了就只剩翻日志。
    """
    stats_view = (FRONTEND_SRC / "views" / "StatsView.vue").read_text(encoding="utf-8")
    tpl = stats_view.split("</script>", 1)[-1]
    # 只查**标签用法**：注释里会提到 AdapterPanel（说明为什么删掉），
    # 那是历史线索，不该当成"还在用"。
    assert "<AdapterPanel" not in tpl, (
        "StatsView 模板里还有 <AdapterPanel> —— 平台适配能力模块应已移除"
    )
    assert not (FRONTEND_SRC / "components" / "stats" / "AdapterPanel.vue").exists(), (
        "AdapterPanel.vue 应已删除（前端已无引用，留着只是死代码）"
    )

    # 后端能力保留：路由还在，仍然可诊断
    settings_src = (BACKEND_DIR / "app" / "api" / "routes" / "settings.py").read_text(
        encoding="utf-8"
    )
    assert "adapters/probe" in settings_src, (
        "后端 probe 接口被误删：排查「某平台抓不到正文」时还要用它"
    )


def test_vault_tree_response_is_unpacked() -> None:
    """`/api/workbench/vault-tree` 返回 `{tree: [...]}`，前端必须取 `.tree`。

    v67 踩的坑：`workbenchApi.vaultTree()` 直接 `return api.get(...)`，
    而 `api.get` **不会**自动取包裹里的字段，于是 HomeView 拿到了
    `{tree: [...]}` 这个**对象**，塞进期望数组的 `tree` prop →
    组件里 `props.tree.filter(...)` 得到空 → 文件树永远显示「库还是空的」。

    现象很像"扫盘坏了"，其实是少取了一层。这条用例静态钉住解包写法。
    """
    src = (FRONTEND_SRC / "views" / "HomeView.vue").read_text(encoding="utf-8")
    # 必须出现对 .tree 的取值，或者显式判断 Array.isArray
    assert ".tree" in src or "Array.isArray" in src, (
        "HomeView 没有解包 vault-tree 的 {tree: ...} —— 文件树会永远为空"
    )


def test_ai_chain_panel_methods_exist_and_panel_is_mounted() -> None:
    """v73：AiChainPanel 调的 settingsApi 方法必须真存在，且面板有入口。

    面板原来调用不存在的 `getProviders()`，一挂载就 TypeError 被 catch
    吞成空白；写好了却没有任何页面挂载，用户根本找不到 AI 配置入口。
    """
    panel = (FRONTEND_SRC / "components" / "stats" / "AiChainPanel.vue").read_text(
        encoding="utf-8"
    )
    assert "getProviders" not in panel, "getProviders 在 client.js 里不存在"
    # v58：收敛后不该再出现旧的三套配置入口
    for gone in ("getAiKey", "saveAiKey", "switchProvider", "OpenAI 兼容端点"):
        assert gone not in panel, f"面板仍残留已废弃的「{gone}」"
    client = (FRONTEND_SRC / "api" / "client.js").read_text(encoding="utf-8")
    import re

    for method in set(re.findall(r"settingsApi\.(\w+)\(", panel)):
        assert re.search(rf"\b{method}\s*:", client), (
            f"AiChainPanel 调用的 settingsApi.{method} 在 client.js 里不存在"
        )
    # 两处挂载：设置页 + 加工区抽屉
    general = (FRONTEND_SRC / "views" / "manage" / "ManageGeneral.vue").read_text(
        encoding="utf-8"
    )
    parse = (FRONTEND_SRC / "views" / "process" / "ParseSection.vue").read_text(
        encoding="utf-8"
    )
    assert "<AiChainPanel />" in general, "设置页必须能进 AI 配置"
    assert "<AiChainPanel />" in parse, "加工区必须能就地配置接口"
    assert "配置接口" in parse and "SettingsDrawer" in parse
    assert "apiConfigOpen" in parse


def test_four_layer_tree_layers_are_labeled() -> None:
    """四层树必须把目录名映射成「A 层 · 原素材」这种展示名。

    用户要求「要包含 a/b/c/d 层」。如果只显示 `01_Inbox` / `_reports`
    这种内部目录名，用户看不出"这是第几层"，等于需求没做到。
    """
    src = (FRONTEND_SRC / "components" / "FileTreeFourLayers.vue").read_text(encoding="utf-8")
    for needle in ("A 层", "B 层", "C 层", "D 层"):
        assert needle in src, f"四层树缺少 {needle} 的展示名"
    # 映射必须真的挂到节点上（递归组件读 node.label）
    assert "label: lv.label" in src, (
        "根节点没有挂 label —— 树上会显示 01_Inbox 而不是「A 层 · 原素材」"
    )


def test_refresh_is_read_only_no_requeue() -> None:
    """v73：点「刷新」只拉数据，不能再悄悄 requeue 任务。"""
    src = (FRONTEND_SRC / "composables" / "useGlobalTasks.js").read_text(encoding="utf-8")
    start = src.index("refresh: async () => {")
    body = src[start : start + 400]
    assert "workbenchApi.refresh()" not in body, "refresh 仍在调会改数据的后端端点"
    assert "await pollAll()" in body, "refresh 不再拉数据"

    bar = (FRONTEND_SRC / "components" / "GlobalTaskBar.vue").read_text(encoding="utf-8")
    assert "@click=\"togglePop(c.key)\"" in bar, "任务条 chip 没有点击展开浮层"
    assert "@mouseenter=\"openPop(c.key)\"" in bar, "桌面 hover 路径不能删"


def test_status_colors_have_no_hardcoded_fallback() -> None:
    """v73：状态色必须走 CSS 变量，不能各写各的 fallback。"""
    for f in (FRONTEND_SRC).rglob("*"):
        if f.suffix not in (".vue", ".css"):
            continue
        text = f.read_text(encoding="utf-8")
        assert "var(--err" not in text, f"{f} 用了未定义的 --err"
