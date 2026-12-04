/**
 * 「跳到采集区并选中某条」的跨页面握手（v70bd，2026-11-27）。
 *
 * ## 为什么需要
 *
 * 用户：「【全部任务里】点进去也看不了【原文】」。
 *
 * 任务状态页的 `openItem()` 对**还在缓存区**的条目只做
 * `router.push('/workbench')` —— 跳到采集区，但**不选中那一条**。
 * 审阅区挂载后默认选中列表第一条，于是用户点 A、看到的是 B 的原文，
 * 自然觉得"看不了原文"。
 *
 * ## 为什么单独一个文件
 *
 * 这个意图要在**两个互不相干的组件**之间传递：
 *   · 写：`views/StatusView.vue`（任务状态页）
 *   · 读：`composables/review/useWorkbenchReview.js`（审阅区）
 *
 * 直接让 StatusView 去 import useWorkbenchReview 会把它和审阅区的
 * 整套状态（items/selectedId/多选…）耦在一起 —— 而它只需要"告诉对方
 * 选哪条"。所以抽成一个只有 3 行的模块：一个变量 + 两个函数。
 *
 * ## 为什么不走 query 参数
 *
 * `/workbench?item=12` 也能实现，但：URL 会带上业务 id（刷新/分享时
 * 语义不明）、而且审阅区目前没接路由逻辑，加一层 route 依赖不划算。
 * 内存握手的代价是"刷新页面就丢"——可接受，跳转本来就是即时行为。
 */

import { ref } from 'vue'

/** 待选中的条目 id。null = 没有待办。 */
const pendingFocusId = ref(null)

/**
 * 请求"下次进审阅区时选中这条"。
 *
 * @param {number|string} id 条目 id
 */
export function requestFocusItem(id) {
  const n = Number(id)
  if (Number.isFinite(n) && n > 0) pendingFocusId.value = n
}

/**
 * 取走待选中的 id（**读后即清**）。
 *
 * 清空的理由：它是一次性意图，不该在后续轮询里反复把用户拽回那条。
 *
 * @returns {number|null}
 */
export function takePendingFocus() {
  const v = pendingFocusId.value
  pendingFocusId.value = null
  return v
}

/**
 * v71aq：只读 peek（不清空）。
 *
 * 补传视频后条目还在 extracting，暂时不在审阅队列里；轮询第一拍若用
 * 「读后即清」会把意图吞掉，转写完成条目回归队列时就没人再选中它。
 */
export function peekPendingFocus() {
  const v = pendingFocusId.value
  return Number.isFinite(v) && v > 0 ? v : null
}

/** 有没有待处理的意图（审阅区用来判断要不要跳过"默认选第一条"）。 */
export function hasPendingFocus() {
  return pendingFocusId.value !== null
}
