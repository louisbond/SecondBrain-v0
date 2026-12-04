/**
 * 审阅区"空列表自检"（v70t，从 useWorkbenchReview.js 抽出）。
 *
 * ## 为什么单独一个文件
 *
 * ① `useWorkbenchReview.js` 已贴着 500 行硬上限，加不进去；
 * ② 更重要：这段逻辑**纯函数化**才好测 —— 它是用来定位"为什么空"的，
 *    本身绝不能成为新的静默失败点。
 *
 * ## 为什么需要它（用户第 3 次报"审阅区还是空"）
 *
 * 这个模块修过 5 次，每次都是某个环节静默返回空。用户看到的永远只有
 * 一句「还没有待审阅的素材」，无法区分：
 *   · 真的没有素材
 *   · 接口挂了
 *   · 后端白名单筛掉了
 *   · 前后端口径不一致
 *
 * 做法：空列表时对照任务栏的 stats，两个数字不一致就把它们摆出来。
 * 正常有数据时**零额外请求**。
 */

// 审阅区可见状态的唯一出处（v71o）：派生自 stages.js，不再本地重写。
import { REVIEWABLE } from './stages.js'

/**
 * 根据"队列条数"与"后端统计"判断要不要提示不一致。
 *
 * 纯函数，便于单测（`frontend/tests/emptyDiag.test.mjs`）。
 *
 * @param {number} queueLen 审阅队列返回的条数
 * @param {object|null} stats `/api/workbench/status` 的 stats
 * @returns {string} 提示文案；空串表示正常（真的没有素材）
 */
/**
 * 根据"队列条数"与"后端统计"判断要不要提示不一致。
 *
 * 纯函数，便于单测（`frontend/tests/emptyDiag.test.mjs`）。
 *
 * @param {number} queueLen 审阅队列返回的条数
 * @param {object|null} stats `/api/workbench/status` 的 stats
 * @returns {string} 提示文案；空串表示正常（真的没有素材）
 */

// 审阅区可见状态 —— **从 stages.js 派生，不在这里重写一份**（v71o，2026-11-30）。
//
// ## 原来这里是一份独立副本
//
// 本文件曾经自己列了一遍 `['extracted','pending_review','ai_failed','extract_failed']`，
// 和 `stages.js` 的 `REVIEWABLE` 内容一模一样，注释还写着"三处一致"——
// 但那只能靠人记得改。加一个状态时要改四处（后端 ingest_service、
// 后端 workbench_service、stages.js、这里），漏一处就出现
// "任务栏有数字、审阅区是空的"。
//
// 现在同一个模块内直接引用，物理上不可能再不一致。
//
// 保留这个导出名是因为 `emptyDiag.test.mjs` 和外部按名字引用它。
export const REVIEW_QUEUE_STATES = REVIEWABLE

export function buildEmptyDiag(queueLen, stats) {
  if (queueLen > 0) return ''
  if (!stats) return ''
  const byStatus = stats.by_status || {}
  /*
   * v70aa（用户 2026-11-25）：这里以前用 `stats.review`（= 仅 extracted 的条数）
   * 比对，会误报「接口口径不一致」。两个真问题：
   *
   * ① **统计对象不同**：`stats.review` 只数 extracted，而审阅队列包含 6 个
   *    状态。pending_review / ai_failed / extract_failed 有值时，队列本该
   *    显示它们，却被判成"该有却没有"。
   * ② **时序差**：`/api/workbench/status` 有约 1.2 秒进程内缓存
   *    （`_SNAP_TTL`），而队列是实时 SQL。刚审阅通过的那一瞬间，缓存还是
   *    旧数字，重试一次就对上了。
   *
   * 所以改成用**白名单总和**比对，并把文案区分成"可能只是刷新时序"，
   * 不再一上来就说后端不一致 —— 那种措辞会让用户以为软件坏了。
   */
  const expected = REVIEW_QUEUE_STATES.reduce((n, k) => n + Number(byStatus[k] || 0), 0)
  if (expected <= 0) return ''
  const detail = Object.entries(byStatus)
    .map(([k, v]) => `${k}=${v}`)
    .join(' ')
  // v71c（用户 2026-11-28）：「这提示有点影响窗口」。
  //
  // 原来是一段三行的解释性长句（"这通常只是两个接口的刷新时序差
  // （统计接口有约 1 秒缓存），点「刷新」即可；若反复出现，请把这段
  // 文字反馈给开发者。"），把正文往下挤。
  //
  // 现在压成一行：数字（2 条 / 0 条）+ 明细 + 动作，全部保留
  // ——诊断价值不降，但不再占三行版面。
  return `统计 ${expected} 条 / 队列 0 条（${detail}）—— 点「刷新」重试`
}
