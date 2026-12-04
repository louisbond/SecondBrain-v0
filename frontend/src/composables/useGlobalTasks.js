/**
 * 全局任务状态（单例）。
 *
 * 顶栏任务条、侧边栏计数、采集段的「现在在跑什么」读的都是这一份，
 * 所以刷新只在这里起一次 —— 三处各自打接口会变成一次三个请求。
 *
 * v67（2026-11-21 用户要求「任务栏，去掉图中 5 秒一次的刷新」）：
 *   · **去掉了 5 秒定时轮询与 1 秒读秒**。任务条上不再有「⟳ 3s」。
 *   · 数据改成**事件驱动**刷新：提交/终止/切页/窗口聚焦时拉一次；
 *     正在跑任务时另有一套"跟着任务走"的节奏（见下面的 FAST_INTERVAL），
 *     任务全空闲就完全不发请求 —— 这也是用户想要的效果：
 *     闲着的时候任务栏不该一直打接口。
 *
 * v70（2026-11-22 用户改回周期刷新）：
 *     用户实测「没点解析，状态栏也没更新」，要求「改为周期性更新状态」。
 *     v67 的"空闲完全不轮询"是这件事的直接原因：后台 worker 把条目从
 *     queued 推到 extracted 时，前端没有任何请求会去看，界面数字就停在旧值，
 *     直到用户切页或手动点刷新。
 *
 *     现在恢复**固定节奏轮询**，但分两档，避免空闲时白烧 CPU：
 *       · 有任务在跑 → 2 秒
 *       · 全空闲     → 6 秒（只为跟上后台状态变化，不需要很快）
 *     页面不可见时仍然完全跳过（document.hidden），切回前台立刻补一次。
 *
 * 说明：这里**不做本地秒表**。AI 的秒数由 AiProgressBar 每秒自增显示，
 * 任务条只显示服务端的百分比，避免两个数字各走各的。
 */
import { computed, ref, getCurrentScope, onScopeDispose } from 'vue'
import { collectApi, workbenchApi } from '../api/client'
import { STAGE_SEQUENCE, deriveStage, kindLabel } from './stageDerive'
// v71j：分组定义与「状态→分组」映射抽到 taskStages.js（本文件守 700 行棘轮）
import { STAGE_GROUPS as STAGES, stageForStatus } from './taskStages'

/*
 * v71j：`stageForStatus` 从 `taskStages.js` 来，但这里**再导出一次** ——
 * 它是"任务分组"这件事的公共语义，调用方（StatusView）不该知道它被
 * 拆到了哪个文件。少一层 import 路径的记忆负担，也避免以后有人
 * 又从 `useGlobalTasks` 里实现一遍。
 */
export { stageForStatus }
import { emitDataChanged } from './dataSync'
import { isStalled, minutesSinceProgress, stallText } from './taskStall'
// v72c：上传失败（没建 item）也要显示在任务条，独立 composable 避免本文件超限
import { failureItems, uploadFailures } from './uploadFailures'
import { REVIEWABLE } from './review/stages'

/**
 * 任务统计（后端 /api/jobs/stats 的形状）。
 *
 * 显式标注 by_status：`ref({})` 会被推断成 `{}`，
 * 于是下面 `stats.value.by_status` 在 tsc 眼里是"属性不存在"。
 *
 * @type {import('vue').Ref<{by_status?: Record<string, number>, [k: string]: unknown}>}
 */
const stats = ref({})
const progress = ref(null)
/** 最近一次刷新错误（后端重启时会短暂出现，界面上不弹窗） */
const lastError = ref('')

/**
 * 轮询间隔（秒）。
 *
 * v70：恢复固定节奏 —— 用户要求「周期性更新状态」。
 * `BUSY` 用于有任务正在跑（进度条必须动），`IDLE` 用于全空闲
 * （只为跟上后台状态变化：采集完成、转写结束、审阅通过等）。
 */
const FAST_INTERVAL = 2
const IDLE_INTERVAL = 6

let pollTimer = null
let users = 0

async function pullProgress() {
  try {
    progress.value = await workbenchApi.progress()
    lastError.value = ''
  } catch (e) {
    lastError.value = String(e?.message || e)
  }
}

