/**
 * URL 抽取（纯函数，可在 node 里直接测）。
 *
 * 为什么单独成文件：采集区（CollectSection）、剪贴板监听、浏览器扩展深链
 * 三处都要从文本里扒链接，各自写一遍正则必然不一致（尾部标点、中文标点、
 * 超长串的处理细节多）。这里做唯一实现。
 */

/** 允许出现在 URL 尾部的字符；其余（中文标点、右括号、句点）一律剥掉。 */
const TRAILING_JUNK = /[.,;:!?'"）)】》\]}>，。；：！？、]+$/

/**
 * 从任意文本中抽取 http/https 链接。
 *
 * @param {string|null|undefined} text 用户粘贴的文本
 * @param {{maxLen?: number}} [options] maxLen：单条 URL 长度上限，默认 4096
 * @returns {{urls: string[], rejected: Array<{value: string, reason: string}>}}
 */
export function extractUrls(text, options = {}) {
  const maxLen = Number(options.maxLen) > 0 ? Number(options.maxLen) : 4096
  const urls = []
  const rejected = []
  const seen = new Set()

  const raw = typeof text === 'string' ? text : ''
  if (!raw.trim()) return { urls, rejected }

  // 只认 http/https，且**只吃 RFC 3986 合法字符** —— 中文、空格、引号、
  // 尖括号都会自然截断。若用 \S+，中文标点后面的整句都会被吞进 URL。
  const re = /https?:\/\/[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+/gi
  let m
  while ((m = re.exec(raw)) !== null) {
    const value = m[0].replace(TRAILING_JUNK, '')
    if (!value) continue
    if (value.length > maxLen) {
      rejected.push({ value: value.slice(0, 60) + '…', reason: '链接过长' })
      continue
    }
    // 去掉尾部不完整的协议（如 "https://"）
    if (/^https?:\/\/$/i.test(value)) {
      rejected.push({ value, reason: '链接不完整' })
      continue
    }
    if (seen.has(value)) continue
    seen.add(value)
    urls.push(value)
  }
  return { urls, rejected }
}

/** 从单条 URL 推测平台（仅用于显示，不参与抓取决策）。 */
export function detectPlatformHint(url) {
  const u = String(url || '').toLowerCase()
  if (u.includes('bilibili.com') || u.includes('b23.tv')) return 'bilibili'
  if (u.includes('douyin.com')) return 'douyin'
  if (u.includes('kuaishou.com')) return 'kuaishou'
  if (u.includes('xiaohongshu.com') || u.includes('xhslink.com')) return 'xiaohongshu'
  if (u.includes('youtube.com') || u.includes('youtu.be')) return 'youtube'
  return 'web'
}
