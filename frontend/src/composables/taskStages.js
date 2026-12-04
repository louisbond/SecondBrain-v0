/**
 * 任务阶段定义与「状态 → 分组」映射（v71j 从 useGlobalTasks.js 抽出）。
 *
 * 抽出的原因：`useGlobalTasks.js` 到 728 行，超过仓库 700 行硬上限
 * （`backend/tests/frontend_structure_test.py`）。而这段是**纯数据 + 纯函数**：
 * 一个常量数组 + 一个查表函数，跟轮询、ref、生命周期毫无关系。
 *
 * 它也是**唯一**该维护"某个状态算哪一组、点了跳哪里"的地方：
 *   · 任务条（`GlobalTaskBar.vue`）用它渲染分组与计数
 *   · 任务条浮层（`TaskGroupPop.vue`）用它决定"查看全部"去哪
 *   · 「全部任务」页（`views/StatusView.vue`）用它决定点一条跳哪里
 *
 * v71j 的 bug 就是最后那处**自己另写了一套判断**：任务栏点「待加工」
 * 去 /process，全部任务点一条 raw_ready 却去 /workbench。现在两边
 * 都从这里取，物理上不可能再分家。
 */
import { REVIEWABLE } from './review/stages'

/**
 * 阶段定义：顺序就是用户关心的顺序 —— 正在做的 → 等他做的 → 出问题的。
 * `to`/`filter` 决定点一下跳到哪里，与状态页的筛选参数一致。
 *
 * 七个阶段必须覆盖状态机里所有"未完成"状态，漏一个就会有任务在
 * 任务条上凭空消失（`extracted` 就漏过一次：原文已抓取、等用户点
 * 「素材入库」，采集队列里明明列着，任务条却显示 0）。
 *
 * v0.12（2026-11-18 用户指定七组）：
 *   等待   = queued        排队等采集的文件（**不是**「没有任务」；
 *                          v70f 由「空闲」改名，与状态页那一栏统一）
 *   采集中 = extracting/asr
 *   待加工 = raw_ready/ready_to_parse
 *   加工中 = ai_processing
 *   待手核 = pending_review
 *   待入库 = extracted
 *   失败   = extract_failed/ai_failed
 *
 * 「空闲」这一组以前被当成「什么任务都没有」而只显示一个总数，
 * 现在它是实打实的一组：**排好队还没开始**的文件。队列一多，
 * 用户就能在这里看到「我的 12 条都还在排队」，而不是只看到 0。
 */
const STAGES = [
  {
    key: 'idle',
    // v70f（用户 2026-11-23）：「【等待】和【空闲】语义相同，你把【空闲】
    // 改成【等待】，这样就不会混了」。
    //
    // 原来叫「空闲」看着像"没有任务"，实际含义是"排好队还没开始"，
    // 跟状态页那一栏「等待」是同一批条目。现在两处统一叫「等待」。
    // key 仍是 'idle'（别处按 key 取值，改名会牵一片）。
    label: '等待',
    states: ['queued'],
    to: '/status',
    filter: 'wait'
  },
  {
    key: 'collecting',
    // v70：这一组的 title 会说明"转写是排队不是并行"，见 GlobalTaskBar
    label: '采集中',
    // `asr` 是 job kind（任务类型），不是 item 状态 —— 后端 STATUS_LABELS
    // 里没有它，统计恒为 0。语音转写期间条目本身就是 extracting。
    states: ['extracting'],
    to: '/status',
    filter: 'run'
  },
  // v47：**采集中之后就是待审阅**（用户要求）。
  // 采集流水线把原文抓回来的那一刻就停在这里，等人工过一眼；
  // 「审阅通过」= 落 A 层 md（入库）→ 直接进「待加工」。
  // 以前这一步叫「待入库」，但入库其实是审阅通过**之后**才发生的动作，
  // 名字和时机对不上，也容易和下面的「待手核」混淆。
  {
    key: 'pending',
    label: '待审阅',
    // v73：与任务条 chip / 浮层同源（REVIEWABLE = extracted + extract_failed）。
    // 原来只列 extracted，于是 chip 显示 5 条、浮层 5 条、队列页只有 3 条
    // —— 用户点「查看全部」以为丢了 2 条数据。
    states: REVIEWABLE,
    to: '/workbench'
  },
  { key: 'todo', label: '待加工', states: ['raw_ready', 'ready_to_parse'], to: '/process' },
  /*
   * v71i（用户 2026-11-29）：「【加工中】是个空架子，没有用」。
   *
   * 他说得对。`ai_processing` 是**请求内的瞬时状态**：
   * 点「AI 总结」→ 切到 ai_processing → 同步跑完 → 立刻转 pending_review。
   * 中间没有任何时刻能让用户看到它稳定停在 >0。
   *
   * 而且「AI 正在跑」这件事顶栏已经表达得更清楚：
   * `ai_activity` 会显示「AI 处理中 · 生成解析 78% ↻ 00:15」，带百分比和
   * 秒表。多一个常年显示 0 的 tab 只会让人怀疑是不是坏了。
   *
   * 删掉它，进度的表达归 `ai_activity` 一处。
   */
  { key: 'review', label: '待手核', states: ['pending_review'], to: '/process' },
  {
    key: 'failed',
    label: '失败',
    states: ['extract_failed', 'ai_failed'],
    to: '/status',
    filter: 'fail'
  }
]

/**
 * 某一个 item.status 属于 `STAGES` 里的哪一组（找不到返回 null）。
 *
 * v71j（用户 2026-11-29）：「全部任务的项目跳转要和任务栏一致」。
 *
 * ## 为什么必须有这个函数
 *
 * 任务栏的跳转目的地写在 `STAGES[].to` / `STAGES[].filter` 里
 * （点「待审阅」→ /workbench、点「失败」→ /status?filter=fail）。
 * 而「全部任务」页（`views/StatusView.vue`）的 `openItem()` 自己另写了一套
 * 判断：有 vault 路径就开笔记、否则一律 `/workbench`。
 *
 * 于是同一批数据两个入口去两个地方：任务栏点「待加工」去 /process，
 * 全部任务点一条 `raw_ready` 却去 /workbench —— 用户看到的是"跳错了"。
 *
 * 现在两边读同一张表：这里从 `STAGES` 派生，`StatusView` 调它。
 * **不要**在 StatusView 里再抄一份状态→路由的映射（这个仓库里
 * 「两处各自维护同一个概念」已经踩过太多次）。
 *
 * @param {string} status item.status
 * @returns {{to: string, filter?: string, key: string, label: string}|null}
 */
export function stageForStatus(status) {
  const st = String(status || '')
  if (!st) return null
  const hit = STAGES.find((s) => s.states && s.states.includes(st))
  if (!hit) return null
  return { to: hit.to, filter: hit.filter, key: hit.key, label: hit.label }
}

/**
 * 全部阶段定义（顺序 = 用户关心的顺序）。
 *
 * 谁要遍历分组（渲染 chip、画浮层）就读它；
 * 谁要"这个状态属于哪组"就用 `stageForStatus()`。
 */
export const STAGE_GROUPS = STAGES

/**
 * 所有分组里的状态全集（排查用：确认没有状态在界面上凭空消失）。
 */
export const ALL_STAGE_STATES = STAGES.flatMap((s) => s.states || [])