async function pullStats() {
  try {
    stats.value = await collectApi.stats()
  } catch (e) {
    // v72c：不清零（避免闪一下全 0），但要把原因记下来 ——
    // 以前完全静默，任务条常年 0 而没有任何线索，只能靠猜。
    lastError.value = `任务计数读取失败：${e?.message || e}`
  }
}

// 任务类型中文名：v71 起只在 stageDerive 里维护一份（原本这里和
// stats/AiWorkflowCard 各写一份，措辞已经分家：生成向量 vs 向量编码）。

const byStatus = computed(() => stats.value?.by_status || {})
const countOf = (...keys) => keys.reduce((n, k) => n + (byStatus.value[k] || 0), 0)

/**
 * 每个分组的计数。
 *
 * v70h（用户 2026-11-23）：「【任务栏】要和【全部任务】的列表状态要对得上」。
 *
 * 以前这里用 `collect/stats.by_status` 按 **item.status** 计数，于是
 * 5 条 `extracting` 一律算「采集中 5」；而状态页按 **state**（run / wait）
 * 分成「进行中 1 / 等待 4」。同一批数据两套口径，用户一眼就看出对不上。
 *
 * 现在「采集中」改用 `stageItems` 的 `state`：只有 `state === 'run'`
 * 才算"真在跑"，`wait` 的不算（它们在状态页显示为等待）。
 * 其余分组仍用 by_status（那些状态与 state 一一对应，不存在歧义）。
 */
// v70h：`stageItems` 必须**先于** chips 声明 —— chips 里要用它的 state。
// 放后面虽然 computed 惰性不至于立刻炸，但一旦提前求值就是
// `Cannot access 'stageItems' before initialization`（v70d 真白屏过一次）。
const stageItems = ref([])

/**
 * `/api/workbench/status` 的 `stats`（与 `stageItems` 同一次请求）。
 *
 * v71：任务栏的「待审阅」「失败」必须和**状态页/审阅区**用同一个数。
 *
 * ## 用户实测的两个数字
 *
 *   任务栏「待审阅 4」 ← `collect/stats.by_status.extracted`
 *   审阅区「5 篇」     ← `/api/workbench/review-queue` 的条数
 *
 * 差的 1 条是**正在转写**的那条：审阅区按白名单把 `extracting` 也列出来
 * （用户明确要求"还没入库的都要可见"，见 review/stages.js），
 * 而按 status 计数永远数不到它。
 *
 * 后端 `snapshot()` 的 `stats.review` 就是按**同一份白名单**算的
 * （`_count_reviewable` → `_REVIEW_QUEUE_STATUSES`），所以这里直接用它，
 * 不再自己按 by_status 数一遍。`stats.fail` 同理（后端按 state 算）。
 *
 * 显式标注类型（与上面的 `stats` 同一个坑）：`ref({})` 被推断成 `{}`，
 * 于是 `stageStats.value.review` 在 tsc 眼里是"属性不存在"。
 *
 * @type {import('vue').Ref<{review?: number, fail?: number, [k: string]: unknown}>}
 */
const stageStats = ref({})

