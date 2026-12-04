/**
 * 命令式确认弹窗（v70t）。
 *
 * ## 解决的问题
 *
 * 项目里有 11 处用原生 `window.confirm` 做删除确认，见
 * `components/ConfirmDialog.vue` 顶部的清单。原生弹窗在深色主题的
 * WebView2 里很突兀（浅色方块 + 标题显示 localhost 地址），
 * 而且**显示不了多行清单** —— 而删除预览恰恰是一份清单
 * （"将删除 A 层原文 / 归档音频 / B 层成品…"）。
 *
 * ## 为什么做成命令式
 *
 * 那 11 处调用点的结构都是：
 *
 *   if (!window.confirm(text)) return
 *   await doSomething()
 *
 * 如果改成声明式（模板里放 <ConfirmDialog> + v-model），每处都要
 * 拆出一个状态 ref、把后续逻辑挪进 @confirm 回调 —— 改动面大、
 * 容易漏改，而且这些调用点很多在 composable 里（根本没有模板）。
 *
 * 所以提供一个 await 版本：
 *
 *   import { askConfirm } from '../../composables/useConfirm'
 *   if (!(await askConfirm({ title: '删除', lines: [...] }))) return
 *
 * **调用点只换一个函数名**，控制流完全不变。这个组件实例挂在 App.vue
 * 一处，全局共用。
 */

import { reactive } from 'vue'

/** 全局弹窗状态（App.vue 里的 <ConfirmDialog> 绑它）。 */
export const confirmState = reactive({
  open: false,
  title: '确认操作',
  lines: [],
  message: '',
  okText: '确定',
  cancelText: '取消',
  danger: false,
  /** 内部：resolve 挂在这里，避免外部误用 */
  _resolve: null
})

/**
 * 弹出确认框，等用户选择。
 *
 * @param {object} opts
 * @param {string} [opts.title] 标题
 * @param {string[]} [opts.lines] 正文（每项一行，删除清单用这个）
 * @param {string} [opts.message] 单行正文（lines 为空时用它）
 * @param {string} [opts.okText] 确认按钮文案
 * @param {string} [opts.cancelText] 取消按钮文案
 * @param {boolean} [opts.danger] 危险操作（删除）→ 红色按钮
 * @returns {Promise<boolean>} 用户是否确认
 */
export function askConfirm(opts = {}) {
  // 上一个还没关就又弹一个：先把上一个当"取消"结束，避免 Promise 永久挂起
  if (confirmState._resolve) {
    const prev = confirmState._resolve
    confirmState._resolve = null
    prev(false)
  }

  confirmState.title = opts.title || '确认操作'
  confirmState.lines = Array.isArray(opts.lines) ? opts.lines : []
  confirmState.message = opts.message || ''
  confirmState.okText = opts.okText || '确定'
  confirmState.cancelText = opts.cancelText || '取消'
  confirmState.danger = Boolean(opts.danger)
  confirmState.open = true

  return new Promise((resolve) => {
    confirmState._resolve = resolve
  })
}

/** 供 <ConfirmDialog> 调：结束本次询问。 */
export function settleConfirm(ok) {
  const fn = confirmState._resolve
  confirmState._resolve = null
  confirmState.open = false
  if (fn) fn(Boolean(ok))
}
