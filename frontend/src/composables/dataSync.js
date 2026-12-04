/**
 * 全局「数据已变化」广播（v70h）。
 *
 * ## 为什么需要这个（用户 2026-11-23）
 *
 * 原话：「状态栏删除的任务，审阅区应该同步删去，不然就是假的删除，
 * 要把软件内所有的删除都变成真的、各方面同步的删除」。
 *
 * 症状：在任务栏浮层里点 ✕ 删除，任务栏数字降了，但审阅区、
 * 任务列表、看板统计都还挂着那条 —— 用户看到的是"删了但又没删"。
 *
 * 根因：每个视图各自持有一份 `items`，各自轮询：
 *   · 审阅区   3 秒一次（reviewPoll）
 *   · 任务栏   忙 2s / 闲 6s
 *   · 任务列表 只有挂载时拉一次
 *   · 看板统计 只有切页时拉一次
 * 删除后**只有执行删除的那个视图**会刷新，其余靠轮询"慢慢跟上"，
 * 而任务列表/看板压根没有轮询 → 永远不更新。
 *
 * ## 做法
 *
 * 极小的发布订阅：任何一次成功的写操作（删除/重试/审阅通过/状态变更）
 * 调 `emitDataChanged()`，各视图在 onMounted 里订阅、onUnmounted 退订。
 *
 * 为什么不用轮询解决：把每个列表都改成高频轮询是拿性能和电量换正确性，
 * 而且"5 秒后才对"仍然让用户觉得是假的删除。写操作是明确事件，
 * 广播比轮询精确得多，也便宜得多。
 */

const listeners = new Set()

/**
 * 订阅数据变化。返回退订函数。
 *
 * @param {(payload: {source: string}) => void} fn
 * @returns {() => void} 退订
 */
export function onDataChanged(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

/**
 * 广播一次「数据已变化」。
 *
 * @param {string} source 谁改的（排查用，比如 'taskbar' / 'review' / 'status'）
 */
export function emitDataChanged(source = 'unknown') {
  // 复制一份再遍历：回调里可能触发退订（组件卸载），直接遍历 Set 会漏
  for (const fn of [...listeners]) {
    try {
      fn({ source })
    } catch {
      /* 单个订阅者出错不该影响其他列表刷新 */
    }
  }
}