const chips = computed(() =>
  STAGES.map((s) => {
    /*
      v70q（用户 2026-11-24）：「排队的应该也在任务栏的【等待】显示」。

      原来只有「采集中」按 `state` 计数，「等待」还是按 item.status=queued 数
      —— 但**排队等转写的条目状态是 `extracting`**（后端 state=wait），
      于是 5 个视频排队时后端算 `wait=4`，任务栏却显示「等待 0」。
      用户截图就是这个：1 采集中 / 0 等待，而 4 个明明在排队。

      现在「等待」也按 `state === 'wait'` 数，与状态页同一口径：
        · 等待   = state=wait（含 queued 排队 + extracting 等转写 + 后处理排队）
        · 采集中 = state=run（真在跑的那 1 条）

      两组互斥（一个条目只有一个 state），不会重复计数。
    */
    if (s.key === 'idle') {
      const waiting = stageItems.value.filter((i) => i.state === 'wait').length
      return { ...s, count: waiting }
    }
    if (s.key === 'collecting') {
      // 采集中 = 真正在跑的那几条（state=run 且状态属于本组）
      const running = stageItems.value.filter(
        (i) => i.state === 'run' && s.states.includes(i.status)
      ).length
      return { ...s, count: running }
    }
    /*
      v71（用户实测）：「任务栏有待审阅 4，审阅区只有 3 篇」。

      待审阅必须用**审阅区队列那个数**（后端 `stats.review`，
      按 `_REVIEW_QUEUE_STATUSES` 白名单算，含 extracting/queued/
      *_failed）。这里以前按 `by_status.extracted` 数，永远少数正在转写
      的那几条 —— 两边各自数同一个概念，必然对不上。

      失败组同理用后端 `stats.fail`：它按 `state='fail'` 算，
      包含 `md_missing`（文件被删）这种**状态没变但界面标成失败**的条目。
      按 status 数（extract_failed + ai_failed）会漏掉它们。
    */
    if (s.key === 'pending') {
      /* v71ar：waiting_review 已与审阅区队列同源（extracted + extract_failed），
       * 审阅通过后转 pending_review，两边同时 -1。老后端回退也按同口径。 */
      const waiting =
        Number(stageStats.value.waiting_review ?? 0) ||
        Number(byStatus.value.extracted || 0) + Number(byStatus.value.extract_failed || 0)
      return { ...s, count: waiting }
    }
    if (s.key === 'failed') {
      // v72c：两个后端口径都取，再叠加上传失败（没建条目）。
      // 只用 workbench.stats.fail（按 state='fail'）会漏掉刚失败、state
      // 还没落下来的条目 —— 用户截图里 400 后任务条全 0 就有这份贡献。
      const byState = Number(stageStats.value.fail || 0)
      const byStatusCount = countOf(...s.states)
      return {
        ...s,
        count: Math.max(byState, byStatusCount) + uploadFailures.value.length
      }
    }
    return { ...s, count: countOf(...s.states) }
  })
)

/**
 * 每个阶段的**具体文件**（hover 展开浮层用）。
 *
 * 数据源：/api/workbench/status 返回的 items[]（含 id/title/status/error_reason）。
 * 只有一次拉取，浮层展开时不再打接口 —— 悬停要即时响应，
 * 每次 hover 都发请求会在网络慢时明显卡顿。
 *
 * 浮层最多显示 3 条（用户要求），但这里给全量，由组件截断 ——
 * 「还有 N 条」提示与「查看全部」入口都要真实计数。
 */

async function pullItems() {
  try {
    const d = await workbenchApi.status(200)
    stageItems.value = d.items || []
    stageStats.value = d.stats || {}
  } catch {
    /* 静默：拿不到就空着，不能让任务条弹错 */
  }
}

/** 某一阶段的文件列表（按创建时间倒序：新的在前）。 */
function itemsOf(stageKey) {
  const stage = STAGES.find((s) => s.key === stageKey)
  if (!stage) return []
  const set = new Set(stage.states)
  const list = stageItems.value.slice()
  /* v70s（用户 2026-11-24）：浮层「采集中」混进排队条目且重复。
   * 根因：chip 按 state 计数、浮层按 status 取数。现在两边统一按 state。 */
  if (stageKey === 'idle') {
    // 批次 4：等待组按**排队位置升序** —— 用户最关心「下一个是谁」。
    // 按 id 倒序的话，浮层里 #3 会排在 #2 前面，看着像队列反了。
    return list
      .filter((i) => i.state === 'wait')
      .sort((a, b) => {
        const pa = Number(a.queue_position || 0) || 9999
        const pb = Number(b.queue_position || 0) || 9999
        return pa !== pb ? pa - pb : Number(b.id || 0) - Number(a.id || 0)
      })
  }
  if (stageKey === 'collecting') {
    return list
      .filter((i) => i.state === 'run' && set.has(i.status))
      .sort((a, b) => Number(b.id || 0) - Number(a.id || 0))
  }
  /*
    v71：浮层必须和 chip 的数字同源，否则又会出现
    「徽标 5 / 展开只有 4 条」这种自己打自己。

      · 待审阅 → 审阅区白名单（含 extracting / queued / *_failed）
      · 失败组 → state='fail'（含 md_missing 这类状态没变但标失败的）

    这两条白名单的唯一定义在后端（`_REVIEW_QUEUE_STATUSES` /
    `item_state()` 的 color），前端只照抄，不再自己按 status 列举。
  */
  if (stageKey === 'pending') {
    return list
      .filter((i) => REVIEWABLE.includes(i.status))
      .sort((a, b) => Number(b.id || 0) - Number(a.id || 0))
  }
  if (stageKey === 'failed') {
    // v72c：chip 取 by_state / by_status 的较大值，浮层也要同源，
    // 否则又出现「徽标 1 / 展开 0 条」。
    const fromItems = list
      .filter((i) => i.state === 'fail' || set.has(i.status))
      .sort((a, b) => Number(b.id || 0) - Number(a.id || 0))
    // v72c：上传失败没建 item，但也要在浮层里看到「哪个文件、为什么」
    return [...failureItems(), ...fromItems]
  }
  return list.filter((i) => set.has(i.status)).sort((a, b) => Number(b.id || 0) - Number(a.id || 0))
}

