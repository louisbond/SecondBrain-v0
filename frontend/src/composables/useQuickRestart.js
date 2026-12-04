/**
 * 任务条「刷新」按钮的新功能：快速重启（v71aq）。
 *
 * 按钮外观与文案保持「⟳ 刷新」不变，只改点击后的行为：
 *   1. 当前正在跑的那条：terminate + retry（会丢掉已转进度，从头重来）；
 *   2. 再调 refresh() 回收卡住超过 10 分钟的任务。
 * 必须确认；拒确认或忙碌时不动作。
 */
import { askConfirm } from './useConfirm'

export function useQuickRestart({ getActiveItem, busy, retryItem, refresh, toast }) {
  async function quickRestart() {
    if (busy.value) return false
    const item = getActiveItem()
    if (!item) {
      const n = await refresh()
      if (n > 0) toast?.(`已把 ${n} 条卡住的任务重新排队`, 'success', 5000)
      return true
    }

    busy.value = 'restart'
    try {
      const okGo = await askConfirm({
        title: '快速重启当前任务',
        lines: [
          `「${item.title || '未命名'}」`,
          '会丢掉已转进度，从头重来。',
          '随后把卡住超过 10 分钟的任务一起重新排队。'
        ],
        okText: '确认重启',
        danger: true
      })
      if (!okGo) return false

      const r = await retryItem(item)
      toast?.(r.message, r.ok ? 'success' : 'error', r.ok ? 5000 : 8000)
      if (!r.ok) return false
      const n = await refresh()
      if (n > 0) toast?.(`已把 ${n} 条卡住的任务重新排队`, 'success', 5000)
      return true
    } finally {
      busy.value = ''
    }
  }

  return { quickRestart }
}
