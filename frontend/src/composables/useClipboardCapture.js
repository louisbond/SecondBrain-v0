/**
 * 采集汇聚：剪贴板监听 + 浏览器扩展深链（纯前端，Phase A 不依赖后端新接口）。
 *
 * 借鉴 SnapAny 的"扩展一键推送"思路，但**只做接收侧**：
 * 扩展把 URL 拼成 `/workbench?url=...&title=...&source=ext` 打开页面，
 * 这里解析后**预填**到采集框，仍需用户点一次"加入采集"——不自动提交。
 *
 * 剪贴板监听默认关闭：浏览器权限、隐私观感都不适合默认开启。
 */
import { ref, onBeforeUnmount } from 'vue'
import { extractUrls } from '../utils/urlExtract.js'

/** 深链参数 → 待采集条目。解码失败保留原文，绝不让页面崩。 */
export function parseDeepLink(query) {
  const q = query && typeof query === 'object' ? query : {}
  const out = { entries: [], rejected: [], origin: 'manual' }

  const rawUrl = typeof q.url === 'string' ? q.url : ''
  const rawTitle = typeof q.title === 'string' ? q.title : ''
  const origin = typeof q.source === 'string' ? q.source : ''

  if (origin === 'ext') out.origin = 'extension'

  if (!rawUrl) return out

  let decoded = rawUrl
  try {
    decoded = decodeURIComponent(rawUrl)
  } catch {
    /* 编码损坏：按原文处理，extractUrls 会再筛一遍 */
  }

  const { urls, rejected } = extractUrls(decoded)
  out.rejected = rejected
  if (!urls.length) {
    out.rejected.push({ value: String(decoded).slice(0, 60), reason: '不是有效的 http(s) 链接' })
    return out
  }

  let title = ''
  try {
    title = rawTitle ? decodeURIComponent(rawTitle) : ''
  } catch {
    title = rawTitle
  }

  out.entries = urls.map((url) => ({
    url,
    title: urls.length === 1 ? title : '',
    platform: ''
  }))
  return out
}

/**
 * @param {{onIncoming?: (payload: {entries:any[], skipped:any[], origin:string}) => void}} [options]
 */
export function useClipboardCapture(options = {}) {
  const listening = ref(false)
  const origin = ref('manual')
  const incoming = ref({ entries: [], skipped: [] })
  const supported = typeof window !== 'undefined' && !!navigator?.clipboard?.readText

  async function readOnce() {
    if (!supported) return null
    try {
      const text = await navigator.clipboard.readText()
      return text
    } catch {
      return null
    }
  }

  /** 手动触发一次：读剪贴板 → 解析 → 通知。 */
  async function pullOnce() {
    const text = await readOnce()
    if (!text) return { entries: [], skipped: [], origin: 'clipboard' }
    const { urls, rejected } = extractUrls(text)
    const payload = {
      entries: urls.map((url) => ({ url, title: '', platform: '' })),
      skipped: rejected,
      origin: 'paste'
    }
    origin.value = 'paste'
    incoming.value = payload
    options.onIncoming?.(payload)
    return payload
  }

  function startListen() {
    if (listening.value) return
    listening.value = true
  }

  function stopListen() {
    listening.value = false
  }

  function reset() {
    origin.value = 'manual'
    incoming.value = { entries: [], skipped: [] }
  }

  onBeforeUnmount(() => {
    stopListen()
  })

  return {
    listening,
    origin,
    incoming,
    supported,
    pullOnce,
    startListen,
    stopListen,
    reset
  }
}