/**
 * 真实并发度（v70）。
 *
 * 用户问过「多任务转写竟然没有空闲状态，难道真的是并行的吗？」——
 * 事实是 ASR **串行**（队列里 asr 池只有 1 个 worker），但界面把
 * "排队等转写"和"正在转写"都显示成「采集中」，看起来像全在并行。
 * 后端如实上报 capacity 之后，这里就能算出"几个在真跑、几个在排队"。
 */
const capacity = computed(() => progress.value?.capacity || { asr: 1, other: 2 })

/** 正在跑的 ASR 任务数（jobs 表里 state=running 且 kind=asr 的数量不单独给，
 *  用"有 active 且 kind=asr"近似：ASR 池只有 1，所以非 0 即 1）。 */
const asrRunning = computed(() => {
  const job = active.value
  return job && job.kind === 'asr' ? 1 : 0
})

const ai = computed(() => progress.value?.ai || { active: false })
const active = computed(() => progress.value?.active || null)
const running = computed(() => Number(progress.value?.running || 0))
const waiting = computed(() => Number(progress.value?.waiting || 0))

/** 有活正在跑（jobs 或 AI 长任务）。用于任务条的呼吸动效与"空闲"判定。 */
const busy = computed(() => running.value > 0 || !!ai.value?.active)

/** 当前在做什么：一句话，给任务条中间那段。没有在跑就返回空串。 */
const activeText = computed(() => {
  const a = ai.value
  if (a?.active) return `AI 处理中 · ${a.label || a.stage || '生成中'}`
  const job = active.value
  if (!job) return ''
  const kind = kindLabel(job.kind)
  const title = String(job.title || '').trim()
  return title ? `${kind} · ${title}` : kind
})

/**
 * 进度百分比：优先按当前任务，没有就按队列平均值。
 *
 * v71（用户实测）：「同一条进度，任务栏 50%、库里 43%、状态页 45%」。
 *
 * ## 根因：两处读**不同字段**，还各自换算
 *
 * | 位置 | 读的字段 | 走的换算 |
 * |---|---|---|
 * | 任务栏（这里，旧版） | `progress.active.progress` | 原始 `jobs.progress` × 100 |
 * | 状态页（StatusView） | `status.items[].progress` | `_job_progress()` 映射到阶段区间 |
 * | 采集区 | 同上 | 同上 |
 *
 * `jobs.progress` 的语义**各类型不同**（asr 是"已转写段数/总段数"、
 * extract 写死 0.2/0.5、ai 不报），所以后端在 `item_state()` 里用
 * `_STAGE_RANGE` 把它映射成统一的 0–1 刻度。任务栏绕过那次映射直接
 * 用原始值，于是同一个 job 在两个地方是 43% 和 45%（差 2 个点还算好的：
 * AI 阶段原始值恒为 0，映射后是 10–90%，能差 90 个点）。
 *
 * ## 修法一：任务栏也读 `status` 里那条 item 的 `progress`
 *
 * `stageItems` 就是 `/api/workbench/status` 的 items，状态页/采集区读的
 * 是同一份——同一个数只算一次、只映射一次，三处不可能再不一致。
 *
 * ## 修法二：`??` 不见了 —— 不再静默切换语义（v71 复核）
 *
 * 旧代码是这一行：
 *
 * ```js
 * const v = active.value?.progress ?? progress.value?.avg_progress ?? 0
 * ```
 *
 * 那个 `??` 是个**语义地雷**：
 *   · `active.progress` = "**这条**做到哪了"
 *   · `avg_progress`   = "**整个队列平均**做到哪了"
 * 数据一缺就自动换成另一个概念的数字，而且**没有任何提示** ——
 * 用户看到 50% 以为这条做到一半，其实那是队列平均值（该 job 自己是 43%）。
 * 这和项目里踩过的「元信息用列表字段、原文框用详情字段 → 2919 字 vs 473 字」
 * 是同一类错误：把两个不同来源的数用 `??` 串起来当成一个。
 *
 * 现在数据不全时**返回 null**，界面显示「进行中」而不是一个假百分比。
 * 「不知道」是可以显示的，「编一个数」不行。
 *
 * ## 修法三：98 / 100 两条上限的差别是有意的，写清楚
 *
 * · AI 长任务 → 上限 **98**：它是由 `elapsed_s / est_s` **推算**的
 *   （`est_s` 是预估时长，不是事实）。推算值永远不该声称"快完成了"，
 *   所以停在 98 —— 剩下 2% 是"推算不可信"的余量。
 * · 普通 job   → 上限 **99（跑着时）**：这个数是后端按真实段数映射来的**事实**，
 *   高就该高。但 `state=run` 意味着"还没结束"，显示 100% 是撒谎，
 *   所以压到 99；job 一结束，条目本身就进 done 分组，不再走这里。
 *
 * 两个上限不同是因为**一个在猜、一个在报**，不是漏改。
 *
 * @returns {number|null} 0–100；拿不到可信数字时返回 null
 */
