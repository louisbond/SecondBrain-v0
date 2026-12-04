/**
 * 加工区 · 核准上下文（v41 从 ProcessView.vue 抽出的组合式函数；v43 继续切片）。
 *
 * 拆分前 ProcessView.vue 851 行：队列加载、表单状态、AI 解析、分区树、
 * 标签交互全在一个 setup 里，模板又全在一个文件，改一个 toggle 要翻半天。
 *
 * v43：本文件只保留「队列 + 条目选择 + 表单骨架 + 确认/重析/跳过」主干；
 *   · 模板化解析 → composables/review/useParsePanel.js
 *   · 分区/标签交互 → composables/review/usePartitionsTags.js
 * 切片原则：函数体从原文件逐行搬出，未改业务逻辑。
 *
 * 子组件通过 useReview() 拿同一个上下文，**解构成顶层 ref 后模板可自动解包**。
 */
import { ref, computed, onMounted, onUnmounted, inject, provide, watch } from 'vue'
import { useRouter } from 'vue-router'
import { reviewApi, itemsApi, workbenchApi, searchApi } from '../api/client'
import { partitionsApi } from '../api/taxonomy'
import { createParsePanel } from './review/useParsePanel'
import { usePersisted } from './usePersisted'
import { bumpVault } from './useVaultRefresh'
import { createPartitionsTags } from './review/usePartitionsTags'
import { createSuggest } from './review/useSuggest'
import { createItemActions } from './review/itemActions'
import { REANALYZABLE, stageHint } from './review/stageHints'

const REVIEW_KEY = Symbol('review-context')

