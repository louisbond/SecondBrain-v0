/**
 * 编辑器里的 `[[双链]]` 补全（v67 从 MarkdownEditor 抽出）。
 *
 * 抽出的原因：MarkdownEditor.vue 顶到 500 行棘轮上限
 * （`useImageDrop.js` / `useFileInsert.js` / `vditorOptions.js` 都是同一次拆的）。
 *
 * 这一块管的是「打到 `[[` 时弹候选、上下选、回车插入」：
 *   · `readLinkToken` —— 光标前是否正处在 `[[查询` 中
 *   · `caretPoint` —— 把光标位置换算成相对组件的位置（决定候选框弹在哪）
 *   · `insertWikilink` —— 把 `[[查询` 替换成 `[[标题]]`（直接改 DOM，
 *     因为 Vditor 没有"替换光标前 N 个字符"的 API）
 */

import { onBeforeUnmount, ref } from 'vue'
import { notesApi } from '../api/client'
import { tagsApi } from '../api/taxonomy'

/**
 * @param {object} opts
 * @param {import('vue').Ref} opts.host   组件根元素（换算候选框位置用）
 * @param {() => any} opts.editor        取 Vditor 实例
 * @param {() => boolean} opts.disabled  紧凑/只读时不启用补全
 * @param {() => void} opts.onChanged    内容变了通知父组件
 * @param {() => void} opts.onStats      需要重算字数
 */
export function useLinkPicker({ host, editor, disabled, onChanged, onStats }) {
  const picker = ref({ open: false, query: '', items: [], left: 0, top: 0, active: 0 })
  // v71ad：同一个候选浮层复用三种插入形态（note=[[x]] / embed=![[x]] / tag=#x）
  const mode = ref('note')
  let pickerTimer = null
  let caretRange = null

  /** 光标前是否正处在 `[[查询` 中。 */
  function readLinkToken() {
    const sel = window.getSelection()
    if (!sel || !sel.rangeCount) return null
    const range = sel.getRangeAt(0)
    if (!range.collapsed) return null
    const node = range.startContainer
    if (node.nodeType !== Node.TEXT_NODE) return null
    const match = /\[\[([^[\]]{0,40})$/.exec(node.textContent.slice(0, range.startOffset))
    return match ? { range, query: match[1] } : null
  }

  /** 光标 → 相对组件左上角的坐标（候选框就弹在这）。 */
  function caretPoint(range) {
    const hostRect = host.value?.getBoundingClientRect()
    let rect
    try {
      rect = range.getClientRects()[0] || range.getBoundingClientRect()
    } catch {
      rect = null
    }
    if (!rect || (!rect.width && !rect.height) || !hostRect) return null
    return { left: rect.left - hostRect.left, top: rect.bottom - hostRect.top + 6 }
  }

  /** 每次输入后调用：命中 `[[` 就打开候选并拉数据。 */
  function maybeOpen() {
    if (disabled()) return
    // v71ad：按钮打开的 tag/embed 浮层不能被编辑器随后的 input 回调关掉。
    // Vditor 点工具栏按钮后会触发 input → 这里若照常走 `[[` token 判定，
    // 没有 token 就把刚弹出的浮层关了 —— 用户看到"点了没反应"。
    if (mode.value !== 'note' && picker.value.open) return
    // 打字打出 `[[` 永远是内部链接，不能沿用上一次按钮留下的 tag/embed 模式
    if (mode.value !== 'note') mode.value = 'note'
    const token = readLinkToken()
    if (!token) {
      if (picker.value.open) picker.value.open = false
      return
    }
    const point = caretPoint(token.range)
    if (!point) return
    caretRange = token.range
    picker.value = { ...picker.value, open: true, query: token.query, ...point, active: 0 }
    loadSuggest(token.query)
  }

  /** Ctrl+K / 工具栏按钮：不看光标前有没有 `[[`，直接开候选。 */
  function openByShortcut(kind = 'note') {
    mode.value = kind
    const sel = window.getSelection()
    const range = sel && sel.rangeCount ? sel.getRangeAt(0) : null
    const point = range ? caretPoint(range) : null
    caretRange = range
    picker.value = {
      ...picker.value,
      open: true,
      query: '',
      active: 0,
      left: point?.left ?? 24,
      top: (point?.top ?? 60) + 6
    }
    loadSuggest('')
  }

  /** 拉候选（防抖 140ms：连续打字不能每个键都打接口）。 */
  function loadSuggest(query, kind = mode.value) {
    clearTimeout(pickerTimer)
    pickerTimer = setTimeout(async () => {
      try {
        // 标签走受控词表（只读），笔记走 notes 索引；两边都归一成 title 给浮层渲染
        const res =
          kind === 'tag'
            ? await tagsApi.suggest(query || '', 10)
            : await notesApi.suggest(query || '', 10)
        picker.value.items = (res.items || []).map((it) => ({
          ...it,
          title: it.title || it.name
        }))
      } catch {
        picker.value.items = []
      }
    }, 140)
  }

  /**
   * 把 `[[查询` 替换成 `[[标题]]`；没有 token 就直接在光标处插入。
   *
   * 为什么要直接改 DOM：Vditor 没有「替换光标前 N 个字符」的接口，
   * 只能手工 range.deleteContents() + insertNode，然后手动派发 input
   * 事件让 Vditor 自己同步内部状态。
   */
  function insert(title) {
    const text =
      mode.value === 'tag' ? `#${title}` : mode.value === 'embed' ? `![[${title}]]` : `[[${title}]]`
    const target =
      caretRange || (window.getSelection()?.rangeCount ? window.getSelection().getRangeAt(0) : null)

    if (target && target.startContainer?.nodeType === Node.TEXT_NODE) {
      const node = target.startContainer
      const match = /\[\[([^[\]]{0,40})$/.exec(node.textContent.slice(0, target.startOffset))
      const range = document.createRange()
      range.setStart(node, match ? target.startOffset - match[0].length : target.startOffset)
      range.setEnd(node, target.startOffset)
      range.deleteContents()
      const textNode = document.createTextNode(text)
      range.insertNode(textNode)
      range.setStartAfter(textNode)
      range.collapse(true)
      const sel = window.getSelection()
      sel.removeAllRanges()
      sel.addRange(range)
      node.parentElement?.dispatchEvent(new Event('input', { bubbles: true }))
    } else {
      try {
        editor()?.insertValue(text)
      } catch {
        /* 光标不在编辑器内 */
      }
    }

    picker.value.open = false
    onChanged?.()
    onStats?.()
  }

  /** 键盘上下选。 */
  function step(dir) {
    const items = picker.value.items
    if (!items.length) return
    picker.value.active = (picker.value.active + dir + items.length) % items.length
  }

  /** 回车确认（取当前高亮项）。 */
  function confirm() {
    const item = picker.value.items[picker.value.active]
    if (item) insert(item.title)
  }

  function close() {
    picker.value.open = false
  }

  // 防抖定时器归本 composable 管，卸载时自己清（父组件不用知道它存在）
  onBeforeUnmount(() => clearTimeout(pickerTimer))

  return { picker, mode, maybeOpen, openByShortcut, insert, step, confirm, close }
}
