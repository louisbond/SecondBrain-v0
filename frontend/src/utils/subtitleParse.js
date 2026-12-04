/**
 * 字幕解析（SRT / VTT → 带时间轴段落）。
 *
 * 为什么要自己解析：VideoToNo 支持"导入 .srt/.vtt 直接出笔记"，
 * 这比自己转写快几个数量级。浏览器端解析不需要任何依赖，
 * 也不该为了这点逻辑引入一个 npm 包。
 *
 * 安全约束：字幕里的 HTML 标签一律**剥离成纯文本**（不保留标签、
 * 更不 v-html）。字幕文件来自网络，是不可信输入。
 */

/** 时间轴行：00:00:01,000 --> 00:00:03,500（SRT 逗号 / VTT 点号） */
const TIME_LINE =
  /(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})/

/** 把任意片段变成安全纯文本：去标签、解实体、压缩空白。 */
function stripTags(text) {
  return String(text || '')
    .replace(/<[^>]*>/g, '')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&amp;/gi, '&')
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'")
    .replace(/\s+/g, ' ')
    .trim()
}

function toSeconds(h, m, s, ms) {
  const frac = Number(`0.${String(ms).padEnd(3, '0')}`)
  return Number(h) * 3600 + Number(m) * 60 + Number(s) + frac
}

/**
 * 解析字幕文本。
 * @param {string} text 字幕文件内容
 * @param {string} [ext] 'srt' | 'vtt'；缺省按内容自动判断
 * @returns {{segments: Array<{start:number,end:number,text:string}>, format:'srt'|'vtt'|'unknown'}}
 */
export function parseSubtitle(text, ext) {
  const raw = typeof text === 'string' ? text : ''
  if (!raw.trim()) return { segments: [], format: 'unknown' }

  const lower = String(ext || '').toLowerCase()
  const format =
    lower === 'srt' || lower === 'vtt'
      ? lower
      : /^WEBVTT/m.test(raw)
        ? 'vtt'
        : TIME_LINE.test(raw)
          ? 'srt'
          : 'unknown'

  if (!TIME_LINE.test(raw)) return { segments: [], format }

  const lines = raw.split(/\r?\n/)
  const segments = []
  let i = 0
  while (i < lines.length) {
    const m = TIME_LINE.exec(lines[i])
    if (!m) {
      i += 1
      continue
    }
    const start = toSeconds(m[1], m[2], m[3], m[4])
    const end = toSeconds(m[5], m[6], m[7], m[8])
    i += 1
    const buf = []
    while (i < lines.length && lines[i].trim() && !TIME_LINE.test(lines[i])) {
      // SRT 的纯序号行（出现在时间轴前）不会走到这里；正文里的纯数字要保留
      buf.push(lines[i])
      i += 1
    }
    const body = stripTags(buf.join(' '))
    if (body) segments.push({ start, end, text: body })
  }
  return { segments, format }
}

/** 段落 → 纯文本（每段一行）。 */
export function toPlainText(segments) {
  return (Array.isArray(segments) ? segments : [])
    .map((s) => String(s?.text || '').trim())
    .filter(Boolean)
    .join('\n')
}

/** 秒 → mm:ss 或 hh:mm:ss（时间码统一等宽显示）。 */
export function formatTime(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const pad = (n) => String(n).padStart(2, '0')
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`
}

/** 段数 + 时长概要，给界面用。 */
export function summarize(segments) {
  const list = Array.isArray(segments) ? segments : []
  if (!list.length) return { count: 0, duration: 0, chars: 0 }
  const last = list[list.length - 1]
  return {
    count: list.length,
    duration: Math.max(0, Number(last?.end) || 0),
    chars: list.reduce((n, s) => n + String(s?.text || '').length, 0)
  }
}
