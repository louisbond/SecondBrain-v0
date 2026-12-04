import { computed, inject, ref, watch } from 'vue'
import { buildEmptyDiag } from './emptyDiag'
import { createReviewLifecycle } from './reviewLifecycle'
import { workbenchApi, itemsApi } from '../../api/client'
import { layoutTargetId, layoutVersion, bumpLayout } from '../useLayoutTarget'
import { layoutApi } from '../../api/layout'
import { startReviewPoll } from './reviewPoll'
import { peekPendingFocus, takePendingFocus } from './focusRequest'
import { pickBody, splitBody } from './bodyText'
import { isApproveReady } from './stages'
import { createDetailLoader } from './detailLoader'
import { shouldReloadOnStageChange } from './stageWatch'
import { deleteMany, describeDeleteResult, askDeleteConfirm } from './bulkDelete'
import { bumpVault } from '../useVaultRefresh'
import { useGlobalTasks } from '../useGlobalTasks'

/**
 * 审阅区（采集区）的状态与动作（v47 抽出）。
 *
 * 抽出的原因：ReviewSection.vue 加完「多选 / 全选 / 重命名 / 审阅通过 /
 * 编辑正文」后到 548 行，超过前端单文件 500 行硬上限。
 * 这里只放逻辑，模板与样式留在组件里。
 *
 * 关键语义（v70 重定义）：
 *   · 只列 `extracted`（待审阅）——采集刚抓回原文、**还在缓存区**的那一批；
 *   · 「审阅通过」= `confirm-collect`：把缓存区草稿搬进 A 层（入库）
 *     → 状态 raw_ready → 自动出现在加工区的「AI 总结」候选里；
 *   · 「编辑」改的是采集到的原文，保存会同步写回缓存区文件。
 *
 * v70（用户 2026-11-22）：「采集完的 a 层素材没进审阅区」。
 * 原因是这个 composable **完全没有轮询** —— loadList 只在挂载和各动作后调。
 * 后台 worker 把条目推到 extracted 时没人去看，审阅区就一直空着。
 * 现在补了 3 秒轮询（页面不可见时跳过），与采集区的节奏保持一致。
 */

/**
 * v64：改成**模块级单例**。
 *
 * 以前每次调用都新建一套 state，结果审阅区（ReviewSection）与采集区主壳
 * （WorkbenchView）各持一份「当前选中」，点文件只改了其中一份 ——
 * 用户看到的就是「选了半天没反应、下面的正文不跟着变」。
 * 现在统一一份状态，选中即全局生效。
 */
let _ctx = null

export function useWorkbenchReview() {
  if (!_ctx) _ctx = createReviewContext()
  return _ctx
}

