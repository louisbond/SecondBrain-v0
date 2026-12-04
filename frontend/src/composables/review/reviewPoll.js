/**
 * 审阅区的列表周期刷新（v70 从 useWorkbenchReview.js 抽出）。
 *
 * 抽出的原因：本功能加完后 useWorkbenchReview.js 超过 500 行棘轮。
 * 逻辑本身很小，但注释要说清"为什么必须有"，所以单独一个文件更清楚。
 *
 * **为什么必须有轮询**（用户 2026-11-22 报的问题）：
 *   「采集完的 a 层素材没进审阅区，直接到核准区了」。
 *   根因之一是审阅区完全没有轮询 —— `loadList` 只在挂载与动作后调用，
 *   后台 worker 把条目推到 extracted 时没人去看，审阅区一直显示
 *   "还没有待审阅的素材"，用户只能靠切页或手动操作触发刷新。
 *
 * 页面不可见时跳过（省 CPU / 电池），切回前台立即补一次。
 * **只刷列表、不重拉正文** —— 重拉正文会把用户正在编辑的缓冲冲掉。
 */
import { onDataChanged } from '../dataSync'

export const REVIEW_POLL_MS = 3000

/**
 * 启动轮询，返回停止函数（调用方在 onUnmounted 里调）。
 *
 * @param {() => void | Promise<void>} loadList 只刷列表的函数
 */
export function startReviewPoll(loadList, skip) {
  let timer = null

  function onVisible() {
    if (typeof document === 'undefined' || document.hidden) return
    void loadList()
  }

  timer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return
    void loadList()
  }, REVIEW_POLL_MS)
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onVisible)
  }
  // v70h：同时订阅「数据已变化」——别的视图删了条目立刻刷新，不等 3 秒。
  // 与轮询合并成一个 stop，调用方少管一份生命周期。
  const offData = onDataChanged((payload) => {
    if (skip && skip(payload)) return
    void loadList()
  })

  return function stop() {
    offData()
    if (timer) {
      clearInterval(timer)
      timer = null
    }
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisible)
    }
  }
}
