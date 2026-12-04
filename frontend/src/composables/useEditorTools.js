/**
 * 编辑器工具栏 20 项（v71ad 批次 3，用户截图清单）。
 *
 * 为什么独立成 composable：editor/ 目录有 500 行额度，`vditorOptions.js`
 * 只负责把按钮名拼进配置，按钮的图标与点击实现放这里才不会撑爆目录。
 *
 * 20 项一一对应（顺序按用户截图）：
 *   撤销 undo / 重做 redo / 插入内部链接 wikilink / 插入附件 attach /
 *   添加标签 tag / 无序列表 list / 有序列表 ordered-list / 小标题 headings /
 *   缩进列表 indent / 嵌入内容 embed / 加粗 bold / 倾斜 italic /
 *   删除线 strike / 高亮 highlight / 代码块 code / 引用 quote /
 *   插入链接 link / 待办 check / 取消列表缩进 outdent / 设置移动端工具栏 mobile-tools
 *
 * 注意 Vditor 3.11 的常量里**没有 `ordered`**（只有 `ordered-list`），
 * 旧配置传 `ordered` 会在构造工具栏时抛 TypeError —— 这是现成 bug。
 */

export const TOOLBAR_FULL = [
  'undo',
  'redo',
  'wikilink',
  'attach',
  'tag',
  '|',
  'list',
  'ordered-list',
  'headings',
  'indent',
  'outdent',
  '|',
  'embed',
  'bold',
  'italic',
  'strike',
  'highlight',
  '|',
  'code',
  'quote',
  'link',
  'check',
  '|',
  'mobile-tools'
]

/** 精简档：高频 8 项，仍保留切回完整的入口。 */
export const TOOLBAR_MOBILE = [
  'undo',
  'redo',
  'bold',
  'italic',
  'list',
  'wikilink',
  'tag',
  'mobile-tools'
]

/** 给契约测试用的语义清单（顺序 = 用户截图顺序）。 */
export const TOOL_FEATURE_NAMES = [
  'undo',
  'redo',
  'wikilink',
  'attach',
  'tag',
  'list',
  'ordered-list',
  'headings',
  'indent',
  'embed',
  'bold',
  'italic',
  'strike',
  'highlight',
  'code',
  'quote',
  'link',
  'check',
  'outdent',
  'mobile-tools'
]

/** 本站自定义按钮（其余都是 Vditor 内置名）。 */
export const CUSTOM_TOOL_NAMES = ['wikilink', 'attach', 'tag', 'embed', 'highlight', 'mobile-tools']

/** 自定义按钮定义：click 签名 `(event, vditor)`，这里只要调闭包。 */
export function createToolItems(handlers = {}) {
  const item = (name, icon, tip, fn) => ({
    name,
    icon: `<span class="sb-tool-glyph">${icon}</span>`,
    tip,
    click: () => fn?.()
  })
  return {
    wikilink: item('wikilink', '⛓', '插入内部链接（Ctrl+K）', handlers.wikilink),
    attach: item('attach', '⊞', '插入附件', handlers.attach),
    tag: item('tag', '＃', '添加标签', handlers.tag),
    embed: item('embed', '◫', '嵌入内容', handlers.embed),
    highlight: item('highlight', '▨', '高亮 / 取消高亮', handlers.highlight),
    'mobile-tools': item('mobile-tools', '⚙', '设置移动端工具栏', handlers.mobileTools)
  }
}

/** 光标/选区是否落在编辑器里（浮层按钮点击后选区可能已经丢了）。 */
function editorRange(ed) {
  const sel = window.getSelection?.()
  if (!sel || !sel.rangeCount) return null
  const range = sel.getRangeAt(0)
  const node =
    range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement
  if (!node || !ed?.vditor?.element?.contains(node)) return null
  return { sel, range }
}

/** 手动改 DOM 后必须自己派 input，否则 Vditor 内部状态与正文分叉。 */
function fireInput(ed) {
  const el = ed?.vditor?.ir?.element || ed?.vditor?.wysiwyg?.element || ed?.vditor?.sv?.element
  el?.dispatchEvent?.(new Event('input', { bubbles: true }))
}

/**
 * `==高亮==` 包裹 / 取消。
 *
 * Vditor 的 preview.markdown.mark 只是渲染开关，按钮得自己写；
 * 光标已经落在 `==...==` 里时再点一次要能脱掉，否则用户只能手工删等号。
 */
export function toggleMark(ed, mark = '==', placeholder = '高亮') {
  const ctx = editorRange(ed)
  if (!ctx) {
    ed?.insertValue?.(`${mark}${placeholder}${mark}`)
    return
  }
  const { sel, range } = ctx

  if (range.collapsed && range.startContainer.nodeType === Node.TEXT_NODE) {
    const node = range.startContainer
    const text = node.textContent || ''
    const pos = range.startOffset
    const left = text.lastIndexOf(mark, Math.max(0, pos - mark.length))
    const right = text.indexOf(mark, pos)
    if (left >= 0 && right > left + mark.length) {
      const inner = text.slice(left + mark.length, right)
      const fresh = document.createTextNode(
        text.slice(0, left) + inner + text.slice(right + mark.length)
      )
      const wipe = document.createRange()
      wipe.selectNodeContents(node)
      wipe.deleteContents()
      wipe.insertNode(fresh)
      const caret = document.createRange()
      caret.setStart(fresh, left + inner.length)
      caret.collapse(true)
      sel.removeAllRanges()
      sel.addRange(caret)
      fireInput(ed)
      return
    }
  }

  const selected = sel.toString() || placeholder
  const wrapped = document.createTextNode(`${mark}${selected}${mark}`)
  range.deleteContents()
  range.insertNode(wrapped)
  const caret = document.createRange()
  if (selected === placeholder) {
    caret.setStart(wrapped, mark.length)
    caret.setEnd(wrapped, mark.length + placeholder.length)
  } else {
    caret.setStartAfter(wrapped)
    caret.collapse(true)
  }
  sel.removeAllRanges()
  sel.addRange(caret)
  fireInput(ed)
}