const pct = computed(() => {
  const a = ai.value
  // v71ar：后端 ai_activity 已算好 percent，前端不再用 elapsed/est 重算，
  // 否则和任务条/浮窗各自秒表会给出两个百分比。
  if (a?.active && a.percent != null) {
    return Math.max(0, Math.min(98, Math.round(Number(a.percent))))
  }
  const job = active.value
  if (!job) return null
  // 1) 同源：从 status 的 items 里找同一个条目，用它已映射过的 progress
  if (job.item_id != null) {
    const row = stageItems.value.find((i) => Number(i.id) === Number(job.item_id))
    const v = Number(row?.progress)
    if (row && Number.isFinite(v)) {
      return Math.max(0, Math.min(99, Math.round(v * 100)))
    }
  }
  // 2) status 还没回来：读这条 job 自己的原始值（**同一语义**，只是未映射）
  const raw = Number(job.progress)
  if (Number.isFinite(raw) && raw > 0) {
    return Math.max(0, Math.min(99, Math.round(raw * 100)))
  }
  // 3) 什么都拿不到 → 不编数字。界面显示「进行中」。
  return null
})

/**
 * 任务计时（v68 用户要求「除进度条外还要有任务计时」）。
 *
 * 数据来源分两种：
 *   · AI 长任务：后端 ai_activity 直接给 `elapsed_s`
 *   · 普通 job：后端 item_state 从 job.created_at 算出 `elapsed_s`
 *
 * 显示成「01:23」这种紧凑格式；超过 1 小时显示「1:02:03」。
 * 没有在跑的任务时返回空串（任务栏那一段整块不显示）。
 */
