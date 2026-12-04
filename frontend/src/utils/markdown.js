/**
 * 轻量 Markdown 渲染（阅读页用）。
 *
 * 为什么自己写而不是引库：
 *   · 仓库已有 vditor，但它的 `preview` 是异步 + 依赖 CDN 资源 + 走 contenteditable 那一套，
 *     拿来渲染一段只读正文属于杀鸡用牛刀，还会让首屏闪一下；
 *   · 只读场景需要的语法很小一撮（标题/列表/引用/代码/强调/链接/双链），
 *     自己实现可控且能保证**先转义再解析**，不会把笔记内容当 HTML 执行。
 *
 * 安全约定（重要）：
 *   · 所有文本先 `escapeHtml`，再套标签；任何标签都不来自原文；
 *   · 链接只放行 http(s)/mailto/站内相对路径与锚点，`javascript:` 一律降级成纯文本；
 *   · `[[双链]]` 渲染成 `<a data-wikilink="标题">`，点击由调用方决定怎么跳。
 *
 * 纯函数：不碰 DOM、不读全局状态，输入输出一一对应。
 */

const ESCAPES = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;'
}

export function escapeHtml(text) {
  return String(text ?? '').replace(/[&<>"']/g, (ch) => ESCAPES[ch])
}

/** 链接白名单：协议只有这三种（+ 站内相对路径/锚点）。 */
function safeHref(href) {
  const value = String(href || '').trim()
  if (!value) return null
  if (/^(https?:|mailto:)/i.test(value)) return value
  // 站内相对路径、锚点、绝对路径
  if (/^(\/|#|\.{0,2}\/)/.test(value)) return value
  // 裸域名不常见，一律不放行，避免 javascript: / data: 混进来
  return null
}

/**
 * 行内标记 → HTML。
 * @param {string} escaped 已经过 escapeHtml 的文本
 */
function inline(escaped) {
  let out = escaped

  // 行内代码先摘出来：里面的 ** 和 [[ 不该再被解析
  const codes = []
  /** 已生成的 HTML 片段（图片等），先占位、强调处理完再还原。 */
  const holders = []
  out = out.replace(/`([^`\n]+)`/g, (_m, code) => {
    codes.push(code)
    return `\uE000${codes.length - 1}\uE001`
  })

  /*
   * v70z（用户 2026-11-24）：「阅读显示不出插入的图谱」。
   *
   * `![[assets/x.png]]` 是**图片嵌入**，但下面那条 `[[双链]]` 正则
   * 会把 `![[...]]` 里的一部分也吃掉，生成一个链接 —— 于是图片永远
   * 显示成一行文字，点了还跳不动。
   *
   * 必须**先**处理 `![[...]]`（带感叹号），再处理 `[[...]]`，
   * 否则顺序一反就救不回来。
   *
   * 图片走 `/api/upload/file?path=` 取（后端按 vault 相对路径读），
   * 因为 `<vault>/assets` 和前端构建产物的 `dist/assets` 是两个目录，
   * 直接写 `/assets/x.png` 会 404。
   *
   * 非图片的 `![[x.mp3]]` 等按文件名生成普通链接（不可内联播放，
   * 音频播放器由上传时的 `<audio>` 标签负责）。
   */
  out = out.replace(/!\[\[([^[\]|]+)(?:\|([^[\]]+))?\]\]/g, (_m, target, alias) => {
    const rel = String(target || '').trim()
    if (!rel) return _m
    // 按扩展名判断能不能内联显示
    if (/\.(png|jpe?g|gif|webp|bmp|svg|avif)$/i.test(rel)) {
      const src = `/api/upload/file?path=${encodeURIComponent(rel)}`
      const alt = String(alias || rel).trim()
      /*
       * **必须占位**：文件名常带下划线（`屏幕截图_2026-11-24_141456.png`），
       * 而下面的斜体规则 `_x_` 会把 `_2026-11-24_` 当成斜体标记，
       * 生成 `<em>` 插进 URL 里 —— 实测把整个 src 弄成
       * `...%E5%B1%8F%E5%B9%95%E6%88%AA%E5%9B%BE<em>2026-11-24</em>141456.png`，
       * 图片 404。
       *
       * 所以先把标签存进 holders，用占位符顶上；等强调规则跑完再还原。
       */
      holders.push(
        `<img class="wiki-img" src="${src}" alt="${alt}" loading="lazy" data-wiki-src="${rel}">`
      )
      return `\uE100${holders.length - 1}\uE101`
    }
    const label = String(alias || rel).trim()
    return `<a class="wikilink" href="#" data-wikilink="${rel}">${label}</a>`
  })

  // [[双链]] / [[目标|显示名]]
  out = out.replace(
    /\[\[([^[\]|]+)(?:\|([^[\]]+))?\]\]/g,
    (_m, target, label) =>
      `<a class="wikilink" href="#" data-wikilink="${target.trim()}">${(label || target).trim()}</a>`
  )

  // 图片 ![alt](src)  — src 同样走白名单，相对路径由后端静态托管
  out = out.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m, alt, src) => {
    const href = safeHref(src)
    return href ? `<img src="${href}" alt="${alt}" loading="lazy">` : m
  })

  // 链接 [文字](url)
  out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, text, href) => {
    const safe = safeHref(href)
    if (!safe) return text
    const ext = /^https?:/i.test(safe)
    const attrs = ext ? ' target="_blank" rel="noopener noreferrer"' : ''
    return `<a href="${safe}"${attrs}>${text}</a>`
  })

  // 强调：先粗体/删除线，再斜体（顺序不能反，否则 **x** 会被斜体规则切碎）
  out = out
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/__([^_\n]+)__/g, '<strong>$1</strong>')
    .replace(/~~([^~\n]+)~~/g, '<del>$1</del>')
    .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/(^|[^_])_([^_\n]+)_/g, '$1<em>$2</em>')

  // 还原行内代码
  out = out.replace(/\uE000(\d+)\uE001/g, (_m, i) => `<code>${codes[Number(i)]}</code>`)
  // 还原占位的 HTML 片段（图片等）
  out = out.replace(/\uE100(\d+)\uE101/g, (_m, i) => holders[Number(i)] ?? '')
  return out
}

const BLOCK_START = [
  /^```/,
  /^(#{1,6})\s/,
  /^>\s?/,
  /^\s*[-*+]\s+/,
  /^\s*\d+\.\s+/,
  /^\s*([-*_])\1{2,}\s*$/
]

const isBlockStart = (line) => BLOCK_START.some((re) => re.test(line))

/** 列表项里的 `[ ]` / `[x]` 转成勾选符号。 */
function listItemHtml(raw) {
  let text = raw.trim()
  let mark = ''
  const task = /^\[([ xX])\]\s+/.exec(text)
  if (task) {
    mark = task[1].toLowerCase() === 'x' ? '☑ ' : '☐ '
    text = text.slice(task[0].length)
  }
  return `<li>${mark}${inline(escapeHtml(text))}</li>`
}

export function renderMarkdown(src) {
  const lines = String(src ?? '')
    .replace(/\r\n?/g, '\n')
    .split('\n')
  const out = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]

    if (!line.trim()) {
      i += 1
      continue
    }

    // 围栏代码块
    const fence = /^```(\w*)\s*$/.exec(line)
    if (fence) {
      const body = []
      i += 1
      while (i < lines.length && !/^```\s*$/.test(lines[i])) {
        body.push(lines[i])
        i += 1
      }
      i += 1 // 跳过结束围栏
      const lang = fence[1] ? ` class="language-${escapeHtml(fence[1])}"` : ''
      out.push(`<pre><code${lang}>${escapeHtml(body.join('\n'))}</code></pre>`)
      continue
    }

    // 标题
    const heading = /^(#{1,6})\s+(.*)$/.exec(line)
    if (heading) {
      const level = heading[1].length
      out.push(`<h${level}>${inline(escapeHtml(heading[2].trim()))}</h${level}>`)
      i += 1
      continue
    }

    // 分隔线
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      out.push('<hr>')
      i += 1
      continue
    }

    // 引用（内部递归，支持嵌套语法）
    if (/^>\s?/.test(line)) {
      const body = []
      while (i < lines.length && /^>\s?/.test(lines[i])) {
        body.push(lines[i].replace(/^>\s?/, ''))
        i += 1
      }
      out.push(`<blockquote>${renderMarkdown(body.join('\n'))}</blockquote>`)
      continue
    }

    // 无序列表
    if (/^\s*[-*+]\s+/.test(line)) {
      const items = []
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(listItemHtml(lines[i].replace(/^\s*[-*+]\s+/, '')))
        i += 1
      }
      out.push(`<ul>${items.join('')}</ul>`)
      continue
    }

    // 有序列表
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = []
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(listItemHtml(lines[i].replace(/^\s*\d+\.\s+/, '')))
        i += 1
      }
      out.push(`<ol>${items.join('')}</ol>`)
      continue
    }

    // 段落：连续非空、且不是其它块起始的行
    const para = []
    while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i])) {
      para.push(lines[i])
      i += 1
    }
    if (para.length) {
      out.push(`<p>${para.map((t) => inline(escapeHtml(t))).join('<br>')}</p>`)
    } else {
      // 兜底：本行没能被任何规则吃掉，原样输出，避免死循环
      out.push(`<p>${inline(escapeHtml(line))}</p>`)
      i += 1
    }
  }

  return out.join('\n')
}

