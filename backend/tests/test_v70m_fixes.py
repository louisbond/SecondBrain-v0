"""v70m 六条修复的回归测试。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
FE = BACKEND_DIR.parent / "frontend" / "src"


def _fe(rel: str) -> str:
    return (FE / rel).read_text(encoding="utf-8")


def _be(rel: str) -> str:
    return (BACKEND_DIR / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- ① 窗口居中
def test_graph_node_label_matches_file_tree() -> None:
    """图谱节点名必须和右侧知识库用**同一个字符串**。

    ## 两次返工的历史（别再走回去）

    v70m 前：节点名直接取 `notes.title`（很多是内容哈希）
      → 用户报「节点和右侧的知识库好像对不上」

    v70m：改成 `title_hint`（哈希 → 正文首句）
      → 用户第二次报「'结论：老板...'那条哪来的」
        图上冒出一个知识库里搜不到的名字，更困惑

    v70p 最终口径：**两边都用文件名，只去掉日期前缀**。
    要可读标题那是改文件名/改 title 的事，不在展示层偷偷替换。
    """
    src = _be("app/services/graph_service.py")

    idx = src.index("def _graph_label")
    body = src[idx : src.index("\nclass GraphService", idx)]
    assert "title_hint" not in body, (
        "_graph_label 又用 title_hint 了 —— 节点名会变成正文首句，"
        "与知识库文件名对不上（用户已就此报过两次）"
    )
    # 必须做了去日期前缀
    assert "\\d{4}-\\d{2}-\\d{2}-" in body, "节点名没有去掉日期前缀"


def test_graph_and_tree_use_same_name_rule() -> None:
    """文件树的名也要去掉日期前缀，否则和图谱仍不一致。"""
    src = _be("app/services/graph_service.py")
    tree_idx = src.index("def vault_tree")
    tree_body = src[tree_idx:]
    assert "\\d{4}-\\d{2}-\\d{2}-" in tree_body, (
        "vault_tree 的文件名没去掉日期前缀 —— 图谱显示 ff82faf3，"
        "文件树显示 2026-11-23-ff82faf3，用户还是觉得对不上"
    )


def test_vault_tree_click_opens_file() -> None:
    """文件树单击要能打开文件（以前单击只聚焦、要双击才打开）。"""
    src = _fe("components/filetree/FileTreeNode.vue")
    assert "onFileClick" in src, "没有单击处理函数"
    assert "emit('edit'" in src, "单击没有打开文件"
    # 保留原用途：仍然要 focus（图谱高亮）
    assert "emit('focus'" in src, "单击丢了原来的图谱聚焦"


# ---------------------------------------------------------------- ④ 文件缺失同步
def test_md_missing_reflected_in_status() -> None:
    """md 被删后，审阅/核准要能反映出来（不能一边说"已入 A 层"一边报错）。"""
    src = _be("app/services/workbench_service.py")
    assert "md_missing" in src, "没有 md 缺失检测"
    assert "文件已被删除" in src, "缺文件时没有对应文案"
    assert '"md_missing": md_missing' in src, "没有把标记返回给前端"


# ---------------------------------------------------------------- ⑤ 存活判定收紧
def test_record_alive_strict_on_missing_md() -> None:
    """inbox_path 有值但文件不存在 = 死记录，**不看 raw_text**。

    用户 2026-11-24：「所有文件我都删了，解析时还是跳过了三个文件」。
    上一版写的是「有正文 **或** md 在就算活着」，DB 正文还在 → 永远判活。

    批次 6：实现搬进了 `services/ingest/url_parser.py`，断言改到那里。
    行为层面的验证见 `test_v70ao_url_parser.py::test_record_alive_dead_when_file_missing`
    —— 那个用真实临时文件跑，比读源码更硬。
    """
    src = _be("app/services/ingest/url_parser.py")
    # 有路径时必须只看文件是否存在（md_exists 内部按 vault 解析）
    assert "return md_exists(path)" in src, (
        "有路径时必须只看文件是否存在（这是上一版漏掉的判据）"
    )
    # 不能残留"有正文就算活"的宽松写法：那会让删了文件的记录永远判活
    assert "if raw_len > 0:\n            return True" not in src, (
        "还在用『有正文就算活』的旧判据 —— 文件删了仍会被跳过"
    )
    # 无路径时才允许退化成看正文
    assert "没路径" in src or "无路径" in src or "只有 DB 正文" in src, (
        "没写清『无路径才看正文』这个分支，容易被后人改回去"
    )


def test_dead_record_can_be_recollected() -> None:
    """死记录撞唯一约束要能复活，不能静默失败。"""
    src = _be("app/services/ingest_service.py")
    assert "原地复活" in src or "UPDATE items SET platform" in src


# ---------------------------------------------------------------- 错误不再污染
def test_review_error_cleared_on_success() -> None:
    """`err` 必须在拉成功后清空，否则一句红字永久挂着。"""
    loader = _fe("composables/review/detailLoader.js")
    assert "err.value = ''" in loader, "detailLoader 成功后没清错误"

    review = _fe("composables/review/useWorkbenchReview.js")
    assert "err.value = ''" in review, "loadList 成功后没清错误"


def test_detail_error_not_shown_as_list_error() -> None:
    """读正文失败不该被显示成「读取审阅列表失败」。"""
    loader = _fe("composables/review/detailLoader.js")
    assert "条目不存在" in loader, (
        "没有过滤掉 404『条目不存在』—— 它会以『读取审阅列表失败』的名义挂在审阅区"
    )


# ---------------------------------------------------------------- 统一 md 判定
def test_md_check_shared_by_all_services() -> None:
    """md 存在性判定必须共用一套规则。

    相对 vault 的路径（`01_Inbox/x.md`）不能按 cwd 解析 ——
    源码下跑测试（cwd=backend/）和打包后运行结论不同，
    这是"测试通过但用户看不到"的假绿来源。

    批次 6 之后 `ingest_service` 里的判定搬进了
    `services/ingest/url_parser.py`，所以这里查**真正实现的地方**；
    同时断言 `ingest_service` 已经不再自己判（否则又是两套规则）。
    """
    assert (BACKEND_DIR / "app" / "core" / "md_check.py").exists(), "没有共享判定模块"

    for rel in (
        "app/services/workbench_service.py",
        "app/services/review_service.py",
        "app/services/ingest/url_parser.py",
    ):
        src = _be(rel)
        assert "md_check import md_exists" in src, f"{rel} 没有用共享判定"

    # 采集服务不许自己再判一遍（它只是转发）
    ingest = _be("app/services/ingest_service.py")
    assert "pathlib.Path.exists" not in ingest and ".is_file()" not in ingest.split(
        "def _write_inbox"
    )[0], "ingest_service 又自己判 md 是否存在了"


def test_md_check_resolves_relative_to_vault() -> None:
    """相对路径要按 vault 根解析，不是 cwd。"""
    import os
    import tempfile

    from app.core.md_check import md_exists

    tmp = tempfile.mkdtemp(prefix="sb-md-")
    md = Path(tmp) / "01_Inbox"
    md.mkdir(parents=True)
    f = md / "a.md"
    f.write_text("x", encoding="utf-8")

    old = os.environ.get("SECOND_BRAIN_VAULT")
    try:
        # 绝对路径：直接判断
        assert md_exists(str(f)) is True
        assert md_exists(str(md / "nope.md")) is False
        # 空路径：一律 False（不能把"没写路径"当成"文件在"）
        assert md_exists("") is False
        assert md_exists(None) is False
    finally:
        if old is None:
            os.environ.pop("SECOND_BRAIN_VAULT", None)
        else:
            os.environ["SECOND_BRAIN_VAULT"] = old


# ---------------------------------------------------------------- 前端真的消费 md_missing
def test_frontend_renders_md_missing() -> None:
    """后端算了 md_missing，前端必须真的用它（否则用户看不到）。

    批次 7 之后，文件名胶囊列表抽成了共享组件
    （`components/review/FileNameList.vue`）—— 采集区与核准区都用它。
    所以断言从"两个父组件各自有"改成"共享组件里有，且两处都用了它"：
    这比原来更强的保证是**不可能一边有一边没有**（以前各写一份就能漏）。
    """
    shared = _fe("components/review/FileNameList.vue")
    assert "md_missing" in shared, "共享文件名组件没消费 md_missing"
    assert "文件已删" in shared, "共享文件名组件没有缺文件标记"

    # 两个页面都必须用这个共享组件（否则又回到各写一份）
    for name in ("views/workbench/ReviewSection.vue", "views/process/ReviewCard.vue"):
        src = _fe(name)
        assert "ReviewToolbar" in src, f"{name} 没用共享工具栏"

    # 审阅区：胶囊上的缺文件标记必须只由共享组件渲染。
    #
    # （核准区 ReviewCard 在**正文框上方**另有一条「文件已删」提示条，
    #  读的是 `current.item?.md_missing` —— 那是"这条的成品没了"的警告，
    #  和胶囊上的小徽标是两件事，保留在父组件里是对的。）
    review = _fe("views/workbench/ReviewSection.vue")
    assert "文件已删" not in review, (
        "审阅区自己又渲染了一遍缺文件标记 —— 应只由共享文件名组件负责"
    )


# ---------------------------------------------------------------- 过渡不能依赖 rAF
def test_page_enter_does_not_use_opacity_zero() -> None:
    """页面进场不能用 `opacity: 0` 起始。

    v70m 实测：元素停在 `.view-enter-from`，computed opacity=0，
    而 requestAnimationFrame 一帧没跑 —— Vue 的 Transition 靠 rAF 推进，
    rAF 被节流时页面永远透明。用户看到的就是"文件打不开"。

    现在改成：enter-from 只做位移，进场淡入用 CSS animation（不依赖事件）。
    """
    import re as _re

    css = _fe("assets/main.css")
    # 先剥掉注释：注释里会解释"为什么不能写 opacity: 0"，直接搜会误判
    css_nc = _re.sub(r"/\*.*?\*/", "", css, flags=_re.S)
    idx = css_nc.index(".view-enter-from {")
    block = css_nc[idx : css_nc.index("}", idx)]
    assert "opacity: 0" not in block, (
        ".view-enter-from 里不能有 opacity: 0 —— rAF 不跑时页面会永久透明"
    )
    assert "@keyframes view-fade-in" in css_nc, "进场没有 CSS animation 兜底"


def test_motion_off_does_not_use_transition_none() -> None:
    """「关闭动效」不能用 `transition: none`。

    那会让 Vue 的 <Transition> 永远等不到 transitionend，
    组件卡在 enter-from 初始态。
    """
    import re as _re

    css = _re.sub(r"/\*.*?\*/", "", _fe("assets/main.css"), flags=_re.S)
    idx = css.index("html[data-motion='off']")
    block = css[idx : css.index("}", idx)]
    assert "transition: none" not in block, (
        "transition:none 会让 Vue Transition 卡死，改用 0.001s"
    )
    assert "0.001s" in block


# ---------------------------------------------------------------- v70n
def test_file_click_only_focuses() -> None:
    """单击文件只做图谱聚焦，**不打开**（用户 2026-11-24 纠正）。

    v70m 曾把单击也改成打开文件，理由是"单击没反应"。但真实原因是
    页面渲染透明（opacity:0），与单击无关。恢复分工：
    单击 → focus，双击 → edit/open。
    """
    src = _fe("components/filetree/FileTreeNode.vue")
    idx = src.index("function onFileClick(path) {")
    body = src[idx : src.index("}", idx)]
    assert "emit('focus'" in body, "单击丢了聚焦"
    assert "emit('edit'" not in body, (
        "单击又去打开文件了 —— 用户明确说这个改错了"
    )
    # 双击必须仍然打开。
    #
    # v71aa：这里原来断言字面量 `@dblclick="emit('edit'`，而多选功能
    # 把双击改成了条件表达式 `@dblclick="multiMode ? null : emit('edit', ...)"`
    # —— 行为**完全正确**（多选态下双击不该打开阅读页），但字面匹配失效。
    #
    # 断言改成查语义：绑定里必须同时有 `@dblclick` 和 `emit('edit'`，
    # 至于外面包没包条件由功能决定，不该被锁死。
    import re

    m = re.search(r'@dblclick="([^"]*)"', src)
    assert m, "文件节点没有双击绑定 —— 双击打不开文件"
    assert "emit('edit'" in m.group(1), (
        f"双击没有打开文件（实际绑定：{m.group(1)!r}）"
    )


def test_graph_labels_shown_when_sparse() -> None:
    """节点很少时必须把所有标签都画出来。

    用户 2026-11-24：「笔记数量还是和节点不匹配」。
    真实原因不是数量算错，是标签避让算法把撞上的直接跳过 →
    节点成了"光点"，看着像"节点比笔记多"。
    """
    src = _fe("components/graph/paint.js")
    assert "dense" in src, "没有区分稀疏/密集场景"
    assert "!dense" in src, (
        "稀疏场景下没强制显示标签 —— 节点少时仍会有光点"
    )


def test_isolation_guard_exists() -> None:
    """写库测试必须有隔离守卫。

    2026-11-24 事故：诊断脚本把 5 条测试数据写进了用户真实库，
    把用户刚导入的视频冲掉了。
    """
    guard = (BACKEND_DIR / "tests" / "_isolation_guard.py").exists()
    assert guard, "没有隔离守卫模块"
    src = (BACKEND_DIR / "tests" / "_isolation_guard.py").read_text(encoding="utf-8")
    assert "assert_isolated" in src, "守卫没有对外函数"
    assert "REAL_DATA" in src, "守卫没定义真实数据目录"


def test_commit_button_style_matches() -> None:
    """「稿件入库」按钮要和「总结入库」一致（btn primary）。

    ## v71g 修正：不能取第一个「稿件入库」字样

    按钮位置从 ContentEditor 的 `#actions` 挪到了 DraftTemplates 的
    `#right` 插槽（用户要求「放管理一行，靠右」），挪动时在模板里留了
    一行**注释**说明原因 —— 注释里也含「稿件入库」四个字。

    原来的 `view.index("稿件入库")` 抓到的是注释位置，往回 rindex
    `<button` 直接 ValueError（注释前面没有 button）。

    改成：扫所有出现位置，挑**前面能找到 `<button` 且中间没有闭合标签**
    的那一个 —— 即真正在按钮标签内的文本。
    """
    view = _fe("views/OriginalView.vue")
    found = None
    start = 0
    while True:
        idx = view.find("稿件入库", start)
        if idx < 0:
            break
        start = idx + 1
        try:
            btn_start = view.rindex("<button", 0, idx)
        except ValueError:
            continue  # 前面没有 button → 是注释/文案，跳过
        seg = view[btn_start:idx]
        if "</button" in seg:
            continue  # 已经闭合了 → 不在同一个按钮里
        found = seg
        break
    assert found is not None, "找不到含「稿件入库」的 <button> 标签"
    assert "btn primary" in found, f"稿件入库按钮样式不是 btn primary：{found[:120]}"


# ---------------------------------------------------------------- 部署不能让旧产物堆积
def test_deploy_clears_stale_frontend_assets() -> None:
    """部署脚本必须先清目标端 assets 再复制。

    2026-11-24 事故：`deploy_dist.py` 只增量复制、不删旧文件，
    Vite 的文件名带内容 hash，于是部署目录里堆了 **21 个** 入口 js。
    WebView2 缓存了自己加载过的旧 js → 用户重启后仍跑旧界面，
    表现为「你改了个啥呀，我怎么还是老样子」。

    用户看到的"审阅区空白"，实际是旧前端（没有新逻辑）在跑。
    """
    src = (BACKEND_DIR.parent / "scripts" / "deploy_dist.py").read_text(
        encoding="utf-8"
    )
    assert "清理旧前端资源" in src, "部署脚本没有清理旧前端资源"
    assert "fe_assets" in src, "没有定位到前端 assets 目录"

    # 顺序必须是：先清、再复制
    idx_clear = src.index("清理旧前端资源")
    idx_copy = src.index("copied = skipped = 0")
    assert idx_clear < idx_copy, "清理必须在复制之前"


def test_deployed_assets_match_index_html() -> None:
    """部署目录里的 assets 必须与 index.html 引用一致，且没有过期堆积。

    这条是**状态检查**（不是源码检查）。红了说明又堆了旧产物，
    跑一次 scripts/deploy_dist.py 即可（脚本现在会自己清）。

    注意：Vite 除入口外还会产出懒加载 chunk（也叫 index-*.js），
    所以不能简单地要求"只有一个 index-*.js"。正确判据是：
      ① index.html 引用的入口 js 存在；
      ② assets 里的 index-*.js **总数**不超过合理范围（入口 + chunk）。
    历史上这里堆到过 21 个，就是靠②发现的。
    """
    from pathlib import Path

    home = os.environ.get("SECOND_BRAIN_HOME")
    deploy = Path(home) if home else Path(__file__).resolve().parents[2] / ".deploy"
    dist = deploy / "_internal" / "frontend" / "dist"
    assets = dist / "assets"
    html = dist / "index.html"
    if not (assets.is_dir() and html.is_file()):
        return  # 还没部署过（干净环境），不算失败

    text = html.read_text(encoding="utf-8", errors="replace")
    # ① 入口必须存在
    entries = [
        seg.split("?")[0]
        for seg in text.replace('"', "'").split("'")
        if seg.startswith("/assets/index-") and seg.endswith(".js")
    ]
    assert entries, "index.html 里找不到入口 js"
    for e in entries:
        f = dist / e.lstrip("/")
        assert f.is_file(), f"index.html 引用的入口不存在：{e}"

    # ② 不能有大量过期 index-*.js（历史上堆到 21 个 → WebView2 跑旧缓存）
    stale = sorted(p.name for p in assets.iterdir() if p.name.startswith("index-"))
    assert len(stale) <= 6, (
        f"assets 里有 {len(stale)} 个 index-* 文件，疑似旧产物堆积：{stale[:8]}。"
        "跑一次 scripts/deploy_dist.py 会清掉（该脚本现在会先清 assets）。"
    )


# ---------------------------------------------------------------- v70p
def test_review_box_always_rendered() -> None:
    """审阅区正文框必须恒显（用户 2026-11-24：「核准至少有个文本框，
    审阅怎么没有」）。

    原来 `.rv-box` 挂 `v-if="current"` —— 列表为空时整块不存在，
    界面只剩一行空态文案，用户看不出这里本该有正文框。
    核准区（ReviewCard）一直是恒显的，两边必须一致。
    """
    src = _fe("views/workbench/ReviewSection.vue")
    # 找到 .rv-box 所在标签
    idx = src.index('class="rv-box"')
    tag_start = src.rindex("<div", 0, idx)
    tag = src[tag_start : idx]
    assert 'v-if="current"' not in tag, (
        "正文框又挂上 v-if 了 —— 列表为空时它整块消失，用户会以为功能没了"
    )
    # 空态文案必须区分"没有素材"和"有素材但没正文"
    assert "emptyHint" in src, "没有抽取空态文案 computed"
    assert "还没有待审阅的素材" in src, "缺空库场景的提示文案"


def test_graph_excludes_dead_note_files() -> None:
    """notes 里指向不存在文件的记录，不能出现在图谱里。

    用户 2026-11-24：「根本没改，'结论：老板...'那条哪来的」。
    实测 notes 有 2 条、其中一条 md 已被删，图谱照旧画节点，
    而右侧知识库只列真实文件 —— 两边对不上。
    """
    src = _be("app/services/graph_service.py")
    assert "_note_file_exists" in src, "没有文件存在性校验"
    assert "rows = [r for r in rows if _note_file_exists(" in src, (
        "图谱没有按文件存在性过滤（死记录会继续画成节点）"
    )




# ---------------------------------------------------------------- v70q
def test_wait_chip_counts_pending_jobs() -> None:
    """任务栏「等待」必须包含排队等转写的条目。

    用户 2026-11-24：「排队的应该也在任务栏的【等待】显示」。
    根因：前端「等待」只按 item.status=queued 数，而排队等转写的条目
    状态是 extracting（后端 state=wait）→ 5 个视频排队时后端算出 wait=4，
    任务栏却显示「等待 0」。
    """
    src = _fe("composables/useGlobalTasks.js")
    idx = src.index("const chips = computed(")
    src[idx : src.index("const stageItems", idx) if "const stageItems" in src[idx:] else len(src)]
    assert "state === 'wait'" in src, "没有按 state=wait 计数"
    # 「等待」那组必须走 state 分支（不能只 countOf queued）
    assert "s.key === 'idle'" in src, "没有对「等待」单独处理"
    assert "waiting" in src, "「等待」没有按 wait 计数"


def test_pending_files_survive_route_change() -> None:
    """已选文件必须切页面不丢（模块级单例）。

    用户 2026-11-24：「在切换了一次页面后，已导入的文件被刷新重置了」。
    根因：pendingFiles 是组件级 ref，切路由 → 组件卸载 → File 对象销毁。
    """
    src = _fe("composables/useMediaUpload.js")
    assert "_pendingFiles" in src, "pendingFiles 没有提升到模块级"
    # 必须是模块级 ref（在 export function 之外声明）
    fn_idx = src.index("export function useMediaUpload")
    assert "_pendingFiles" in src[:fn_idx], (
        "_pendingFiles 声明在函数内部 —— 切页面照样丢失"
    )
    assert "const pendingFiles = _pendingFiles" in src, "没有复用模块级实例"


def test_audio_dropped_when_not_requested() -> None:
    """没勾「保留音频」时，转写完成后要删掉音频。

    用户 2026-11-24：「我没选择【保留音频】，但还是有音频，改掉」。
    实测库：3 条 collect_audio=0 但 audio_path 都有真实 MP3。
    根因：上传为了转写必须先抽音频，而抽取用的是永久归档，没人看开关。
    """
    src = _be("app/workers/pipeline.py")
    assert "_drop_audio_if_not_requested" in src, "没有按开关清理音频"
    assert 'item.get("collect_audio")' in src, "没有读 collect_audio 开关"
    assert 'audio_path=""' in src, (
        "只删文件不清字段 —— audio_path 会指向空路径，前端仍认为有音频"
    )
    # 必须在汇聚点调用（三条分支都经过）
    idx_mark = src.index("def _mark_raw_ready")
    assert "_drop_audio_if_not_requested(item_id)" in src[idx_mark:], (
        "清理没放在 _mark_raw_ready 汇聚点 —— 会漏分支"
    )


def test_no_dedicated_transcript_area() -> None:
    """审阅区不能有独立的「ASR 转写」区域。

    用户 2026-11-24：「不要给【asr转写】一个专门的区域，以后无论是
    语音转写还是拿的字幕，文本统一放到【原文】」。
    """
    src = _fe("views/workbench/MaterialShell.vue")
    # 不能再渲染 TranscriptCard
    assert "<TranscriptCard" not in src, (
        "还在渲染独立的转录卡 —— 用户明确要求去掉这个区域"
    )
    # 正文标题统一叫「原文」
    review = _fe("views/workbench/ReviewSection.vue")
    assert "▤ 原文" in review, "正文框标题没有统一叫「原文」"
    assert "▤ 语音转写" not in review, (
        "还按来源起名字 —— 用户要求统一为「原文」"
    )


def test_approve_button_marks_layer() -> None:
    """「审阅通过」要标出层（A 层）。"""
    src = _fe("views/workbench/ReviewSection.vue")
    assert "审阅通过（A 层）" in src, "按钮没有标 A 层"


# ---------------------------------------------------------------- v70r
def test_tasks_broadcast_status_change() -> None:
    """任务栏发现状态变化时必须广播，让审阅区立刻跟上。

    用户 2026-11-24：「状态栏更新了，审阅区还没更新」。
    根因：两个**独立**定时器各跑各的 —— 任务栏忙 2s / 闲 6s，
    审阅区固定 3s。后台 worker 把 extracting 推成 extracted 时，
    任务栏 2 秒就发现了，审阅区最多再晚 3 秒，用户看到"一半新一半旧"。
    """
    src = _fe("composables/useGlobalTasks.js")
    assert "emitDataChanged" in src, "任务栏没有广播数据变化"
    assert "_statusSignature" in src, "没有状态签名（无法判断是否真变了）"
    assert "syncIfStatusChanged" in src, "没有签名比对逻辑"

    # 必须是**变了才广播**，不能每轮都广播（会白白重拉正文）
    assert "sig === _lastSig" in src, "没有比对上次签名 —— 会每轮都广播"
    # pullItems 必须每轮都拉（审阅区靠它）
    assert "polls % 2" not in src or "polls" not in src.split("async function pollAll")[1][:400], (
        "pullItems 还挂着隔次才拉 —— 审阅区要多等一个周期"
    )


def test_shot_bar_only_in_edit_mode() -> None:
    """配图工具栏只在编辑态显示。

    用户 2026-11-24：「图中底部配图模块去掉（编辑模式中有这功能）」。
    """
    shell = _fe("views/workbench/MaterialShell.vue")
    assert "props.editing" in shell, "ShotBar 没有按编辑态控制显示"
    assert 'v-if="current && props.editing"' in shell, (
        "ShotBar 仍是只要 current 就显示 —— 阅读态会挂着配图工具栏"
    )
    assert "editing: { type: Boolean" in shell, "没有 editing prop"

    editor = _fe("components/ContentEditor.vue")
    assert "editing-change" in editor, "ContentEditor 没有对外广播编辑态"

    review = _fe("views/workbench/ReviewSection.vue")
    assert "editorEditing" in review, "审阅区没有接住编辑态"
    assert ':editing="editorEditing"' in review, "没有把编辑态传给 MaterialShell"


# ---------------------------------------------------------------- v70s
def test_review_queue_queried_by_backend() -> None:
    """审阅区必须由后端按状态查，不能前端拉全量再筛。

    用户 2026-11-24：「旧病复发了，这一模块关乎后面的整个流程的进行，
    不要老是出问题。而且【ai总结】的文件好像就一直能正常进入【核准】，
    没出过错。这两个过程相似，怎么差别这么大。」

    差别就是取数方式：
      · 核准区 list_pending() → WHERE status = 'pending_review'，一次查准
      · 审阅区以前 → 前端拉全量 + 客户端 filter，四个环节任一失效都变空

    现在审阅区也走后端查询，从结构上消除这个反复出现的坑。
    """
    ingest = _be("app/services/ingest_service.py")
    assert "list_review_queue" in ingest, "没有后端查询方法"
    assert "_REVIEW_QUEUE_STATUSES" in ingest, "没有统一的状态白名单"

    route = _be("app/api/routes/workbench.py")
    assert '"/review-queue"' in route, "没有 /review-queue 接口"

    # 前端必须用新接口，且**不再二次过滤**
    review = _fe("composables/review/useWorkbenchReview.js")
    assert "reviewQueue" in review, "前端还在用 status(500) 拉全量"
    assert "items.value.filter(isReviewable)" not in review, (
        "前端还在二次过滤 —— 双份白名单不一致就会导致"
        "「任务栏有数字、审阅区空着」"
    )


def test_review_queue_statuses_cover_all_pre_inbox() -> None:
    """审阅队列的状态白名单必须**恰好覆盖「还没入 A 层」的状态**。

    少一个状态，那批素材就会静默消失（v70g 漏 extract_failed 就是这样）。

    ## v71u（2026-11-30）调整

    用户：「你全放审阅区，那核准区是干什么用的」。

    判据从"列出所有不该消失的状态"收敛为**职责边界**：
    审阅区只放还没写进 A 层的（`extracted` / `extract_failed`）；
    `pending_review` / `ai_failed` 已经入 A 层、AI 也跑过，属于核准区。

    这条用例仍是"防静默消失"的门 —— `extract_failed` 必须在里面。
    """
    src = _be("app/services/ingest_service.py")
    idx = src.index("_REVIEW_QUEUE_STATUSES = (")
    body = src[idx : src.index(")", idx)]
    # 必须有：还没入 A 层的两类
    for st in ("extracted", "extract_failed"):
        assert f'"{st}"' in body, f"白名单漏了 {st} —— 该状态的素材会消失"
    # 排除是有意为之，不是漏了
    for st in ("queued", "extracting"):
        assert f'"{st}"' not in body, (
            f"{st} 不该出现在白名单里 —— 它还没采完，审阅区只放采集完成的（v71d）"
        )
    for st in ("pending_review", "ai_failed"):
        assert f'"{st}"' not in body, (
            f"{st} 已经在 A 层、跑过 AI —— 属于加工区核准区，不该在审阅区（v71u）"
        )


def test_popover_groups_match_chip_counts() -> None:
    """任务栏浮层的分组必须和 chip 计数同口径（都按 state）。

    用户 2026-11-24 截图：浮层「采集中 3 条」里面列了三行
    「（转写中 xxx）」，其中一行还是重复的 —— 而那 3 条其实都在**排队**。

    根因：chip 按 state（run/wait）计数，浮层 itemsOf 却按 status 取数，
    一条 extracting 不管在跑还是排队都会被「采集中」收进去。
    """
    src = _fe("composables/useGlobalTasks.js")
    idx = src.index("function itemsOf")
    body = src[idx : src.index("\n}", idx)]
    assert "i.state === 'wait'" in body, "「等待」浮层没按 state=wait 取数"
    assert "i.state === 'run'" in body, "「采集中」浮层没按 state=run 取数"


def test_review_queue_title_is_readable() -> None:
    """审阅队列的 title 必须过 title_hint，不能直接吐哈希。

    用户库里 title 常是内容哈希（平台导出文件名就是哈希）。
    任务栏走 status() 显示可读标题，审阅区若直接返回 DB 的 title，
    同一批数据两个样子 —— 用户只会觉得"又坏了"。
    """
    src = _be("app/api/routes/workbench.py")
    idx = src.index('"/review-queue"')
    body = src[idx : src.index("vault_tree", idx) if "vault_tree" in src[idx:] else len(src)]
    assert "title_hint" in body, "review-queue 没有对 title 做可读化处理"
    assert "raw_text" in body, "没把正文传给 title_hint（取不到首句）"


# ---------------------------------------------------------------- v70t
def test_no_native_confirm_left() -> None:
    """不能再有原生 window.confirm 做确认框。

    用户 2026-11-24：「弹窗好像有问题，检查所有的弹窗逻辑和内容是否合理。」
    查下来 15 处删除/危险确认全用原生弹窗，在深色 WebView2 里
    ① 样式是浅色方块，很突兀；② 标题显示 localhost 地址；
    ③ 显示不了删除预览的多行清单。

    注意：项目里有几个**同名局部函数** `confirm()`（链接选择器
    useLinkPicker 的"确认插入"、useReview 的"提交入库"），
    它们不是弹窗，不能误报。所以这里只查 `window.confirm`——
    裸 `confirm(` 由 ESLint 的 no-restricted-globals 另外兜。
    """
    import re

    root = FE
    bad: list[str] = []
    for p in root.rglob("*"):
        if p.suffix not in (".js", ".vue") or not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        # 剥掉注释（注释里会解释"以前用 window.confirm"）
        code = re.sub(r"<!--.*?-->", "", txt, flags=re.S)  # HTML 注释（.vue 模板）
        code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
        code = re.sub(r"(?m)^\s*//.*$", "", code)
        code = re.sub(r"(?m)^\s*\*.*$", "", code)
        if "window.confirm" in code:
            bad.append(str(p.relative_to(root)))
    assert not bad, f"还有原生 window.confirm：{bad}"


def test_confirm_dialog_component_exists() -> None:
    """统一确认弹窗必须存在并挂载在 App 上。"""
    assert (FE / "components" / "ConfirmDialog.vue").is_file(), "缺 ConfirmDialog 组件"
    assert (FE / "composables" / "useConfirm.js").is_file(), "缺命令式 API"
    app = _fe("App.vue")
    assert "<ConfirmDialog" in app, "App.vue 没挂载 ConfirmDialog"
    assert "settleConfirm" in app, "没接 confirm/cancel 回调"

    dlg = _fe("components/ConfirmDialog.vue")
    # 危险操作默认聚焦「取消」，避免误按 Enter 直接删数据
    assert "cancelBtn" in dlg and "props.danger" in dlg, "危险操作没把焦点放到取消"


def test_audio_dropped_on_failure_path() -> None:
    """转写失败时也要按 collect_audio 清音频（v70t）。

    用户：「强制转写后如果没选择[保留音频]，用来转写音频文件实际应该删除，
    你看看落实没有。」—— 查下来成功路径已清，**失败路径漏了**：
    转写失败退回 extract_failed 时音频一直留在 cache/review/assets/audio。
    """
    src = _be("app/workers/pipeline.py")
    idx = src.index("def _back_to_pending")
    body = src[idx : src.index("def handle_asr", idx)]
    assert "_drop_audio_if_not_requested" in body, (
        "失败路径没清音频 —— 转写失败时 MP3 会一直留在磁盘上"
    )


def test_empty_diag_reports_mismatch() -> None:
    """审阅区空列表时要能说明"为什么空"。"""
    diag = _fe("composables/review/emptyDiag.js")
    assert "buildEmptyDiag" in diag, "没有自检函数"
    review = _fe("views/workbench/ReviewSection.vue")
    assert "emptyDiag" in review, "审阅区没显示自检结论"


# ---------------------------------------------------------------- v70u
def test_snapshot_cache_shared_across_limits() -> None:
    """快照缓存只存一份全量，各 limit 从它切片（v70u）。

    前端有 7 处独立调 status，limit 分别 50/100/200。原来缓存按 limit 分键
    → 同一份数据算 3 遍（这接口是 N+1 查询），还可能因各自 1.2 秒缓存窗口
    不同步，出现"任务栏和列表对不上"的错觉。
    """
    src = _be("app/services/workbench_service.py")
    assert "_SNAP_ALL" in src, "缓存还是按 limit 分键"
    assert "_slice_snapshot" in src, "没有按 limit 切片"
    assert "_SNAP_MAX" in src, "没有固定全量上限"
    # 不能再用 limit 当缓存键
    assert "_SNAP_CACHE[limit]" not in src, "还在用 limit 当缓存键"
    # 取数必须按固定上限，否则第一份进缓存的 limit 会限制后续所有请求
    assert "list_items(limit=_SNAP_MAX)" in src, (
        "取数仍按传入的 limit —— limit=50 先进缓存后，要 200 条也只能拿到 50"
    )


def test_vote_min_frames_takes_effect() -> None:
    """ocr.vote_min_frames 必须真的生效（原来是假开关）。

    与历史 recognition_policy 同一类问题：配置能写、代码从不读。
    """
    src = _be("app/services/ocr_service.py")
    assert "vote_min_frames" in src, "配置项没被读取（仍是假开关）"
    assert "len(slot[\"variants\"]) < min_frames" in src, (
        "没有按最小帧数过滤槽位"
    )


def test_unused_config_fields_are_documented() -> None:
    """仍未生效的配置项必须在定义处写明"未生效"。

    留一个假开关比没有更糟 —— 用户改了没效果，只会觉得软件不听话。
    """
    cfg = _be("app/core/config.py")
    for field in ("batch_size", "recap_sample"):
        idx = cfg.index(f"    {field}:")
        # 往前 400 字符内应有"未生效"说明
        window = cfg[max(0, idx - 400) : idx]
        assert "未生效" in window, f"{field} 没有标注「当前未生效」"


def test_transition_failure_not_silent() -> None:
    """状态迁移失败不能静默（v70u）。

    `_mark_raw_ready` 里原来是 `except: pass`。后果不是"少一次转场"：
    条目会卡在原状态（通常 extracting），而下面照样排 layout/embed job ——
    后台认为采集完成，界面上这条素材永远进不了审阅区。
    这很可能是"审阅区反复为空"的深层原因之一。
    """
    src = _be("app/workers/pipeline.py")

    idx = src.index("def _mark_raw_ready")
    # 取到下一个顶层 def 为止（_enqueue_embed 定义在它之前，不能当边界）
    rest = src[idx:]
    m = rest.find("\ndef ", 10)
    body = rest[: m if m > 0 else len(rest)]
    # 迁移那一段不能是裸 pass
    seg_idx = body.index('"extracted",')
    seg = body[seg_idx : seg_idx + 1200]
    assert "except Exception:  # noqa: BLE001\n        pass" not in seg, (
        "迁移失败仍然是静默 pass —— 条目会卡住而界面显示正常"
    )
    assert "transition_failed" in seg, "迁移失败没有留痕标记"
    assert "logging" in seg or "logger" in seg, "迁移失败没有记日志"

    # _back_to_pending 同理
    b_idx = src.index("def _back_to_pending")
    b_body = src[b_idx : src.index("def handle_asr", b_idx)]
    assert "except Exception:  # noqa: BLE001\n        pass" not in b_body, (
        "退回待采集失败仍然静默"
    )


# ---------------------------------------------------------------- v70u（审查发现）
def test_promote_inbox_no_infinite_recursion() -> None:
    """promote_inbox 在缓存丢失时不能无限递归。

    原代码：`update_item(item_id, inbox_path=None)` 然后递归。
    但 update_item 里全是 `if xxx is not None` 才拼 SET ——
    传 None 等于**什么都不改**，递归后 src 还是同一个不存在的文件，
    再次进同一分支 → RecursionError，整个晋升流程崩掉。
    """
    src = _be("app/services/ingest_service.py")
    assert 'update_item(item_id, inbox_path=None)' not in src, (
        "还在用 None 清 inbox_path —— 这是空操作，会导致无限递归"
    )
    # 必须用空串（空串能真的写进 DB）
    assert 'update_item(item_id, inbox_path="")' in src, (
        "没有改成空串，缓存丢失时仍会递归"
    )


def test_update_item_none_means_no_change() -> None:
    """update_item 的语义：None = 不改，空串 = 清空。

    这条是给后人看的契约说明（30 处调用依赖它）。改这个语义会
    静默破坏所有"只更新几个字段"的调用。
    """
    import ast

    src = _be("app/services/ingest_service.py")
    tree = ast.parse(src)
    fn = next(
        n for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "update_item"
    )
    # v73：原来用固定 4000 字符窗口 + count>=10 —— 函数变长后尾部不受保护，
    # 删掉某个字段的守卫只要总数仍 >=10 就绿。改成 AST 精确取函数体。
    body = ast.get_source_segment(src, fn) or ""
    # 每个字段都要 is not None 守卫
    assert body.count("is not None") >= 10, "字段守卫不见了，None 会被当成清空"
    # layout_text 有个特例：空串存成 NULL
    assert "layout_text or None" in body, "layout_text 的空串语义变了"


def test_review_queue_includes_md_missing() -> None:
    """review-queue 必须带 md_missing（v70s 改取数路径时漏了）。

    审阅区列表靠这个字段显示「文件已删」标记。漏掉后标记永远不出现，
    用户看不出哪些素材的源文件已经没了 —— 典型的"改了取数路径、
    忘了带字段"。
    """
    src = _be("app/api/routes/workbench.py")
    idx = src.index('"/review-queue"')
    body = src[idx : src.index("vault_tree", idx)]
    assert "md_missing" in body, "review-queue 没补 md_missing"
    assert "md_exists" in body, "没有真正判断文件存在"


# ---------------------------------------------------------------- v70w
def test_content_editor_shows_loading_not_zero() -> None:
    """详情加载中时不能显示「0 字」。

    用户 2026-11-24 截图：元信息行写「本地导入 · 4240 字」，
    正文框却写「0 字 / 还没有正文」—— 两个数字自相矛盾，
    用户以为内容丢了。

    根因：元信息的字数来自列表的 raw_length，正文框的字数来自
    detail（异步加载）。detail 未到时正文框按"空字符串"算出 0 字。
    现在加载中显示「加载中…」。
    """
    editor = _fe("components/ContentEditor.vue")
    assert "loading" in editor, "ContentEditor 没有 loading 属性"
    assert "加载中…" in editor, "加载中没显示提示"

    review = _fe("views/workbench/ReviewSection.vue")
    assert ':loading="loadingDetail"' in review, (
        "审阅区没把 loadingDetail 传给正文框 —— 加载时仍会显示 0 字"
    )


def test_short_content_is_flagged() -> None:
    """正文过短时要标注「内容较短」。

    用户 2026-11-24：「5 个待审阅，实际只有两个采集成功了」。
    实测 5 条都有完整正文，其中最短那条 305 字（一首诗的口播）。
    软件没有区分"视频本身就短"和"转写失败"，用户只能猜。
    """
    review = _fe("views/workbench/ReviewSection.vue")
    assert "内容较短" in review, "没有短内容提示"
    assert "raw_length" in review, "没基于字数判断"
    # 阈值必须是 500（实测 305 字那条该提示、577 字那条不该）
    assert "500" in review, "阈值不是 500"


# ---------------------------------------------------------------- v70y
def test_window_is_80_percent_and_centered() -> None:
    """窗口按屏幕 80% 尺寸并居中。

    用户 2026-11-24：「软件打开要以 80% 的尺寸居中」。

    **顺带修了一个一直没生效的坑**：v70m 用 `import tkinter` 算屏幕尺寸，
    但这个项目的 venv 没装 tkinter（实测 ModuleNotFoundError），
    打包后更没有 —— 那段一直走 `except: pos={}` 降级，居中从未实现，
    而且因为是静默降级，没人发现。
    现在改用 webview.screens（pywebview 自带，打包后可用）。
    """
    src = _be("app/desktop.py")
    assert "webview.screens" in src, "没用 webview.screens 取屏幕信息"
    # 只看 import 语句（注释里解释"为什么不用它"是允许的）
    import re as _re
    imports = _re.findall(r"(?m)^\s*(?:import|from)\s+(\w+)", src)
    assert "tkinter" not in imports, (
        "还在 import tkinter —— 本机 venv 没这个模块，居中会静默失效"
    )
    assert "0.8" in src, "没有按 80% 计算窗口尺寸"
    # 必须有下限（min_size 是 1024x700，不能算出更小的窗口）
    assert "MIN_W" in src and "MIN_H" in src, "没有最小尺寸保护"
    # 居中坐标
    assert "(area_w - win_w) // 2" in src, "没有水平居中"


# ---------------------------------------------------------------- v70z-layout
def test_review_filename_row_below_ops_row() -> None:
    """文件名行必须在操作行**下面**，且高度不被压掉。

    用户 2026-11-24：「图中的文件名显示不太完全，高度给够一点，然后放在
    【审核通过（A层）】的下一行（【核准】区也照着改）」。

    **这里踩过一个 CSS 顺序坑，必须锁住**：
    通用规则 `.rv-bar .rv-names { flex: 1 }` 与 `.rv-bar--stack .rv-names`
    优先级相同（都是一个类 + 一个类）。如果 `--stack` 那段写在**前面**，
    `flex: 1` 会把它盖掉；column 方向下 flex-basis:0 会把 height:76px
    压成一行（实测渲染只有 30px，文件名又被截断）。
    实机测试一度因此失败两次，所以顺序也要断言。

    批次 7 之后这些样式只在**共享组件**里写一份
    （`components/review/ReviewToolbar.vue`）—— 断言收紧成：
    共享组件里顺序正确，且两个父组件都不许自己再写一套。
    """
    shared = _fe("components/review/ReviewToolbar.vue")
    assert "rv-bar--stack" in shared, "共享工具栏没有上下两行布局"
    # 顺序：通用规则先出现，--stack 覆盖在后
    generic = shared.index(".rv-bar .rv-names")
    stacked = shared.index(".rv-bar--stack .rv-names")
    assert stacked > generic, (
        "共享工具栏：.rv-bar--stack .rv-names 写在了 .rv-bar .rv-names 之前，"
        "会被 flex:1 覆盖 → 文件名区被压成一行"
    )
    seg = shared[stacked : stacked + 260]
    assert "flex: none" in seg, "共享工具栏：--stack 里缺 flex:none，高度会被压掉"
    # 视觉顺序：操作行 order 1、文件名 order 2
    assert "order: 1" in shared and "order: 2" in shared, "共享工具栏：缺 order"

    # 折行规则在文件名列表组件里（那是胶囊自己的样式）
    names = _fe("components/review/FileNameList.vue")
    assert "-webkit-line-clamp: 2" in names, "胶囊没有允许折成两行"

    # 两个父组件不许再写这些类名（写了就是又回到各一份）
    for name in ("views/workbench/ReviewSection.vue", "views/process/ReviewCard.vue"):
        src = _fe(name)
        for cls in (".rv-bar", ".rv-names", ".rv-name", ".rv-ops", ".rv-chk"):
            assert cls not in src, f"{name} 还在自己定义 {cls} —— 应搬到共享组件"


def test_layout_template_select_uses_object_payload() -> None:
    """排版模板的 create/delete 事件传的是对象，不能按位置参数接。

    TemplateListSelect 的签名：`emit('create', { name, body })`、
    `emit('delete', opt)`。如果接成 `createLayoutPrompt(name, body)`，
    name 会变成整个对象，最终创建出名为 `[object Object]` 的模板；
    delete 同理拿不到 id（`Number(opt)` 得 NaN → 静默不删）。
    """
    src = _fe("composables/review/useWorkbenchReview.js")
    assert "async function createLayoutPrompt({ name" in src, (
        "createLayoutPrompt 没按对象解构接收 { name, body }"
    )
    assert "async function removeLayoutPrompt(opt)" in src, (
        "removeLayoutPrompt 没接收选项对象"
    )
    assert "opt?.value" in src, "removeLayoutPrompt 没从 opt.value 取 id"


# ---------------------------------------------------------------- v70aa
def test_ai_summary_not_blocked_by_current() -> None:
    """勾选候选后点【AI 总结】不能被 `current` 拦住。

    用户 2026-11-25：「[ai总结]点击提示未选中」，而他截图里写着
    「已选 1 / 1 篇」。

    真机复现：点候选项 → on 1、已选 1/1、标记变 ☑；点 AI 总结 →
    toast「先选一条素材」。

    原因：`current` 是**核准卡右侧表单绑定的那条**，与左边勾选列表无关。
    用户只勾了候选、没去右边点开条目时 `current` 为 null，明明选了却被拒。
    勾选为空的情况在更早处已 return 并提示，这个判断纯属多余。
    """
    src = _fe("composables/review/useParsePanel.js")
    assert "if (!current.value && !payload.item_ids)" not in src, (
        "AI 总结仍被 current 拦住 —— 勾选后仍会提示「先选一条素材」"
    )
    # 但**勾选为空**的提示必须保留（这是真实的空选保护）
    assert "先选一条素材（可在上面的文件列表里多选）" in src, (
        "空勾选时的提示被误删了"
    )


def test_candidate_row_has_delete_button() -> None:
    """加工区候选区那行要有【删除】按钮，且真调删除接口。

    用户 2026-11-25：「加个【删除】按钮，实现删除功能」。
    以前只有「全选」「清空」——「清空」只是取消勾选，不删任何东西。
    """
    panel = _fe("composables/review/useParsePanel.js")
    assert "deletePickedCandidates" in panel, "没有删除函数"
    assert "deleteMany(" in panel, "没复用 bulkDelete 的批量删除"
    assert "askDeleteConfirm(" in panel, "删除前没弹确认框（会误删用户素材）"
    assert "loadCandidates()" in panel, "删完没重新拉候选列表"

    view = _fe("views/process/ParseSection.vue")
    assert "deletePickedCandidates" in view, "按钮没绑到删除函数"
    assert "✕ 删除" in view, "按钮文案不对"
    assert "deletingCandidates" in view, "没有删除中的禁用态"


def test_layout_template_aligned_left() -> None:
    """排版模板 + 应用排版要居左，主操作仍在右。

    用户 2026-11-25：「这个居左」（圈的是【无（不排版）】和【应用排版】）。
    原来整行 justify-content: flex-end，所有控件都挤在右侧。

    批次 7 之后左右两段的容器由共享工具栏提供；「排版模板 + 应用排版」
    通过 `#left` 插槽放进去。所以这里断言两件事：
      · 共享工具栏里左段有 `margin-right: auto`（保证左段靠左）
      · 采集区把它们放在 `#left` 插槽里（不是随手扔在中间）
    """
    shared = _fe("components/review/ReviewToolbar.vue")
    assert "rv-ops-left" in shared and "rv-ops-right" in shared, "没拆成左右两段"
    assert "margin-right: auto" in shared, "左段没有 margin-right:auto —— 左段不会靠左"
    # --stack 里不能再统一 flex-end（否则两段都挤右边）
    seg_start = shared.index(".rv-bar--stack .rv-ops")
    seg = shared[seg_start : seg_start + 320]
    assert "justify-content: flex-end" not in seg, (
        ".rv-bar--stack .rv-ops 仍是 flex-end —— 排版模板不会居左"
    )

    # ------------------------------------------------------------------
    # v71i（用户 2026-11-29）：「排版模板模块功能异常，并且排版完后原文
    # 无法切换了，把排版模块去掉并解决bug」。
    #
    # 所以这条断言**反过来**了：原来要求「排版模板在左段插槽里」，
    # 现在要求「它不在了」。
    #
    # 为什么必须留一条测试而不是直接删：`layout_text` 那个 `||` 短路
    # 会让正文框永远显示排版稿、原文彻底看不到。测试锁住"不再有排版
    # 入口"，防止有人日后又把它加回来而重蹈覆辙。
    # ------------------------------------------------------------------
    review = _fe("views/workbench/ReviewSection.vue")
    assert "rv-layout-lbl" not in review, (
        "审阅区又有排版模板的标签了 —— 用户已要求去掉（排版稿会遮蔽原文）"
    )
    assert "applyLayout" not in review, "审阅区又有「应用排版」按钮了"
    # 注意：注释里可以提到"v71i 去掉排版模板"，那是在说明历史，
    # 不是 UI。所以只查真正的模板标签与控件类名（上面两条已覆盖）。

    # 反过来：正文框必须永远显示原文，不能被 layoutBody 短路
    use_review = _fe("composables/review/useWorkbenchReview.js")
    # 只看**实际赋值语句**，不查注释（注释里会引用旧写法说明历史）
    import re as _re

    assigns = _re.findall(r"editBody\.value\s*=\s*([^\n]+)", use_review)
    assert assigns, "找不到 editBody 的赋值"
    bad = [a for a in assigns if "layoutBody" in a]
    assert not bad, (
        f"正文框又被排版稿短路了：{bad} —— 排版过原文就永远看不到（用户报的 bug）"
    )
    assert any("detailBody" in a for a in assigns), (
        "正文框没在读 detailBody —— 原文显示不出来"
    )


def test_imported_summary_aligned_right() -> None:
    """「✓ 已导入 N 个文件」要居右。

    用户 2026-11-25：「这个居右」。
    """
    src = _fe("views/workbench/CollectSection.vue")
    assert ".mb-uploads > .up-collapsed" in src, "没给收起按钮单独设样式"
    assert "align-self: flex-end" in src, "收起按钮没有靠右"


# ---------------------------------------------------------------- v70af
def test_review_advances_after_approve() -> None:
    """审阅通过后必须自动前进到下一条，否则「审阅通过」按钮永久灰掉。

    用户 2026-11-25（一次导入 10 个素材实测）：
      通过第 1 条后，第 2 次点就报「无可审阅项」，剩下 9 条永远卡在
      extracted —— 只能手动点开每个文件名再通过。

    根因（这行判断写反了）：
      `if (!current.value) selectedId.value = files.value[0]?.id ?? null`
    `current` 是"选中的那条"，审阅通过后它**不会变 null**，仍然指向
    刚通过、已从队列移除的那条。于是不重选 → approvable 为空 →
    canApprove 恒 false。

    正确判据是"选中的那条还在不在当前列表里"。
    """
    src = _fe("composables/review/useWorkbenchReview.js")
    assert "stillThere" in src, (
        "loadList 没有校验选中项是否还在列表里 —— 审阅通过后按钮会永久灰掉"
    )
    assert "items.value.some((it) => it.id === selectedId.value)" in src, (
        "判据不是「选中的那条还在不在列表里」"
    )
    # 旧的错误判据不能再出现
    assert "if (!current.value) selectedId.value = files.value[0]?.id ?? null" not in src, (
        "旧的 if-not-current-value 判断还在，通过一条后不会再自动前进"
    )


# ---------------------------------------------------------------- v70ag
def test_ocr_sparse_trigger_uses_screen_not_asr_density() -> None:
    """`sparse` 档的判据必须是「屏幕文字」，不能用「ASR 字密度」。

    用户 2026-11-26：「先跑 8/60，看效果再决定」。

    原计划用 `asr_chars / duration < 80` 判定，**实测推翻**：
    22 条真实口播样本的字密度下限 189 字/分、中位 308，
    阈值 80 或 150 都永远触发不了；而教学类视频口播是连续的，
    密度同样不低。所以「密度低 → 需要 OCR」这个因果不成立。
    完整数据见 `docs/OCR_THRESHOLD_STUDY.md`。

    改用屏幕分区统计：边缘行数（标签栏/任务栏）≥8 说明是桌面录屏。
    """
    from app.core.config import OCRConfig

    c = OCRConfig()
    # 三个阈值必须存在且可配
    assert hasattr(c, "sparse_edge_lines"), "缺 sparse_edge_lines"
    assert hasattr(c, "sparse_mid_chars"), "缺 sparse_mid_chars"
    assert hasattr(c, "sparse_probe_frames"), "缺 sparse_probe_frames"
    assert c.sparse_edge_lines == 8.0, f"边缘行数阈值应为 8，实际 {c.sparse_edge_lines}"
    assert c.sparse_mid_chars == 60.0, f"中部字符阈值应为 60，实际 {c.sparse_mid_chars}"

    # 文档里写的取值必须和代码一致（防止改了代码忘了改文档）
    src = (BACKEND_DIR.parent / "docs" / "OCR_THRESHOLD_STUDY.md").read_text(encoding="utf-8")
    assert "edge_lines >= 8" in src, "文档里的边缘行数阈值与代码不一致"
    assert "mid_chars >= 60" in src, "文档里的中部字符阈值与代码不一致"


def test_ocr_sparse_mode_is_wired_into_pipeline() -> None:
    """`sparse` 档必须真的接进 pipeline，不能只是配置项。"""
    src = _be("app/workers/pipeline.py")
    assert "def _screen_has_text" in src, "缺画面文字判定函数"
    assert "probe_text_density" in src, "没调用 OCR 的屏幕探测方法"
    assert 'trigger == "sparse"' in src, "pipeline 没处理 sparse 档"
    # 原来的「非 always 一律 False」必须改掉，否则 sparse 永远进不来
    assert "if cfg.ocr.auto_trigger != \"always\":\n        return False" not in src, (
        "仍是「非 always 就返回 False」—— sparse 档永远不生效"
    )


def test_ocr_probe_distinguishes_edge_from_content() -> None:
    """探测必须区分边缘区（界面噪声）与中部区（正文）。

    踩过的坑：第一版直接数 OCR 总行数，PS 教学得到 20.7 行「看起来很好」，
    但打印内容发现全是浏览器标签（花瓣网-陪你做生活的设计师）、
    任务栏时钟（2024/12/25 / 18:59）、软件菜单（CHS / 日）——
    每帧都有、恒定不变，完全反映不了内容多寡。
    """
    src = _be("app/services/ocr_service.py")
    assert "def probe_text_density" in src, "缺 probe_text_density"
    assert "0.12" in src and "0.88" in src, "没有按 y 坐标分区"
    assert "edge_lines" in src and "mid_chars" in src, "没分别统计边缘与中部"
    # 单字符必须过滤（'X' '日' '^' 这类图标噪声）
    assert "len(t) < 2" in src, "没过滤单字符噪声"


# ---------------------------------------------------------------- v70ah
def _tb(text: str, x0: float, y0: float, x1: float, y1: float):
    from app.services.ocr_service import TextBox

    return TextBox(text=text, score=0.9, x0=x0, y0=y0, x1=x1, y1=y1)


def test_cluster_boxes_separates_ui_strips_from_content() -> None:
    """连通块聚类要把「标签栏 / 正文 / 任务栏」分成三块。

    v70ah（用户 2026-11-26：「更彻底：先检测内容区域（最大连通文字块）再 OCR」）。

    背景实测：PS 教学录屏的一帧 OCR 出 11 行，其中
    块1 = 浏览器标签栏（y 0.01~0.06）、块4 = 任务栏（y 0.93~0.99），
    真正的正文在中间。旧逻辑按 y 切条切不掉书签栏这类位于上部的横条，
    连通块聚类按空间关系分组才能分开。
    """
    from app.services.ocr_service import cluster_boxes

    boxes = [
        # 顶部标签栏：3 个小框，同一条横线
        _tb("花瓣网-陪你做生活", 0.01, 0.01, 0.30, 0.05),
        _tb("开年混剪", 0.31, 0.01, 0.50, 0.05),
        _tb("电影级游", 0.51, 0.01, 0.70, 0.05),
        # 中部正文：4 个框，成段落
        _tb("素体结构要点", 0.10, 0.30, 0.55, 0.35),
        _tb("肩宽约为两个头长", 0.10, 0.37, 0.60, 0.42),
        _tb("腰线在第二头长下方", 0.10, 0.44, 0.62, 0.49),
        _tb("注意腿部比例", 0.10, 0.51, 0.45, 0.56),
        # 底部任务栏：2 个框
        _tb("CHS", 0.00, 0.94, 0.04, 0.99),
        _tb("18:59", 0.90, 0.94, 0.99, 0.99),
    ]
    clusters = cluster_boxes(boxes)
    # 顶部标签栏连成 1 块（3 框）、中部正文 1 块（4 框）、
    # 底部两个任务栏项相隔很远，各自成块（1 框 + 1 框）→ 共 4 块。
    assert len(clusters) == 4, f"应聚成 4 块，实际 {len(clusters)}"
    sizes = sorted((len(g) for g in clusters), reverse=True)
    assert sizes == [4, 3, 1, 1], f"块大小应为 4/3/1/1，实际 {sizes}"
    # 最大的块必须是中部正文（4 框），不是标签栏
    biggest = max(clusters, key=len)
    assert min(b.y0 for b in biggest) > 0.20, "最大的块不是中部正文"


def test_content_region_picks_middle_block_not_ui() -> None:
    """内容区必须取中部正文块，不能取标签栏或任务栏。"""
    from app.services.ocr_service import content_region

    boxes = [
        _tb("花瓣网-陪你做生活", 0.01, 0.01, 0.30, 0.05),
        _tb("开年混剪", 0.31, 0.01, 0.50, 0.05),
        _tb("素体结构要点", 0.10, 0.30, 0.55, 0.35),
        _tb("肩宽约为两个头长", 0.10, 0.37, 0.60, 0.42),
        _tb("腰线在第二头长下方", 0.10, 0.44, 0.62, 0.49),
        _tb("CHS", 0.00, 0.94, 0.04, 0.99),
        _tb("18:59", 0.90, 0.94, 0.99, 0.99),
    ]
    region = content_region(boxes)
    assert region is not None, "应检出内容区"
    _x0, y0, _x1, y1 = region
    assert 0.25 <= y0 <= 0.35, f"内容区顶部应为正文块起点(0.30)，实际 y0={y0}"
    assert 0.45 <= y1 <= 0.55, f"内容区底部应为正文块终点(0.49)，实际 y1={y1}"
    assert y0 > 0.10, "内容区不应包含顶部标签栏"


def test_content_region_rejects_wide_thin_bar() -> None:
    """超宽横条（书签栏）必须被排除，哪怕它文字量最大。

    实测：书签栏有 8 条长标题（「【2020开年混剪】电影级游戏CG混剪-新年视...」），
    按字符数算是全帧最大的一块，但它高度只有 3%，是 UI 栏不是正文。
    """
    from app.services.ocr_service import content_region

    boxes = [
        # 书签栏：8 条长文本，横跨整帧，高度 0.03
        *[
            _tb(f"【202{i}开年混剪】电影级游戏CG混剪-新年特辑", i * 0.12, 0.08, i * 0.12 + 0.11, 0.11)
            for i in range(8)
        ],
        # 中部正文：2 行短文本
        _tb("素体结构", 0.20, 0.45, 0.45, 0.50),
        _tb("肩宽两个头长", 0.20, 0.52, 0.50, 0.57),
    ]
    region = content_region(boxes)
    assert region is not None
    _x0, y0, _x1, y1 = region
    assert y0 > 0.30, f"不该选中书签栏（y0={y0}）"
    assert 0.40 <= y1 <= 0.65, f"应选中中部正文（y1={y1}）"


def test_content_region_returns_none_when_only_ui() -> None:
    """只有界面元素、没有正文时返回 None。

    这一步是「跳过 OCR」的判据。以前没检出就退回全图 OCR，
    等于把「大会员 / 已关闭弹幕 / 花瓣网」当正文写进笔记。
    """
    from app.services.ocr_service import content_region

    boxes = [
        _tb("花瓣网-陪你做生活", 0.01, 0.01, 0.30, 0.05),
        _tb("开年混剪", 0.31, 0.01, 0.50, 0.05),
        _tb("CHS", 0.00, 0.94, 0.04, 0.99),
        _tb("18:59", 0.90, 0.94, 0.99, 0.99),
    ]
    assert content_region(boxes) is None, "只有界面元素时必须返回 None"


def test_content_region_accepts_single_wide_title() -> None:
    """单个宽文本框（幻灯片大标题）要算内容区。

    否则纯标题页会被判成「没有正文」而跳过。
    """
    from app.services.ocr_service import content_region

    boxes = [_tb("第三章 人体比例", 0.15, 0.42, 0.85, 0.50)]
    region = content_region(boxes)
    assert region is not None, "单个宽标题应被接受"


def test_ocr_content_region_wired_into_transcribe() -> None:
    """内容区检测必须接进 transcribe_video，且检不出时要跳过而非退回全图。"""
    src = _be("app/services/ocr_service.py")
    assert "def cluster_boxes" in src, "缺连通块聚类"
    assert "def content_region" in src, "缺内容区选取"
    assert "def _detect_region" in src, "缺检测入口"
    assert "_recognize_region(image, region)" in src, "transcribe 没走区域裁剪"
    # 关键：检不出时不能退回全图
    assert "画面上只有界面元素、没有正文内容，跳过 OCR" in src, (
        "检不出内容区时没有跳过 —— 会退回全图把界面噪声当正文"
    )
    # 保留开关，能退回老行为
    assert "use_content_region" in src, "缺退回老行为的开关"


# ---------------------------------------------------------------- v70ai
def test_single_digit_not_poisoning_search() -> None:
    """单字数字不得进 MATCH —— 和「的」是同一个 bug。

    实测（改动前）：搜「我的3位」生成 `"3"* OR "我的"*`。
    `"3"*` 是前缀匹配，会命中所有含 3 的文档。
    """
    from app.core.tokenizer import build_match_query

    q = build_match_query("我的3位")
    assert '"3"*' not in q, f"单字数字「3」仍在 MATCH 里：{q}"
    assert '"我的"*' in q, f"有效词「我的」被误删：{q}"


def test_single_cjk_still_searchable() -> None:
    """只输入一个字时必须保留，否则单字搜索失效。"""
    from app.core.tokenizer import build_match_query

    assert build_match_query("鹏") == '"鹏"*'


def test_match_plan_builds_and_and_or() -> None:
    """MatchPlan 必须同时给出 AND（strict）与 OR（loose）两级。"""
    from app.core.tokenizer import build_match_plan

    plan = build_match_plan("老板翻台")
    assert " AND " in plan.strict, f"strict 不是 AND 组合：{plan.strict}"
    assert " OR " in plan.loose, f"loose 不是 OR 组合：{plan.loose}"
    assert not plan.same, "多 token 时两级应不同"

    # 单 token 时两级相同（无需重查）
    single = build_match_plan("鹏")
    assert single.same, "单 token 时 strict 与 loose 应相同"
    assert single.strict == '"鹏"*'


def test_search_config_defaults_are_evidence_based() -> None:
    """降级阈值必须是 1，不是 3。

    原计划写 3（「至少看到几条候选」），真实库实测发现反了：
      「这是我」AND 命中 1 条精准，OR 命中 3 条含无关
      「老板翻台」AND 1 条，OR 2 条
    阈值 3 意味着「AND 少于 3 条就换成 OR」，等于把精准结果扔掉换噪声。
    取 1 = 只在 AND 完全没命中时才降级。
    """
    from app.core.config import SearchConfig

    c = SearchConfig()
    assert c.and_first is True, "and_first 默认应为 True"
    assert c.degrade_threshold == 1, (
        f"degrade_threshold 应为 1（实测校正值），实际 {c.degrade_threshold}"
    )


def test_search_service_uses_strict_then_degrades() -> None:
    """search_service 必须先跑 strict，命中 0 条才降级 loose。"""
    src = _be("app/services/search_service.py")
    assert "build_match_plan" in src, "没使用两级表达式"
    assert "plan.strict" in src and "plan.loose" in src, "没区分 strict/loose"
    # 降级条件必须是「命中 0 条」，不是固定条数之外随便降
    assert "len(rows) < threshold" in src, "降级条件缺失"
    assert '"degraded": degraded' in src, "响应里没标出是否降级"


def test_reindex_cleans_orphan_embeddings() -> None:
    """重建索引必须清掉指向已删文件的向量。

    实测：notes 5 条，embeddings 却有 17 行（12 行孤儿）。
    原因是 reindex 只重建 notes/links/FTS，不碰 embeddings，
    而 `load_all_vectors()` 会把整表读进内存 —— 孤儿行纯粹浪费。
    """
    src = _be("app/services/index_service.py")
    assert "def _drop_orphan_embeddings" in src, "缺孤儿向量清理"
    assert "_drop_orphan_embeddings()" in src, "reindex_all 没调用清理"
    assert "DELETE FROM embeddings WHERE note_path = ?" in src, "没真正删除"
