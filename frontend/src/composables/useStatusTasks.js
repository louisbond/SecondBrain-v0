/**
 * 任务状态页的加载逻辑（v70h 从 StatusView.vue 抽出）。
 *
 * 抽出的原因：StatusView.vue 已顶到 500 行棘轮，而本轮的"删除要同步"
 * 又要在那里挂订阅。
 *
 * ## 里面解决的两件事
 *
 * 1. **5 秒轮询兜底**：后台 worker 改了状态，最多 5 秒后页面对上。
 *
 * 2. **数据变化订阅（v70h）**：用户原话是「状态栏删除的任务，审阅区应该
 *    同步删去，不然就是假的删除」。只靠轮询时，删完要等最多 5 秒才消失，
 *    观感上就是没删掉。订阅能立刻重拉。
 *
 * 自己发的 `source === 'status'` 跳过，避免"删完自己又拉一遍"的重复请求。
 */
import { onMounted, onUnmounted } from 'vue'

import { workbenchApi } from '../api/client'
import { retryItem } from './useTaskActions'

export const STATUS_POLL_MS = 5000

/**
 * @param {object} deps
 * @param {import('vue').Ref<Array>} deps.states 任务列表
 * @param {import('vue').Ref<object>} deps.stats 统计
 * @param {import('vue').Ref<boolean>} deps.loading 加载态
 * @param {(msg: string, type?: string, timeout?: number) => void} deps.toast
 *        提示条（App.vue 的 toast 第三个参数是停留毫秒数）
 * @param {(fn: (p: {source: string}) => void) => () => void} deps.onDataChanged
 *        订阅函数（由调用方传入，测试时好替换）
 */
export function useStatusTasks({ states, stats, loading, toast, onDataChanged }) {
  async function load() {
    loading.value = true
    try {
      const data = await workbenchApi.status(100)
      states.value = data.items || []
      stats.value = data.stats || {}
    } catch (e) {
      toast('读取任务状态失败：' + e.message, 'error')
    } finally {
      loading.value = false
    }
  }

  /**
   * 重试一条。
   *
   * v71：以前直接打 `itemsApi.retry` —— 对**卡在跑**的条目后端一律 400
   * 「当前状态 extracting 不可重试」，用户点一次只会看到一句报错，
   * 任务本身毫无变化。现在走 `retryItem()`：先 terminate 再 retry，
   * 于是"卡住的转写"也有了真正能重跑的路（详见 useTaskActions.js）。
   *
   * 入参是整条 item（不再只是 id），因为要先判它是不是还在跑。
   */
  async function retry(item) {
    const it = typeof item === 'object' && item !== null ? item : { id: item }
    const r = await retryItem(it)
    toast(r.message, r.ok ? 'success' : 'error', r.ok ? 5000 : 8000)
    await load()
  }

  let timer = null
  let offSync = null

  onMounted(() => {
    void load()
    timer = setInterval(() => void load(), STATUS_POLL_MS)
    offSync = onDataChanged(({ source }) => {
      // 自己触发的刷新不用再来一遍
      if (source === 'status') return
      void load()
    })
  })

  onUnmounted(() => {
    if (timer) {
      clearInterval(timer)
      timer = null
    }
    offSync?.()
    offSync = null
  })

  return { load, retry }
}