function createReviewContext() {
  /**
   * 全局 toast。`inject` 的返回类型是 `any | undefined`，
   * 直接调用会被 tsc 推断成"无参函数"（TS2554），所以显式标注签名。
   *
   * @type {(msg: string, type?: string, ms?: number) => void}
   */
  const toast = inject('toast')
  const refreshSignal = inject('refreshSignal')
  const router = useRouter()

  // ---------------- 队列 ----------------
  const queue = ref([])
  const manualQueue = ref([])
  const current = ref(null)
  const loading = ref(false)
  const saving = ref(false)

  // ---------------- 核准表单 ----------------
  const form = ref({
    title: '',
    ai_summary: '',
    personal_summary: '',
    tags: [],
    partitions: [],
    confirmed_related: []
  })
  const vocab = ref({ tags: [], partitions: [] })
  const partitionTree = ref([])
  const expanded = ref({})
  const newPartition = ref('')
  // 新建分区时「挂到」哪个父分区（null = 根分区）
  const newPartitionParent = ref(null)
  const reanalyzing = ref(false)

  const summaryTypeLabel = computed(() => {
    // 后端把 ai_summary_type 放在 payload.item 里（不是顶层）。
    // 以前读 current.ai_summary_type → 永远 undefined → 徽标永远是「要点式」，
    // 结构化摘要时会说谎。两处都兜一下，兼容将来的字段搬移。
    const t = current.value?.item?.ai_summary_type || current.value?.ai_summary_type
    return { bullets: '要点式', structured: '结构化', one_liner: '一句话' }[t] || '要点式'
  })

  /**
   * AI 来源的可读名称（v32）。
   *
   * 坑：`ai_model` 存的是**内部 provider 名**（openai_compat / ollama /
   * workbuddy），直接展示成 badge 就是「OPENAI_COMPAT」——
   * 用户完全不知道这是什么（截图里右上角那个）。
   * 现在映射成人话：「豆包（火山方舟）/ ollama 本地」。
   */
  const aiModelLabel = computed(() => {
    const m = String(current.value?.ai_model || '').toLowerCase()
    if (!m) return ''
    if (m.includes('openai_compat') || m.includes('ark') || m.includes('doubao')) {
      return '豆包（火山方舟）'
    }
    if (m.includes('ollama')) return 'ollama 本地'
    return m
  })

  /**
   * 这条素材当前处在哪一步（可读中文，替代裸状态码）。
   *
   * 状态 → 文案的映射统一放在 review/stageHints.js：
   * 原实现只映射了 4 个状态，最常见的 `extracted` 落进兜底分支，
   * 徽标直接显示 `EXTRACTED`。现在覆盖状态机全部取值，兜底也给中文。
   */
  const currentStageHint = computed(() => stageHint(current.value?.item?.status))

  // v31：采集完成后停在「原文就绪」，没跑过 AI。
  // 这时按钮该叫「AI 提取要点」而不是「重新分析」——语义完全不同。
  const isRawReady = computed(() =>
    ['raw_ready', 'extracted'].includes(current.value?.item?.status)
  )

  /** AI 总结是否已产出（v68）：没有摘要时不显示核准卡，避免"对着空表单核准"。
   *  用 ai_summary 非空判断而非状态 —— ai_failed 时用户手写过摘要也该能核准。 */
  const hasSummary = computed(() => {
    const fromItem = String(current.value?.item?.ai_summary || '').trim()
    const fromForm = String(form.value?.ai_summary || '').trim()
    return Boolean(fromItem || fromForm)
  })

  /**
   * 这条素材能不能在核准区入库（v70 收紧）。
   *
   * 用户要求流程是「审阅 → AI 总结 → 核准」，所以只有跑过 AI 的条目
   * （pending_review / ai_failed）才允许点「总结入库」。
   * 后端 `MANUAL_CONFIRMABLE` 已同步收紧，前后端一致，不会出现
   * "按钮能点但请求 400"。
   */
  const canConfirm = computed(() =>
    ['pending_review', 'ai_failed'].includes(current.value?.item?.status)
  )

  /**
   * 「重新分析」到底能不能点。
   *
   * 后端 `/api/items/{id}/retry` 只接受 extract_failed / ai_failed /
   * pending_review（以及带 asr_failed 的几种），对 raw_ready 直接 400
   * 「原文已就绪，直接去加工区生成摘要即可」，对 extracted 也没有分支。
   * 以前按钮不判状态，点了就是一条红色报错。现在按状态显隐，
   * 让用户只看到真正可用的入口（AI 总结在 ① 里）。
   */
  const canReanalyze = computed(() => REANALYZABLE.includes(current.value?.item?.status))

  /**
   * 加工队列的分组（v37 / 2026-11-16 修订；v70 收紧准入）。
   *
   * 三组按「下一步做什么」分：
   *   未加工 = 已入 A 层、还没跑 AI（raw_ready）
   *   待加工 = 手动点进加工队列（ready_to_parse）
   *   待入库 = AI 已生成，等人工核准（pending_review）
   *
   * v70（用户 2026-11-22）：「采集完的 a 层素材没进审阅区，直接到核准区了，
   * 逻辑上应该先进审阅区，审核通过再到 ai 总结候选框」。
   *
   * 所以这里只保留**审阅通过之后**的状态：
   *   · `extracted`（待审阅）→ 归采集区，不进加工区
   *   · `extract_failed` → 连正文都没有，更不该出现
   *   · `pending_review` → 已经 AI 总结完，归「待入库」而不是「未加工」
   *
   * `ai_failed` 保留：它已经审阅通过过（AI 挂了），要能重试。
   */
  const queueGroups = computed(() => {
    const manual = manualQueue.value || []
    const rawList = manual.filter((i) => ['raw_ready', 'ai_failed'].includes(i.status))
    const readyList = manual.filter((i) => i.status === 'ready_to_parse')
    return [
      { key: 'raw', label: '未加工', icon: '○', cls: '', items: rawList },
      { key: 'ready', label: '待加工', icon: '✎', cls: 'accent', items: readyList },
      { key: 'pending', label: '待入库', icon: '✚', cls: 'warn', items: queue.value }
    ]
  })

  /**
   * 点队列 chip = 选中该条目（打开右栏核准卡）。
   *
   * 坑（2026-11-16 审计）：以前这里对 raw_ready / ready_to_parse 只做
   * `toggleQueue` —— 点一下把条目在「未加工 / 待加工」之间来回搬，
   * **永远打不开**。于是「待加工」这一组里的条目既不能看也不能跑 AI，
   * 想看只能先把它退回未加工再点一次，实际是个死胡同。
   * 现在：单击一律选中；队列归属由核准卡头部的「加入/退回待加工」按钮控制。
   */
  async function pickQueue(item) {
    if (!item || !item.id) return
    await selectItem(item.id)
  }

  /** 把当前条目加入 / 退回加工队列（显式动作，不再藏在单击里）。 */
  async function toggleQueueState() {
    const item = current.value?.item
    if (!item?.id) return
    const st = item.status
    if (st !== 'raw_ready' && st !== 'ready_to_parse') {
      toast('只有「原文就绪 / 待加工」的条目能切换队列', 'warn')
      return
    }
    try {
      const r = await workbenchApi.toggleQueue(item.id)
      await loadQueue()
      await selectItem(item.id)
      toast(r?.status === 'ready_to_parse' ? '已加入「待加工」' : '已退回「未加工」', 'success')
    } catch (e) {
      toast('切换失败：' + (e.message || e), 'error')
    }
  }

  // v58：AI 建议的标签以前被这里排除掉，而模板里又没有别处渲染 suggested_tags，
  // 结果用户既看不到、也点不上（2026-11-20 反馈「个人手稿下方的标签逻辑有问题」）。
  // 现在：otherTags 只排除**已选**标签；建议标签单独给一个列表，模板里以
  // 「AI 建议」pending chip 的形式展示，点一下即加入。
  const otherTags = computed(() => {
    const used = new Set(form.value.tags)
    return (vocab.value.tags || [])
      .map((t) => (typeof t === 'string' ? t : t.name))
      .filter((name) => !used.has(name))
  })

  /** AI 建议但尚未采纳的标签。 */
  const suggestedTags = computed(() => {
    const used = new Set(form.value.tags)
    return (current.value?.suggested_tags || []).filter((t) => t && !used.has(t))
  })

  async function loadQueue() {
    loading.value = true
    try {
      const data = await reviewApi.pending()
      queue.value = data.items || []
      // manual 已包含 ai_failed（后端 MANUAL_CONFIRMABLE 覆盖），无需单独取
      manualQueue.value = data.manual || []
      const all = [...queue.value, ...manualQueue.value]
      if (all.length && !current.value) await selectItem(all[0].id)
      if (!all.length) current.value = null
    } catch (e) {
      toast('加载队列失败：' + e.message, 'error')
    } finally {
      loading.value = false
    }
  }

  async function loadVocab() {
    try {
      const [t, p] = await Promise.all([searchApi.vocabulary(), partitionsApi.list()])
      // 词表保持对象数组
      vocab.value = {
        tags: t.tags || [],
        partitions: p.partitions || []
      }
      partitionTree.value = p.tree || []
    } catch {
      /* 忽略 */
    }
  }

  /**
   * 手稿暂存（按条目 id）。
   *
   * 坑（2026-11-16 审计）：`selectItem` 每次都把 personal_summary 置空。
   * 用户写了半屏手稿、点另一条素材核对一下再切回来 —— 手稿没了，
   * 而且没有任何提示。手稿是用户自己写的东西，不能因为切条目就丢。
   * 现在切走时暂存，切回来原样带回（提交入库后由 confirm() 清掉）。
   */
  const manuscriptDrafts = new Map()

  // v71ap：自动建议总开关（默认关，避免升级后突然跑一堆本地推理）
  const autoSuggest = usePersisted('process.auto-suggest', false)

  // v58 / T2.9：并发选择 protective token —— 连点 A、B 时，
  // 后到的慢响应不能覆盖已经切到的新条目。
  let selectSeq = 0
  // v58：reanalyze 的 40 分钟轮询 token，切条目/卸载时 +1 即取消
  let reanalyzeSeq = 0

  async function selectItem(id) {
    const seq = ++selectSeq
    // 切走前先停掉上一条的轮询，否则 5s 后会把旧条建议写回新条
    stopSuggestTimer()
    // 切走前先存下当前这条已输入的手稿
    const prevId = current.value?.item?.id
    if (prevId && String(form.value.personal_summary || '').trim()) {
      manuscriptDrafts.set(prevId, form.value.personal_summary)
    }
    current.value = { id, item: { id } }
    try {
      const data = await reviewApi.get(id)
      // v58：期间用户又切了别的条目 → 丢弃这次迟到响应
      if (seq !== selectSeq) return
      current.value = data
      if (autoSuggest.value) requestSuggest({ quiet: true })
      form.value = {
        title: data.item.title || '',
        ai_summary: data.ai_summary || '',
        personal_summary: manuscriptDrafts.get(id) || '',
        // 不再预填 AI 建议标签：等用户写完手稿、点「按手稿生成」再出现
        tags: [],
        partitions: [...(data.suggested_partitions || [])],
        confirmed_related: (data.embedding_related || []).map((r) => r.note_path)
      }
      parseResult.value = null
      // 上次生成过的稿子要能接着改：从库里载入，避免「生成了但看不到」
      parseText.value = String(data.ai_summary || '')
    } catch (e) {
      toast('读取条目失败：' + e.message, 'error')
    }
  }

  // v63：归档建议改为按钮手动触发（实现在 composables/review/useSuggest.js）
  const { suggestLoading, requestSuggest, stopSuggestTimer } = createSuggest({ current, toast })

  // ---------------- 切片：模板化解析 / 分区标签交互 ----------------
  const parsePanel = createParsePanel({ toast, current, form, router })
  const partTags = createPartitionsTags({
    form,
    expanded,
    newPartitionParent,
    loadVocab,
    toast
  })
  // selectItem 要清 parseResult / 回填 parseText，所以要解构出来用
  const { loadTemplates, runParse, sendToOriginal, parseResult, parseText } = parsePanel

  /** 把解析结果送到原创区（跨页草稿，见 utils/draft.js）。 */
  async function confirm() {
    if (!current.value) return
    saving.value = true
    try {
      // 标签只来自用户手动勾选/手输，不再合并 AI 推荐的待定标签
      const tags = [...form.value.tags]
      const result = await reviewApi.confirm(current.value.item.id, {
        title: form.value.title,
        personal_summary: form.value.personal_summary,
        tags,
        partitions: form.value.partitions,
        confirmed_related: form.value.confirmed_related,
        ai_summary: form.value.ai_summary
      })
      // 已入库 → 清掉暂存手稿，避免下次误把旧稿带回
      manuscriptDrafts.delete(current.value.item.id)
      toast(result.digested ? '已入库（含手稿）' : '已入库，手稿待补', 'success')
      current.value = null
      await loadQueue()
      // v58：入库后首页文件树 / 知识图谱自动刷新
      bumpVault()
    } catch (e) {
      toast('入库失败：' + e.message, 'error')
    } finally {
      saving.value = false
    }
  }

  /**
   * 重新让 AI 分析当前条目（摘要/分区/标签不满意时用）。
   *
   * 只对后端真正支持的状态开放（见 canReanalyze）；raw_ready / extracted
   * 的入口是 ① 里的「AI 总结」，不是这里。
   *
   * 轮询判据改成**看状态机**而不是看「AI 活动是否在跑」：
   * retry 之后状态立刻变成 extracted，AI 跑完才回 pending_review。
   * 以前第一轮就查 active，任务还没起来时 active=false → 立刻 fetch →
   * 拿到旧摘要 → 弹「分析结束，但仍没有摘要」，是假失败。
   */
  async function reanalyze() {
    if (!current.value || reanalyzing.value) return
    if (!canReanalyze.value) {
      toast('这条素材不需要重新分析，用上面的「AI 总结」生成即可', 'warn')
      return
    }
    const itemId = current.value.item.id
    // v58 / T2.9：40 分钟轮询循环原来无法取消 —— 切条目后
    // 结束时的 selectItem(itemId) 会把选中项抢回旧条目；组件卸载后仍在跑。
    const token = ++reanalyzeSeq
    const alive = () => token === reanalyzeSeq
    reanalyzing.value = true
    try {
      await itemsApi.retry(itemId)
      if (!alive()) return
      toast('已重新提交分析，稍等片刻…', 'success')
      const deadline = Date.now() + 40 * 60 * 1000
      let idle = 0
      while (Date.now() < deadline && alive()) {
        await new Promise((r) => setTimeout(r, 3000))
        if (!alive()) return
        let active = false
        try {
          const p = await workbenchApi.progress()
          active = !!p?.ai?.active
        } catch {
          /* 进度接口偶发失败 → 当作没在跑，下面用状态判断 */
        }
        const data = await reviewApi.get(itemId)
        if (!alive()) return
        const st = data?.item?.status
        if (st === 'pending_review' || st === 'ai_failed') {
          await selectItem(itemId)
          toast(
            data.ai_summary ? '重新分析完成' : '分析结束，但仍没有摘要（可看提示或改模板）',
            data.ai_summary ? 'success' : 'warn'
          )
          return
        }
        if (active) {
          idle = 0
          continue
        }
        idle += 1
        // 连续两轮既没在跑、状态也没到终点 → 认定这一轮没产出，别无限等
        if (idle >= 2) break
      }
      if (alive()) {
        await selectItem(itemId)
        toast('分析仍在后台执行，先别重复点击，稍后刷新看结果', 'warn')
      }
    } catch (e) {
      if (alive()) toast('重新分析失败：' + e.message, 'error')
    } finally {
      // 只有当前这一轮才能清标志；被取消时新循环可能已接手
      if (alive()) reanalyzing.value = false
    }
  }

  async function skip() {
    if (!current.value) return
    try {
      await reviewApi.skip(current.value.item.id)
      toast('已跳过', 'info')
      current.value = null
      await loadQueue()
    } catch (e) {
      toast('跳过失败：' + e.message, 'error')
    }
  }

  watch(refreshSignal, () => {
    loadQueue()
    loadVocab()
  })

  // 勾选瞬间给当前条出建议；关掉则停掉在途轮询，不再显示/生成
  watch(autoSuggest, (on) => {
    if (on && current.value?.item?.id) requestSuggest({ quiet: true })
    else stopSuggestTimer()
  })

  // v70：条目级动作（改名 / 删除 / 外部改名同步）搬到 review/itemActions.js
  // —— 本文件有 500 行棘轮，三个函数加起来近百行。
  const itemActions = createItemActions({
    toast,
    current,
    form,
    loadQueue
  })

  onMounted(async () => {
    window.addEventListener('sb:item-updated', itemActions.onItemUpdated)
    await loadQueue()
    await loadVocab()
    loadTemplates()
  })

  onUnmounted(() => {
    window.removeEventListener('sb:item-updated', itemActions.onItemUpdated)
    stopSuggestTimer()
    // v58：中断 reanalyze 的 40 分钟轮询，否则卸载后仍在拉接口
    reanalyzeSeq += 1
  })

  return {
    queue,
    manualQueue,
    current,
    loading,
    saving,
    form,
    vocab,
    partitionTree,
    expanded,
    newPartition,
    newPartitionParent,
    reanalyzing,
    ...itemActions,
    ...parsePanel,
    summaryTypeLabel,
    aiModelLabel,
    currentStageHint,
    hasSummary,
    canConfirm,
    isRawReady,
    canReanalyze,
    queueGroups,
    otherTags,
    suggestedTags,
    suggestLoading,
    autoSuggest,
    requestSuggest,
    pickQueue,
    toggleQueueState,
    loadQueue,
    loadVocab,
    loadTemplates,
    runParse,
    sendToOriginal,
    selectItem,
    ...partTags,
    confirm,
    reanalyze,
    skip
  }
}

/** 由 ProcessView 在 setup 顶层调用：创建上下文并下发给所有核准子组件。 */
export function provideReview() {
  const ctx = createReviewContext()
  provide(REVIEW_KEY, ctx)
  return ctx
}

/** 子组件调用；漏了 provideReview 时立刻报错，而不是拿到 undefined 静默失败。 */
export function useReview() {
  const ctx = inject(REVIEW_KEY, null)
  if (!ctx) throw new Error('useReview() 必须在 provideReview() 的子组件中调用')
  return ctx
}