function createReviewContext() {
  /** toast 由 App 注入（独立挂载时可能没有，用可选调用兜底）。 */
  const toast = inject('toast', null)

  // 审阅区的两张状态白名单（展示用 / 可审阅通过用）在 review/stages.js。
  // 为什么必须分开、为什么 extracting 只进展示不进准入，见那个文件的开头注释。

  const items = ref([])
  const selectedId = ref(null)

  const err = ref('')
  const deleting = ref(false)
  const approving = ref(false)
  const modal = ref(null)

  // 正文加载（含 loadedId 去重）在 review/detailLoader.js。
  //
  // **必须在这里就创建**：下面的 bodyLines / layoutBody 会立刻引用 `detail`。
  // 放在 300 行之后会触发 TDZ：`Cannot access 'detail' before initialization`
  // （v70d 真的白屏过一次，见 2026-11-23 日记）。
  const { detail, loadingDetail, loadedId, loadDetail } = createDetailLoader({ err })

  // ---- v47：多选 / 重命名 / 审阅通过 / 编辑正文 ----
  const multiMode = ref(false)
  const checked = ref(new Set())
  // v60：审阅区只有一个内容框（ContentEditor），编辑缓冲直接跟着它走。
  // 用户实测过「在框里改完点完成没保存」——因为父组件没绑 v-model/@save。
  const editBody = ref('')
  const savingEdit = ref(false)

  /** 有可操作对象（当前一条或勾选了若干）。 */
  const canAct = computed(() => !!current.value || checked.value.size > 0)

  /* 可审阅通过的条目：用 isApproveReady（比展示白名单窄，排除正文
   * 还是占位的 extracting）。白名单在 review/stages.js。 */
  const approvable = computed(() => {
    if (multiMode.value && checked.value.size) {
      return files.value.filter((f) => checked.value.has(f.id) && isApproveReady(f))
    }
    return current.value && isApproveReady(current.value) ? [current.value] : []
  })
  const canApprove = computed(() => approvable.value.length > 0)
  const allChecked = computed(
    () => files.value.length > 0 && files.value.every((f) => checked.value.has(f.id))
  )

  function toggleCheck(id) {
    const next = new Set(checked.value)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    checked.value = next
  }

  function toggleAll() {
    checked.value = allChecked.value ? new Set() : new Set(files.value.map((f) => f.id))
  }

  /* v71g：模板给解构出的 ref 赋值不回写 .value → 必须走 setter。 */
  function setMultiMode(v) {
    multiMode.value = Boolean(v)
    if (!v) checked.value = new Set()
  }
  function setLayoutPromptId(v) {
    layoutPromptId.value = Number(v) || 0
  }
  function onMultiToggle() {
    if (!multiMode.value) checked.value = new Set()
  }

  /* 单击文件名：选中 + 刷详情，并通知外部（v64：两处选的必须是同一条）。 */
  function selectOnly(it) {
    selectedId.value = it.id
    loadDetail(it.id)
    try {
      pickHook?.(it)
    } catch {
      /* 外部没接也不影响选中 */
    }
  }

  /* v64：外部联动钩子（审阅区选中 → 下方正文/配图跟着切）。 */
  let pickHook = null
  function onPick(fn) {
    pickHook = typeof fn === 'function' ? fn : null
  }

  /** 重命名：改标题（同步重命名 A 层文件，若已落盘）。 */
  async function renameCurrent() {
    const it = current.value
    if (!it) return
    const next = window.prompt('新的标题', it.title || '')
    if (next === null) return
    const title = String(next).trim()
    if (!title || title === it.title) return
    try {
      await itemsApi.patch(it.id, { title })
      toast?.('已重命名', 'success')
      await loadList()
    } catch (e) {
      toast?.('重命名失败：' + (e.detail || e.message || e), 'error')
    }
  }

  /** 审阅通过：落 A 层 md（入库）→ 状态进「待加工」。支持多选批量。 */
  async function approve() {
    const list = approvable.value
    if (!list.length || approving.value) return
    approving.value = true
    let ok = 0
    let fail = 0
    try {
      for (const it of list) {
        try {
          await itemsApi.confirmCollect(it.id)
          ok += 1
        } catch {
          fail += 1
        }
      }
      toast?.(
        fail ? `已通过 ${ok} 篇，${fail} 篇失败` : `已通过 ${ok} 篇，已入库并进入待加工`,
        fail ? 'warn' : 'success'
      )
      checked.value = new Set()
      await loadList()
      // v58：A 层 md 已落盘 → 通知首页文件树 / 知识图谱重新拉取
      if (ok) bumpVault()
      // v68：审阅通过会改状态（extracted → raw_ready），任务栏分组数字跟着变。
      // 任务栏已改成"空闲不轮询"，所以每个改状态的动作都要负责推它一次。
      if (ok) useGlobalTasks().refresh()
    } finally {
      approving.value = false
    }
  }

  /**
   * 保存内容框里的修改。
   *
   * v71i（用户 2026-11-29）：排版模块已移除，内容框永远显示原文，
   * 所以**一律写 `raw_text`**。
   *
   * 以前是「有排版稿就写 layout_text」—— 那样用户在界面上改的明明是
   * 原文，却写进了 layout_text，`raw_text` 一个字没变。下次打开还是
   * 旧的原文，等于"改了没保存"。这个 bug 跟着排版稿优先级一起消失了。
   */
  async function saveBody() {
    const it = current.value
    if (!it || savingEdit.value) return
    savingEdit.value = true
    try {
      const payload = { raw_text: editBody.value }
      await itemsApi.patch(it.id, payload)
      toast?.('内容已保存', 'success')
      await loadDetail(it.id)
      await loadList()
    } catch (e) {
      toast?.('保存失败：' + (e.detail || e.message || e), 'error')
    } finally {
      savingEdit.value = false
    }
  }

  /* v70s：列表已由后端 review-queue 查好，前端**不再二次 filter** ——
   * 双份白名单不一致正是「任务栏有数字、审阅区空着」反复出现的原因。 */
  const files = computed(() => items.value)

  const current = computed(
    () => files.value.find((i) => i.id === selectedId.value) || files.value[0] || null
  )

  /**
   * 正文行数组（弹窗要行号，所以切分）。
   *
   * v70c：清洗逻辑在 review/bodyText.js —— 剔掉转写占位
   * `（等待本地视频转写）`，只剩骨架时算空，内容框据此走空态。
   */
  const bodyLines = computed(() => {
    /*
     * v70x（用户 2026-11-24）：「文件名要和原文对的上，不然原文区不就成了假的」。
     *
     * 这里是**最后一道守卫**：detail 必须属于当前选中的那条才敢显示。
     *
     * 为什么需要两层防护：detailLoader 在切条目时已经清空 detail 了，
     * 但那是"发起请求时"的清理；如果两次切换非常快（连点两个文件名），
     * 先发的请求可能后返回，把 detail 覆盖成旧条目的正文 ——
     * 文件名是 B、正文是 A，比"空白"糟糕得多。
     *
     * 所以这里按 id 校验：不匹配就当没有正文（宁可走空态/加载态）。
     * 核准区不需要这一层，因为它的 current 是一个对象，标题和正文天然同源。
     */
    const cur = current.value
    const d = detail.value
    if (!d) return []
    if (cur && d.item_id != null && Number(d.item_id) !== Number(cur.id)) return []
    // v71ab：不能写 `d.body || d.text`。body（A 层 md）可能只有转写占位，
    // 虽然是非空字符串但清洗后为空 —— 短路会让 raw_text 里已有的正文
    // 永远显示不出来（告警说 3504 字、原文框却空）。
    return splitBody(pickBody(d))
  })

  /* 完整正文（格子截断显示，弹窗看全部）。 */
  const detailBody = computed(() => bodyLines.value.join('\n'))

  /*
   * v71i（用户 2026-11-29）：「排版完后原文无法切换了，把排版模块去掉」。
   *
   * ## 原文被遮蔽的真因
   *
   * 原来的同步是：
   *
   *     显示缓冲 = layoutBody 或 detailBody（短路取第一个真值）
   *
   * `layoutBody` 取自 `detail.layout_text`。一旦某条素材被应用过排版，
   * 它的 `layout_text` 就永久存在（写进了 md 的 frontmatter），
   * 于是 **正文框从此永远显示排版稿，原文彻底看不到**。
   *
   * 用户报的「排版完后原文无法切换了」就是这个 —— 不是切换按钮坏了，
   * 是根本没有"显示原文"这个选项：`||` 短路让 `detailBody` 永远轮不上。
   *
   * ## 现在的做法
   *
   * 排版模块整体移除，正文框**只显示原文**。
   * `layout_text` 字段保留在数据库/md 里（历史数据不删，避免丢用户的稿），
   * 只是不再参与审阅区的显示。
   *
   * 保留 `layoutBody` 这个 computed 是因为 `saveBody` 还要判断
   * "这条以前有没有排版稿"来决定写哪个字段 —— 但**不再影响显示**。
   */
  const layoutBody = computed(() => String(detail.value?.layout_text || ''))

  /* 内容框永远显示原文。 */
  watch(
    detailBody,
    () => {
      editBody.value = detailBody.value
    },
    { immediate: true }
  )

  /**
   * 当前选中素材的 id —— 供采集区那一行的「排版提示词」使用。
   *
   * 采集区的「排版提示词」在「保留音频」那一行（用户指定的位置），
   * 而当前选中的是审阅区里的那条。两个组件是兄弟，
   * 所以用模块级状态把 id 传过去（比事件冒泡简单，也不会耦合布局）。
   *
   * v66：同时把选中同步给采集上下文（`useWorkbench` 的 current）——
   * 转录卡 / 时间轴 / 配图工具栏 / 失败补救现在都渲染在审阅格内部，
   * 它们读的都是采集上下文的 current。以前只有「点文件名」才同步，
   * 首次进页面（默认选第一篇）不同步，会看到「正文是第一篇、
   * 配图/转录卡却是另一篇」的错位。
   */
  watch(
    current,
    (c) => {
      layoutTargetId.value = c?.id ?? null
      if (c?.id) {
        try {
          pickHook?.(c)
        } catch {
          /* 外部没接也不影响选中 */
        }
      }
    },
    { immediate: true }
  )

  /**
   * 来源标签：把平台代号翻成人话。
   * 以前直接展示 internal 代号（local / douyin），用户看不出那是什么。
   */
  const sourceLabel = computed(() => {
    const p = String(current.value?.platform || '')
    const map = {
      local: '本地导入',
      douyin: '抖音',
      bilibili: 'B 站',
      xiaohongshu: '小红书',
      weixin: '微信',
      kuaishou: '快手',
      weibo: '微博',
      zhihu: '知乎'
    }
    return map[p.toLowerCase()] || p || ''
  })

  /** 空列表时的自检结论（v70t）。非空则说明"为什么空"。 */
  const emptyDiag = ref('')

  /**
   * 是否正在读取列表（v71r）。
   *
   * 空列表 + 还没读完时，界面不该断言「还没有待审阅的素材」——
   * 用户截图那次任务栏写着「5 待审阅」，审阅区却说「还没有」，
   * 数据其实在，只是这一帧还没拉到。误导性比空白更糟。
   */
  const loadingList = ref(false)

  async function loadList() {
    loadingList.value = true
    try {
      /* v70s：改走后端 review-queue（和核准区同一套路）。以前是前端拉
       * 全量再 filter，四环任一失效就变空 —— 这是反复复发的根因。 */
      const d = await workbenchApi.reviewQueue(500)
      items.value = d.items || []
      err.value = ''
      /*
       * 选中项的处理（v70af 修正）。
       *
       * 原判断是 `if (!current.value) 重选第 1 条` —— 只在"没有选中"时才重选。
       *
       * **但审阅通过之后 `current` 并不会变成 null**：它仍指向刚通过的那条，
       * 而那条已经从队列里移除了。于是：
       *   · `current` 有值 → 不重选
       *   · 但 `current` 已不在 `files` 里 → `approvable` 为空 → `canApprove=false`
       *   · **「审阅通过」按钮从此永久灰掉**
       *
       * 实测（2026-11-25，一次导入 10 个素材）：
       *   通过第 1 条后，第 2 次点就报「无可审阅项」，剩下 9 条永远卡在
       *   `extracted` —— 用户只能一条一条手动点开文件名再通过。
       *
       * 正确判据是"选中的那条**还在不在当前列表里**"，而不是"有没有选中"。
       * 换成这个判据后：正常刷新（选中项仍在）不会被弹回第 1 篇，
       * 通过/删除之后则会自动前进到下一条。
       */
      // v70bd：外部指定了要选中的条目（任务状态页跳过来）→ 优先它。
      // 意图存在 focusRequest 模块里（读后即清，不会反复拽回）。
      // v71aq：只读 peek，条目转写期间不在队列时保留意图，回归后自动选中
      const want = peekPendingFocus()
      if (want !== null) {
        if (items.value.some((it) => it.id === want)) {
          takePendingFocus()
          selectedId.value = want
          await syncEmptyDiag()
          return
        }
        // 不在当前队列里（可能已入库/已删）→ 忽略，走默认选中
      }
      const stillThere =
        selectedId.value !== null && items.value.some((it) => it.id === selectedId.value)
      if (!stillThere) selectedId.value = files.value[0]?.id ?? null
      await syncEmptyDiag()
    } catch (e) {
      err.value = String(e.message || e).slice(0, 80)
      emptyDiag.value = ''
    } finally {
      // v71r：无论成功失败都要复位 —— 否则一次失败会让界面永久停在
      // 「正在读取审阅列表…」，比原来的误导文案更糟。
      loadingList.value = false
    }
  }

  /*
   * 空列表自检（v70t）；v71c 诊断非空时重拉队列（见 emptyDiag.js）。
   *
   * ## v71m（用户 2026-11-30）修的两个问题
   *
   * 用户原话：「审阅区的老毛病，为什么非得重启才能刷新，【刷新】按钮和
   * 没改一样」「切换失常」。
   *
   * ### ① `diagRetried` 让自愈只发生一次，之后永久失效
   *
   * 原来的 `diagRetried` 是**模块级**布尔值：自检发现异常 → 重拉一次 →
   * 置 true → **从此再也不重拉**。
   *
   * 如果那一次重拉恰好碰上后端还没就绪（刚启动、迁移没跑完、配置在加载），
   * 拿回来还是空 → 自愈机会用光 → 之后无论等多久、点多少次刷新都不会再试。
   * **只有重启程序（重新执行模块顶层代码，布尔值归 false）才能恢复。**
   * 这就是"非得重启"的确切机制。
   *
   * 改成**按空结果次数衰减重试**：只要还是空的就继续允许重试，
   * 但间隔递增（3s → 6s → 12s，封顶 30s），避免空库时空转打接口。
   * 一旦拿到非空结果，计数归零。
   *
   * ### ② 重拉后强改 `selectedId` 导致"切换失常"
   *
   * 原来那一行 `selectedId = list[0]` 是无条件的：只要重拉成功且当前
   * 选中项不在新列表里，就**强行跳到第一篇**。
   *
   * 而 `loadList` 每 3 秒跑一次，`syncEmptyDiag` 会被反复调用 ——
   * 用户正在看第 3 篇，某次重拉拿到一个「暂时不含该条」的列表
   * （后端查询瞬间的中间态），选中项就被抢回第 1 篇。
   * 表现就是"点了 A 显示 B / 切换失常"。
   *
   * 修法：**只在"确实没有选中项"时才默认选第一篇**。已经有选中项就
   * 尊重它，哪怕它暂时不在列表里（详情框还能显示它）。
   */
  let emptyRetries = 0
  let lastRetryAt = 0
  async function syncEmptyDiag() {
    if (items.value.length > 0) {
      emptyDiag.value = ''
      emptyRetries = 0
      lastRetryAt = 0
      return
    }
    try {
      const st = await workbenchApi.status(50)
      emptyDiag.value = buildEmptyDiag(items.value.length, st && st.stats)
    } catch (e) {
      emptyDiag.value = `空列表自检失败：${String(e.message || e).slice(0, 60)}`
    }
    if (!emptyDiag.value) return

    // 递减重试：空库时不空转，但也不"试一次就永久放弃"
    const backoff = Math.min(3000 * 2 ** emptyRetries, 30000)
    const now = Date.now()
    if (emptyRetries > 0 && now - lastRetryAt < backoff) return
    lastRetryAt = now
    emptyRetries = Math.min(emptyRetries + 1, 4)

    try {
      const list = (await workbenchApi.reviewQueue(500)).items || []
      if (!list.length) return
      items.value = list
      emptyDiag.value = err.value = ''
      emptyRetries = 0
      // 只在真的没有选中项时才默认选第一篇 —— 有选中项就不抢
      if (selectedId.value === null || selectedId.value === undefined) {
        selectedId.value = list[0]?.id ?? null
      }
    } catch {
      /* 保持原诊断，它此时是对的 */
    }
  }
  watch(selectedId, (id) => loadDetail(id))

  /* 转写完成时自动重拉正文（v70c）：轮询只刷列表不刷正文，
   * 素材 extracting→extracted 后内容框会停在旧值。判定在 detailLoader.js。 */
  let prev = { id: null, status: '' }
  watch(current, (c) => {
    const curId = c?.id ?? null
    const curStatus = String(c?.status || '')
    if (
      shouldReloadOnStageChange({
        prevStatusId: prev.id,
        prevStatus: prev.status,
        curId,
        curStatus,
        loadedId: loadedId.value,
        saving: savingEdit.value
      })
    ) {
      void loadDetail(curId)
    }
    prev = { id: curId, status: curStatus }
  })

  // 排版完成 → 重新拉正文与排版结果（排版器在采集区那一行）
  watch(layoutVersion, () => {
    if (current.value?.id) loadDetail(current.value.id)
  })

  // ---- v58：排版（从采集区搬进审阅区，紧贴内容框） ----
  // 用户要求「提示词的原始改为无，即内容应该是无或不排版；有排版需求时自己添加，
  // 最终也只有排版后的文件显示和入库」。所以这里只提供「选一条提示词 → 排版」，
  // 选「无」= 清掉排版稿、审阅框回到原文/转写。
  const layoutPrompts = ref([])
  const layoutPromptId = ref(0)
  const applying = ref(false)

  const layoutOptions = computed(() => [
    { value: 0, label: '无（不排版）', hint: '入库就是原文/转写，不生成排版稿' },
    ...layoutPrompts.value.map((p) => ({ value: Number(p.id), label: p.name || `#${p.id}` }))
  ])

  async function loadLayoutPrompts() {
    try {
      const d = await layoutApi.list()
      layoutPrompts.value = d.prompts || d.items || []
    } catch {
      layoutPrompts.value = []
    }
    try {
      layoutPromptId.value = Number(await layoutApi.selected()) || 0
    } catch {
      layoutPromptId.value = 0
    }
  }

  /**
   * 新建排版模板（v70z，用户 2026-11-24）：「【排版模板】的列表中还要有
   * 添加模板的功能（参考创作要求里的那个）」。
   *
   * 复用 `layoutApi.create`（后端 /api/workbench/layout-prompts 早就支持），
   * 前端之前只是没给入口 —— 用户只能去设置页加，审阅时想加得跳走一趟。
   */
  async function createLayoutPrompt({ name = '', body = '' } = {}) {
    // TemplateListSelect 的 create 事件只传一个对象：{ name, body }。
    const n = String(name || '').trim()
    if (!n) {
      toast?.('模板名称不能为空', 'warn')
      return
    }
    try {
      const r = await layoutApi.create(n, body)
      const newId = Number((r && (r.id || (r.prompt && r.prompt.id))) || 0)
      await loadLayoutPrompts()
      if (newId) layoutPromptId.value = newId
      toast?.(`已添加模板「${n}」`, 'success')
    } catch (e) {
      toast?.('添加模板失败：' + (e.message || e), 'error')
    }
  }

  /** 删除排版模板（内置的删不掉，后端会拒绝）。 */
  async function removeLayoutPrompt(opt) {
    // delete 事件传的是选项对象，value 才是后端 id。
    const pid = Number(opt?.value ?? opt) || 0
    if (!pid) return
    try {
      await layoutApi.remove(pid)
      if (Number(layoutPromptId.value) === pid) layoutPromptId.value = 0
      await loadLayoutPrompts()
      toast?.('已删除模板', 'success')
    } catch (e) {
      toast?.('删除模板失败：' + (e.message || e), 'error')
    }
  }

  /** 对当前素材应用所选的排版提示词；选「无」则清掉已存的排版稿。 */
  async function applyLayout() {
    const it = current.value
    if (!it || applying.value) return
    applying.value = true
    try {
      const pid = Number(layoutPromptId.value) || 0
      const r = await layoutApi.apply(it.id, pid, '')
      if (r && r.ok === false) throw new Error(r.error || '排版失败')
      toast?.(pid ? '已排版：入库时用这份排版稿' : '已恢复原文（不排版）', 'success')
      await loadDetail(it.id)
      bumpLayout()
    } catch (e) {
      toast?.('排版失败：' + (e.message || e), 'error')
    } finally {
      applying.value = false
    }
  }

  /** 点文件名 → 选中并打开弹窗看详情。 */
  async function openDetail(it) {
    selectedId.value = it.id
    if (loadedId.value !== it.id) await loadDetail(it.id)
    modal.value?.open()
  }

  /**
   * 删除素材 —— 多选态下批量删，否则删当前那一条。
   *
   * v70（用户 2026-11-22）：「多选全选在删除时不起作用，只能一个个删减」。
   * 根因是这个函数以前**只删 current**，没看 `checked`，勾选是纯装饰。
   * 现在按勾选决定范围，逐条删（单条失败不影响其它），实现见 bulkDelete.js。
   *
   * 二次确认用阻塞式 confirm（与核准卡同一套手势），删除前把清单摊开 ——
   * 一次删 20 条却只弹一句"删除选中项？"是不可接受的风险。
   */
  async function removeCurrent() {
    if (deleting.value) return
    const targets =
      multiMode.value && checked.value.size
        ? files.value.filter((f) => checked.value.has(f.id))
        : current.value
          ? [current.value]
          : []
    if (!targets.length) return

    if (!(await askDeleteConfirm(targets))) return

    deleting.value = true
    try {
      const res = await deleteMany(targets)
      const msg = describeDeleteResult(res)
      toast?.(msg.text, msg.type)
      modal.value?.close()
      // 删完必须清勾选：残留 id 会让下一次批量算错范围
      checked.value = new Set()
      selectedId.value = null
      detail.value = null
      await loadList()
      if (res.ok) bumpVault()
    } finally {
      deleting.value = false
    }
  }

  // ---- 生命周期：由宿主组件显式驱动（v71r，见 review/reviewLifecycle.js）----
  //
  // 本 composable 是模块级单例，它内部的 onMounted 只对**第一个**宿主生效。
  // 切走再切回来时那个钩子不会再跑，轮询就永久停了 ——
  // 这正是用户报的「非得重启才能刷新」。
  //
  // 实现与完整来龙去脉在 reviewLifecycle.js。
  const { activate, deactivate } = createReviewLifecycle(
    { loadLayoutPrompts, loadList, selectedId, current, loadDetail },
    startReviewPoll
  )

  return {
    items,
    selectedId,
    activate,
    deactivate,
    detail,
    loadingDetail,
    err,
    deleting,
    approving,
    modal,
    multiMode,
    setMultiMode,
    checked,
    editBody,
    savingEdit,
    files,
    emptyDiag,
    loadingList,
    current,
    canAct,
    canApprove,
    allChecked,
    bodyLines,
    detailBody,
    layoutBody,
    layoutPrompts,
    layoutPromptId,
    setLayoutPromptId,
    layoutOptions,
    createLayoutPrompt,
    removeLayoutPrompt,
    applying,
    applyLayout,
    sourceLabel,
    loadList,
    loadDetail,
    openDetail,
    removeCurrent,
    toggleCheck,
    toggleAll,
    onMultiToggle,
    selectOnly,
    onPick,
    renameCurrent,
    approve,
    saveBody
  }
}