const elapsedText = computed(() => {
  const a = ai.value
  let raw = null
  if (a?.active) raw = Number(a.elapsed_s)
  else if (active.value) raw = Number(active.value.elapsed_s)
  // v69d 修：以前判 `if (!sec) return ''`，而 sec 是 Math.floor 后的整数 ——
  // 任务刚启动的 0.0–0.99 秒被 floor 成 0，于是**刚起跑的任务不显示计时**，
  // 用户看到任务在跑却没有秒表（反馈「任务栏要有计时」时要的就是这个）。
  // 现在只要 elapsed_s 是有效数字且 >= 0 就显示，格式固定 00:00 起步。
  if (raw === null || !Number.isFinite(raw) || raw < 0) return ''
  const s = Math.floor(raw)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  const pad = (n) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`
})

/** v71ar：后端 ai_activity.eta_s 是唯一 ETA 来源，不再前端估算。 */
const etaText = computed(() => {
  const a = ai.value
  if (!a?.active || a.eta_s == null) return ''
  const s = Math.max(0, Math.floor(Number(a.eta_s)))
  if (!Number.isFinite(s)) return ''
  const m = Math.floor(s / 60)
  const pad = (n) => String(n).padStart(2, '0')
  return `${pad(m)}:${pad(s % 60)}`
})

/** 当前任务处于流程的哪一阶段（供任务条画步骤条）。 */
const stage = computed(() => {
  const a = ai.value
  if (a?.active) return deriveStage('ai', a.label || a.stage || '')
  const job = active.value
  if (!job) return { key: 'idle', label: '空闲', short: '空闲', index: -1 }
  return deriveStage(job.kind, job.message)
})

/**
 * 正在跑的那条 item（status 里的完整行）。
 *
 * v71：任务条要显示「已 N 分钟没有进展」并给出重试/删除出口，
 * 而 `progress.active` 只带 item_id/title/kind/message/progress/elapsed_s，
 * 缺 `job.updated_at`（判断无进展必须用它）。status 的 items 里有。
 */
const activeItem = computed(() => {
  const job = active.value
  if (!job || job.item_id == null) return null
  return stageItems.value.find((i) => Number(i.id) === Number(job.item_id)) || null
})

/**
 * 当前任务"多久没进展了"（分钟）。没在跑 / 拿不到时间戳 → null。
 *
 * 用户实测那条：计时器一直涨到 3:29:10，而 `jobs.updated_at` 已经
 * 34 分钟没变 —— 界面从不看后者，所以永远不知道它其实没动。
 */
const stallMinutes = computed(() => {
  const row = activeItem.value
  if (!row) return null
  return minutesSinceProgress(row)
})

/** 当前任务是否判定为卡住（后端 state=run 但 updated_at 长期未变）。 */
const stalled = computed(() => {
  const row = activeItem.value
  return row ? isStalled(row) : false
})

/** 卡住时给用户看的那句话（「已 34 分钟没有进展」）；没卡住返回空串。 */
const stallHint = computed(() =>
  stalled.value ? `已 ${stallText(stallMinutes.value)}没有进展` : ''
)

/**
 * 结构化任务视图。Phase B 后端若返回 progress.tasks[]，直接用；
 * 否则从 active/tasks 现状派生 —— 前端先上，后端后补不用改界面。
 */
const tasks = computed(() => {
  const remote = progress.value?.tasks
  if (Array.isArray(remote) && remote.length) return remote
  const out = []
  const job = active.value
  if (job) {
    const st = deriveStage(job.kind, job.message)
    out.push({
      id: `job-${job.item_id}`,
      item_id: job.item_id,
      title: job.title || '',
      kind: job.kind || '',
      stage: st.key,
      stage_label: st.label,
      state: 'running',
      progress: Number(job.progress) || 0,
      detail: job.message || '',
      eta_s: null,
      error: ''
    })
  }
  const a = ai.value
  if (a?.active) {
    out.push({
      id: 'ai-active',
      item_id: null,
      title: a.label || '',
      kind: 'ai',
      stage: 'ai',
      stage_label: 'AI 处理',
      state: 'running',
      // pct 可能是 null（算不出来）→ 这里给 0，因为它要的是数值字段。
      // 界面不会把这个 0 显示成"0%"，见 GlobalTaskBar 的 v-if="pct !== null"。
      progress: pct.value === null ? 0 : Number(pct.value) / 100,
      detail: a.stage || '',
      eta_s: Number(a.est_s) || null,
      error: ''
    })
  }
  return out
})

/** 采集中/AI 处理中这类"正在跑"的阶段，界面上加动效。 */
function isRunning(stageKey, count) {
  if (!count) return false
  if (stageKey === 'ai') return true
  if (stageKey === 'collecting') return running.value > 0
  return false
}

/** 一次把三个接口都拉一遍。 */

async function pollAll() {
  // v61：页面在后台时不做无意义请求（省 CPU / 电池），
  // 切回前台时由 visibilitychange 立即补一次。
  //
  // v72c：**早退必须续约**。原来这里直接 return，连 scheduleNext 都不调 ——
  // 页面在后台时被触发一次轮询，定时器就永久停了；之后切回前台只靠
  // visibilitychange 那一次，中间任何失败都让任务条永远停在 0。
  // 用户反馈「上传成功但状态栏全 0」的根因之一。
  if (typeof document !== 'undefined' && document.hidden) {
    scheduleNext()
    return
  }
  const jobs = [pullProgress(), pullStats(), pullItems()]
  await Promise.all(jobs)
  syncIfStatusChanged()
  scheduleNext()
}

/* v70r（用户 2026-11-24）：任务栏与审阅区各有独立定时器（忙 2s / 闲 6s
 * vs 固定 3s），worker 改状态后任务栏先更新、审阅区晚几秒才跟上。
 * 现在每轮轮询后比对状态签名（id+status+state），一变就广播让审阅区重拉。
 * 用签名而非无条件广播：否则每 2 秒都重拉，几千字正文反复请求。
 */
function _statusSignature() {
  return (stageItems.value || []).map((i) => `${i.id}:${i.status}:${i.state}`).join('|')
}

let _lastSig = ''

function syncIfStatusChanged() {
  const sig = _statusSignature()
  if (!sig || sig === _lastSig) return
  _lastSig = sig
  emitDataChanged('tasks')
}

/** 安排下一次刷新（忙 2s / 闲 6s —— 状态是后台 worker 改的，不轮询永远不知道）。 */
function scheduleNext() {
  clearTimer()
  if (users <= 0) return
  /*
    v71y（用户 2026-12-01）：「把智能检索和标签建议和报表的进度也一起补上」。

    AI 任务（本地 ollama）**不走 jobs 队列**，所以 `running` 是 0，
    原来这里会按"闲"给 6 秒间隔 —— 而进度条每秒都在跳秒，
    6 秒才校准一次会明显滞后（用户看到 00:06 卡住不动，以为死了）。

    `ai.active` 为真时也按"忙"处理（2 秒）。
  */
  const busyNow =
    Number(running.value || 0) > 0 || Number(waiting.value || 0) > 0 || !!ai.value?.active
  const interval = busyNow ? FAST_INTERVAL : IDLE_INTERVAL
  pollTimer = setTimeout(pollAll, interval * 1000)
}

function clearTimer() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function start() {
  users += 1
  if (users > 1) return
  pollAll()
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onVisible)
  }
}

/** 窗口重新可见 → 补一次（用户切回来看任务栏时不能是过期数字）。 */
function onVisible() {
  if (typeof document !== 'undefined' && !document.hidden) pollAll()
}

function stop() {
  users = Math.max(0, users - 1)
  if (users > 0) return
  clearTimer()
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', onVisible)
  }
}

export function useGlobalTasks() {
  // v58 / T2.9：原来靠调用方手动 start()/stop() 配对，
  // 漏一次 stop 就永久轮询、多一次就提前停摆。绑定组件作用域自动释放。
  if (getCurrentScope()) onScopeDispose(() => stop())
  return {
    stats,
    stageStats,
    progress,
    lastError,
    chips,
    stageItems,
    itemsOf,
    ai,
    active,
    activeItem,
    capacity,
    asrRunning,
    running,
    waiting,
    busy,
    activeText,
    pct,
    elapsedText,
    etaText,
    stage,
    stalled,
    stallMinutes,
    stallHint,
    stages: STAGE_SEQUENCE,
    tasks,
    isRunning,
    kindLabel,
    start,
    stop,
    /**
     * 纯刷新：只重新拉数据，不改任务状态。
     *
     * v73（用户拍板）：以前这里先调 `/api/workbench/refresh` 把停滞任务
     * requeue —— 用户以为「刷新看看」，结果任务被改了、进度丢失。
     * 重启停滞任务已移到任务条卡顿告警里的「↻ 重试」按钮，
     * 刷新恢复成字面语义。
     */
    refresh: async () => {
      await pollAll()
      /*
       * v71m（用户 2026-11-30）：「【刷新】按钮和没改一样，还是没用」。
       *
       * ## 根因：刷新只刷了自己，没通知别人
       *
       * 原来这里只有 `pollAll()` —— 它只重新拉**顶栏自己**的数据
       * （任务栏数字、全局进度）。而审阅区是独立组件，有自己的
       * `items` 和 `loadList`，顶栏刷新对它**完全没有影响**。
       *
       * 审阅区靠两个途径更新：3 秒轮询 + `onDataChanged` 订阅。
       * 如果它的轮询因为组件重建而静默停掉（`startReviewPoll` 在
       * onUnmounted 里 stop，重挂时若没重新注册成功就永远不跑了），
       * 那就只有"重启程序"能恢复 —— 正是用户说的
       * 「为什么非得重启才能刷新」。
       *
       * 这里补一次广播：用户点刷新 = 明确表达"我要看到最新状态"，
       * 所有订阅方（审阅区、任务列表、看板）立刻重拉，不依赖轮询。
       */
      emitDataChanged('refresh')
    }
  }
}
