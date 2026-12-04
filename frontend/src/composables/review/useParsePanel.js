/**
 * 加工区 · 模板化解析子上下文（从 useReview.js 逐行切片搬出，未改业务逻辑）。
 *
 * 职责：模板/目标字数选择 → 调 AI 生成摘要 → 回写表单；结果送原创区。
 * 依赖由 useReview 注入：toast、current（当前条目）、form（核准表单）、router。
 */
import { ref, computed, watch } from 'vue'
import { workbenchApi } from '../../api/client'
import { saveDraft } from '../../utils/draft'
import { askDeleteConfirm, deleteMany, describeDeleteResult } from './bulkDelete'

export function createParsePanel({ toast, current, form, router }) {
  // ---------------- 模板化解析（并回核准：先设模板/字数 → AI 总结）----------------
  const templateId = ref(null)
  const templates = ref([])
  const minChars = ref(800)
  const charPresets = ref([200, 500, 800, 1000, 1500, 2000, 3000, 5000])
  const parsingBusy = ref(false)
  const parseResult = ref(null)
  const parseText = ref('')
  // 最近一次生成用的模式：ai（大模型）/ local（本地排版），提示文案据此切换
  const lastMode = ref('ai')

  /**
   * AI 总结正文（唯一数据源）。
   *
   * 加工区有两处会碰它：
   *   ① 生成区点「AI 总结」后回填
   *   ② 核准卡的「AI 总结详情」里手动改
   * 以前这两处各存一份（`parseText` 与 `form.ai_summary`），改了一处另一处不动
   * —— 用户在核准卡里改了摘要，入库时送的还是旧的。
   * 现在统一走这个 computed：写哪边都同步到另一边。
   */
  const summaryText = computed({
    get: () => form.value.ai_summary || '',
    set: (v) => {
      form.value.ai_summary = v
      parseText.value = v
    }
  })

  // ---- v0.12（2026-11-18）：多选文件 + 粘贴文字 ----
  /**
   * 素材来源模式：
   *   'file'  = 选待入库的文件（可多选）
   *   'paste' = 直接粘一段文字进去
   */
  const sourceMode = ref('file')
  /** 多选：选中的条目 id 集合 */
  const selectedIds = ref([])
  /** 可选的文件清单（待入库 / 待手核的素材） */
  const candidates = ref([])
  /** 粘贴框的内容 */
  const pasteText = ref('')

  /**
   * 已生成的总结文件清单（v45）。
   *
   * 加工区审阅区要在「两行文件名」里列出这批总结，点名字切换正文。
   * 数据来源按生成方式不同：
   *   · 批量（separate）：`parseResult.results` 每篇一条；
   *   · 合并（merge）：只有一条，标题取模板名；
   *   · 单条 / 粘贴：只有一条，标题取模板名或「本次总结」。
   * 只有 `ok` 且有正文的才算一个"总结文件"（失败的不列，避免点开是空的）。
   */
  const summaryFiles = computed(() => {
    const r = parseResult.value
    if (!r) return []
    const list = Array.isArray(r.results) ? r.results : []
    if (list.length) {
      return list
        .filter((x) => x && (x.ok || String(x.content || '').trim()))
        .map((x, i) => ({
          key: `${x.item_id ?? 'x'}-${i}`,
          itemId: x.item_id ?? null,
          title: x.title || `总结 ${i + 1}`,
          content: String(x.content || ''),
          ok: !!x.ok,
          error: String(x.error || '')
        }))
    }
    const content = String(r.content || '')
    if (!content.trim()) return []
    return [
      {
        key: 'single',
        itemId: r.item_id ?? null,
        title: r.title || r.template?.name || (r.mode === 'merge' ? '合并总结' : '本次总结'),
        content,
        ok: !!r.ok,
        error: String(r.error || '')
      }
    ]
  })

  /** 当前查看第几个总结（默认第一个；重新生成后回到第一个）。 */
  const activeSummaryIndex = ref(0)
  const activeSummary = computed(
    () => summaryFiles.value[activeSummaryIndex.value] || summaryFiles.value[0] || null
  )

  /**
   * 点文件名切换查看。
   *
   * **只切下标，不回填 `summaryText`** —— 这是有意的：
   * 批量分开总结时，第 N 个文件对应第 N 条素材，而表单只绑定当前那一条
   * （`current`）。如果切换时把别的篇内容写进表单，就会把当前条目的
   * `ai_summary` 覆盖成另一篇的摘要，入库时内容串篇。
   * 要改某一篇 → 在左侧队列选中那一条，再到核准卡的「AI 总结详情」改。
   */
  function selectSummaryFile(i) {
    if (i < 0 || i >= summaryFiles.value.length) return
    activeSummaryIndex.value = i
  }

  // 每次生成结果变化 → 回到第一个（否则上一批的第 3 个下标会越界）
  watch(parseResult, () => {
    activeSummaryIndex.value = 0
  })

  /**
   * 可选文件的清单：只列**已通过审阅、还没 AI 总结**的素材。
   *
   * v64：总结完的不能留在这里（否则能对同一篇反复分析）。
   * `pending_review` / `ai_failed` 不进候选 —— 它们是「已有总结稿、等核准」。
   *
   * v68（用户第二次指出同一个问题：「采集区待审阅没有在审阅区，
   * 并且直接突破到了 ai 总结的选择区域……属于上一轮改进不到位」）：
   *
   * **`extracted` 必须去掉。** 上一轮我只改了 `useReview.js` 的
   * `queueGroups`（那是核准卡下方的分组显示），却漏了这个 `ok` 白名单——
   * 而"选文件"弹窗读的正是这里。于是待审阅的素材照样能进 AI 总结区，
   * 点一次就被推到 `pending_review`，从此在审阅区（只认 extracted）消失。
   *
   * 教训：判断"哪些状态能进某个列表"时，**grep 全仓库的状态字面量**，
   * 不要只改眼前看到的那一处。
   *
   * v70（用户 2026-11-22 再次确认整条流程）：
   *   采集 → 审阅通过（此前的原文在缓存区，通过后才写 01_Inbox）→
   *   **AI 总结候选（就是这个列表，只认 raw_ready / ready_to_parse）** →
   *   AI 生成 → 核准区（只认 pending_review / ai_failed）→ 写 B 层。
   * 所以这里的白名单**就是"审阅通过"这道门的另一侧**：
   * raw_ready 的前置状态是 extracted，而 extracted 只能由
   * `/api/items/{id}/confirm-collect` 推到 raw_ready。
   */
  async function loadCandidates() {
    try {
      const d = await workbenchApi.status(100)
      const ok = new Set(['raw_ready', 'ready_to_parse'])
      candidates.value = (d.items || []).filter((i) => ok.has(i.status))
    } catch {
      candidates.value = []
    }
    /* v71i（用户 2026-11-29）：「【合并总结】功能异常」。
     *
     * 截图实证：界面写「已选 4 / 2 篇」——**已选比候选还多**。
     *
     * 根因：`selectedIds` 只增不删。素材生成完会被推去 pending_review
     * （离开 raw_ready/ready_to_parse 白名单），下一轮 loadCandidates 时
     * 它从 `candidates` 里消失了，但 `selectedIds` 里还留着它的 id。
     *
     * 后果不只是数字难看：
     *   · `pickedCount` 虚高 → 「合并总结」checkbox 的可用条件算错
     *   · 点「AI 总结」带着已消失的 id 去请求 → 后端 `get_item` 拿到
     *     None → 那条被静默跳过，用户以为合并了 N 篇，实际只合并了 1 篇
     *   · 最坏情况：全部 id 都已失效 → 后端 400「选中的素材都没有正文」
     *
     * 修法：每次刷新候选后，把不在候选里的 id 从选中集合里摘掉。
     * 这是"同一个东西在两处存状态"必然要付的同步代价。
     */
    const alive = new Set(candidates.value.map((i) => i.id))
    const kept = selectedIds.value.filter((id) => alive.has(id))
    if (kept.length !== selectedIds.value.length) {
      selectedIds.value = kept
    }
  }

  function toggleCandidate(id) {
    const i = selectedIds.value.indexOf(id)
    if (i >= 0) selectedIds.value.splice(i, 1)
    else selectedIds.value.push(id)
  }

  function selectAllCandidates() {
    selectedIds.value = candidates.value.map((i) => i.id)
  }

  function clearCandidates() {
    selectedIds.value = []
  }

  /**
   * 删除勾选的候选素材（v70aa，用户 2026-11-25）。
   *
   * 原话：「加个【删除】按钮，实现删除功能」（圈的是「全选 / 清空 / 已选 N 篇」那行）。
   *
   * 以前这里只有「全选」「清空」——「清空」只是取消勾选，不删任何东西，
   * 用户想扔掉一条废素材只能跑去采集区/状态页找。既然这一行已经是
   * "对着这批候选做操作"的入口，删除就该在这儿。
   *
   * 复用 bulkDelete（和审阅区的批量删除同一套）：逐条删、单条失败不影响
   * 其它、失败要**点名**回报，删完广播 dataSync 让任务栏/看板同步。
   */
  const deletingCandidates = ref(false)

  async function deletePickedCandidates() {
    const ids = selectedIds.value.slice()
    if (!ids.length) {
      toast('先勾选要删除的素材', 'warn')
      return
    }
    if (deletingCandidates.value) return
    // 连带影响（A 层原文 / 音频 / B 层成品 / 引用它的 C 层笔记）由确认框列清楚
    const targets = candidates.value.filter((c) => ids.includes(c.id))
    if (!(await askDeleteConfirm(targets))) return

    deletingCandidates.value = true
    try {
      const r = await deleteMany(targets)
      const msg = describeDeleteResult(r)
      toast(msg.text, msg.type)
      selectedIds.value = []
      await loadCandidates()
    } catch (e) {
      toast('删除失败：' + (e.message || e), 'error')
    } finally {
      deletingCandidates.value = false
    }
  }

  async function loadTemplates() {
    try {
      const data = await workbenchApi.templates()
      templates.value = data.templates || []
    } catch {
      /* 忽略 */
    }
    try {
      const data = await workbenchApi.charsPresets()
      charPresets.value = data.presets || charPresets.value
      minChars.value = data.default || 800
    } catch {
      /* 忽略 */
    }
  }

  /**
   * 生成解析。
   *
   * @param {string} mode "ai"（默认，大模型按模板生成）| "local"（本地机械排版，
   *        不调大模型——CPU-only / 未配 AI 时模板仍可用于原文排版）
   *
   * v0.12：来源有两种（sourceMode）：
   *   · 'file'  —— 选中的文件（selectedIds）。只选一条 = 老行为；
   *                多选 = 批量（每篇各一篇，或勾「合并成一篇」合并）。
   *   · 'paste' —— 直接把粘贴的文字当素材送去总结。
   */
  async function runParse(mode = 'ai') {
    parsingBusy.value = true
    lastMode.value = mode === 'local' ? 'local' : 'ai'
    parseResult.value = null
    parseText.value = ''

    // ---- 粘贴文字 ----
    if (sourceMode.value === 'paste') {
      const text = pasteText.value.trim()
      if (!text) {
        toast('先粘贴一段文字', 'warn')
        parsingBusy.value = false
        return
      }
      try {
        const r = await workbenchApi.parseText({
          text,
          template_id: templateId.value,
          min_chars: minChars.value,
          mode
        })
        parseResult.value = r
        parseText.value = r.content || ''
        if (r.ok) {
          form.value.ai_summary = parseText.value
          toast(`已用粘贴内容生成 ${r.chars} 字`, 'success')
        } else {
          toast('生成失败：' + (r.error || '未知原因'), 'error')
        }
      } catch (e) {
        parseResult.value = { ok: false, error: e.message || String(e) }
        toast('生成失败：' + e.message, 'error')
      } finally {
        parsingBusy.value = false
      }
      return
    }

    // ---- 选文件 ----
    const ids = selectedIds.value.slice()
    if (!ids.length) {
      toast('先选一条素材（可在上面的文件列表里多选）', 'warn')
      parsingBusy.value = false
      return
    }
    // 没勾「合并成一篇」且选了两条以上 → 逐条串行生成（v58）。
    //
    // 以前调 `parseBatch({mode:'separate'})`：后端 `ParseBatchIn.mode` 只接受
    // `ai|local`，`separate` 直接 422 —— 多选生成从来没成功过（2026-11-20 用户反馈
    // 「多文件分别 AI 总结失败，单个能成功」）。而且一次 HTTP 里串行跑 6 篇
    // × 一分钟，前端等两三分钟才回包，中途任何网络抖动都全军覆没。
    // 现在一条一条发：进度能看见、失败只影响那一篇、也不用改后端并发模型。
    if (ids.length > 1) {
      try {
        const results = []
        let okCount = 0
        for (let i = 0; i < ids.length; i += 1) {
          const iid = ids[i]
          toast(`正在生成第 ${i + 1}/${ids.length} 篇…`, 'info')
          try {
            const one = await workbenchApi.parse({
              item_id: iid,
              template_id: templateId.value,
              min_chars: minChars.value,
              mode
            })
            if (one?.ok) okCount += 1
            results.push({ item_id: iid, ...one })
          } catch (e) {
            results.push({ item_id: iid, ok: false, error: e.message || String(e) })
          }
        }
        const r = { ok: okCount > 0, results }
        // 批量结果里挑第一条正文给 `parseText`（送原创区/预览用），
        // 但**只有它正好是当前选中条目时**才回填表单 —— 否则会把别的篇
        // 摘要写进当前条目的 ai_summary，入库时内容串篇。
        const first = (r.results || [])[0]
        parseText.value = first?.content || ''
        const curId = current.value?.item?.id ?? null
        if (first?.ok && curId !== null && first.item_id === curId) {
          form.value.ai_summary = parseText.value
        }
        toast(`已生成 ${ids.length} 篇，其中 ${okCount} 篇成功`, okCount ? 'success' : 'warn')
      } catch (e) {
        parseResult.value = { ok: false, error: e.message || String(e) }
        toast('批量生成失败：' + e.message, 'error')
      } finally {
        parsingBusy.value = false
      }
      return
    }

    // 单条：直接走 /parse。
    //
    // v71v（用户 2026-11-30）：「合并总结涉及不合理，去掉该模块」。
    // 多选已经在上面逐条串行处理了，这里必然只剩单条 ——
    // `merge` / `item_ids` / `merged_from` 那套分支全部删除。
    const payload = {
      item_id: ids[0],
      template_id: templateId.value,
      min_chars: minChars.value,
      mode
    }

    /*
      v70aa（用户 2026-11-25）：**删掉这里的 `!current.value` 判断**。

      原话：「[ai总结]点击提示未选中」，而他截图里明明写着「已选 1 / 1 篇」。

      真机复现（CDP 真实点击）：
        勾选前  候选 1，on 0，已选 0/1
        点候选项 → on 1，已选 1/1，标记变成 ☑
        点 AI 总结 → toast「先选一条素材」

      原因：`current` 是**核准卡当前展示的那一条**（右侧表单绑定的条目），
      和左边的勾选列表是两个东西。用户从候选区勾了一条、但没去右边
      点开过任何条目时，`current` 就是 null —— 于是明明选了却被拒。

      而 `ids.length` 在上面已经检查过（为空会提前 return 并提示），
      payload.item_id 必然有值，这个判断纯属多余的拦路虎。
    */
    try {
      // v71v：合并模块已移除，这里只可能是单条 —— 不再需要
      // `parseBatch` 与 `merged_from` 那套判断。
      const r = await workbenchApi.parse(payload)
      parseResult.value = r
      parseText.value = r.content || ''
      // 关键：生成的内容要回写表单，否则「确认入库」保存的还是旧摘要。
      if (r.ok) form.value.ai_summary = parseText.value
      if (r.ok) {
        if (r.matched_by === 'local_layout' || r.matched_by === 'local_raw') {
          // 本地排版：没调大模型，产物只回显不落库，重跑是秒级
          toast(`已按模板排版 ${r.chars} 字（未调用大模型）`, 'success')
        } else {
          // 素材太短时后端会下调目标字数（如 73 字素材不可能写 800 字摘要），
          // 告诉用户实际按多少字生成，免得他以为程序没按要求做。
          const note = r.adjusted ? `（素材较短，目标已下调为 ${r.min_chars} 字）` : ''
          toast(`已生成 ${r.chars} 字${note}`, 'success')
        }
      } else {
        // 后端返回了业务失败（如「重试 3 次仍不足 800 字」）——
        // 把原因留在面板上，别只弹一句 toast 就没了。
        toast('生成失败：' + (r.error || '未知原因'), 'error')
      }
    } catch (e) {
      // 网络/500 异常：catch 里要把错误**留在面板上**。
      // 早先这里只弹 toast，parseResult 是 null → 错误区永远不显示，
      // 用户既看不到失败原因，也没有重试的抓手。
      parseResult.value = { ok: false, error: e.message || String(e) }
      toast('生成失败：' + e.message, 'error')
    } finally {
      parsingBusy.value = false
    }
  }

  /** 把解析结果送到原创区（sessionStorage 草稿）。 */
  function sendToOriginal() {
    if (!parseText.value) {
      toast('还没有解析结果', 'warn')
      return
    }
    saveDraft({
      title: form.value.title || current.value?.item?.title || '',
      body: parseText.value,
      tags: [...form.value.tags],
      source: current.value?.item?.id ? `item:${current.value.item.id}` : ''
    })
    toast('已送到原创区，可继续修改', 'success')
    router.push('/original')
  }

  return {
    templateId,
    templates,
    minChars,
    charPresets,
    parsingBusy,
    parseResult,
    parseText,
    summaryText,
    lastMode,
    loadTemplates,
    loadCandidates,
    sourceMode,
    selectedIds,
    candidates,
    pasteText,
    // v45：加工区审阅区（已总结文件名两行 + 点击切换）
    summaryFiles,
    activeSummaryIndex,
    activeSummary,
    selectSummaryFile,
    toggleCandidate,
    selectAllCandidates,
    clearCandidates,
    deletingCandidates,
    deletePickedCandidates,
    runParse,
    sendToOriginal
  }
}