/**
 * 去掉正文开头与标题重复的一级标题。
 *
 * B/C 层笔记的 md 正文通常以 `# 标题` 开头，而阅读页上方已经有 h1，
 * 不处理就是同一行字出现两次。
 */
export function stripLeadingTitle(body, title) {
  const lines = String(body ?? '').split('\n')
  const first = lines.findIndex((l) => l.trim())
  if (first < 0) return String(body ?? '')
  const hit = /^#\s+(.*)$/.exec(lines[first].trim())
  if (!hit) return String(body ?? '')
  const same = hit[1].trim() === String(title ?? '').trim()
  if (!same) return String(body ?? '')
  return lines.slice(first + 1).join('\n')
}

// v73（#17）：带行号阅读器内联图片，不用 renderMarkdown（那会丢行号）
export function splitWikiImageLine(line) {
  const ln = String(line ?? ''),
    parts = []
  const re = /!\[\[([^[\]|]+)(?:\|([[^\]]+))?\]\]/g
  const ext = /\.(png|jpe?g|gif|webp|bmp|svg|avif)$/i
  let last = 0,
    m
  while ((m = re.exec(ln)) !== null) {
    const rel = String(m[1] || '').trim()
    if (!rel || !ext.test(rel)) continue
    if (m.index > last) parts.push({ kind: 'text', text: ln.slice(last, m.index) })
    parts.push({
      kind: 'image',
      text: m[0],
      rel,
      src: `/api/upload/file?path=${encodeURIComponent(rel)}`,
      alt: String(m[2] || rel).trim()
    })
    last = m.index + m[0].length
  }
  if (!parts.length) return [{ kind: 'text', text: ln }]
  if (last < ln.length) parts.push({ kind: 'text', text: ln.slice(last) })
  return parts
}
