/**
 * 报表专用 Markdown 渲染（v71ar）。
 *
 * 只服务 ReportModal：markdown-it + 本地 highlight.js + mermaid。
 * 不替换全站 utils/markdown.js（那里有双链/图片等自定义规则）。
 * html:false 保证报表正文里的原始 HTML 永远被转义。
 */
import MarkdownIt from 'markdown-it'
import hljs from 'highlight.js/lib/common'
import mermaid from 'mermaid'

mermaid.initialize({ startOnLoad: false, theme: 'dark', securityLevel: 'strict' })

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: false,
  highlight(code, lang) {
    if (lang && hljs.getLanguage(lang)) {
      return `<pre class="hljs"><code>${hljs.highlight(code, { language: lang }).value}</code></pre>`
    }
    return `<pre class="hljs"><code>${md.utils.escapeHtml(code)}</code></pre>`
  }
})

/** mermaid 代码块先占位，渲染完再替换成 SVG。 */
export function useReportMarkdown() {
  async function render(body) {
    const source = String(body || '')
    const charts = []
    const masked = source.replace(/```mermaid\s*\n([\s\S]*?)```/g, (_all, code) => {
      charts.push(String(code).trim())
      return `\nMERMAID_SLOT_${charts.length - 1}_END\n`
    })
    let html = md.render(masked)

    for (let i = 0; i < charts.length; i += 1) {
      const slot = `<p>MERMAID_SLOT_${i}_END</p>`
      try {
        const { svg } = await mermaid.render(`rp-mermaid-${i}-${Date.now()}`, charts[i])
        html = html.replace(slot, `<div class="rp-mermaid">${svg}</div>`)
      } catch (e) {
        html = html.replace(
          slot,
          `<pre class="rp-mermaid-failed">图表渲染失败：${md.utils.escapeHtml(e.message || '')}</pre>`
        )
      }
    }
    return html
  }

  return { render }
}
