/**
 * Vditor 的静态配置与主题适配（从 MarkdownEditor 抽出）。
 *
 * 抽出的原因有两条：
 *   1. MarkdownEditor 已顶到 500 行棘轮上限，主题适配又加了四十多行；
 *   2. 这些是**与组件生命周期无关**的常量与纯函数，放一起更好读：
 *      CDN 路径、斜杠命令表、主题映射、主题应用/监听。
 */

export const VEDITOR_CDN = '/vditor'
export const CONTENT_THEME_PATH = `${VEDITOR_CDN}/dist/css/content-theme`

/** 斜杠命令：插入块骨架，不是说明文字。 */
export const SLASH = [
  { key: 'h1 一级标题', value: '# ' },
  { key: 'h2 二级标题', value: '## ' },
  { key: 'h3 三级标题', value: '### ' },
  { key: 'bullet 无序列表', value: '- ' },
  { key: 'ordered 有序列表', value: '1. ' },
  { key: 'todo 待办', value: '- [ ] ' },
  { key: 'quote 引用', value: '> ' },
  { key: 'code 代码块', value: '```\n\n```\n' },
  { key: 'table 表格', value: '| 列 1 | 列 2 |\n| --- | --- |\n|  |  |\n' },
  { key: 'divider 分隔线', value: '\n---\n' },
  { key: 'link 引用笔记', value: '[[' }
]

/**
 * 当前站点主题。
 *
 * 真值来源是 `<html data-theme="dark|light">`：main.js 启动即写，
 * 「设置 → 个性化」切换时改写。Vditor 必须跟着它走，
 * 否则切到浅色后正文和侧栏都变浅，只有编辑器还是一块深色。
 */
export function currentTheme() {
  const t = document.documentElement.dataset.theme
  // kraft（牛皮纸）也是浅色底 —— 必须一起走 classic，
  // 否则米黄页面里会嵌一块深色编辑器（v45 新增主题时补的）。
  return t === 'light' || t === 'kraft' ? 'light' : 'dark'
}

/** 站点主题 → Vditor 的 chrome 主题名（它的浅色叫 classic）。 */
export function chromeTheme(theme) {
  return theme === 'light' ? 'classic' : 'dark'
}

/**
 * 把主题应用到**已创建**的编辑器实例。
 * setTheme 在旧版本可能不存在 → 静默跳过，不影响编辑。
 */
export function applyEditorTheme(editor, hostEl) {
  const theme = currentTheme()
  try {
    editor?.setTheme?.(chromeTheme(theme), theme, undefined, CONTENT_THEME_PATH)
  } catch {
    /* 老版本无 setTheme */
  }
  hostEl?.classList.toggle('sb-editor--light', theme === 'light')
}

/**
 * 监听 `<html data-theme>` 变化，返回 observer（调用方负责 disconnect）。
 */
export function observeTheme(onChange) {
  const observer = new MutationObserver((records) => {
    if (records.some((r) => r.attributeName === 'data-theme')) onChange()
  })
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-theme']
  })
  return observer
}
