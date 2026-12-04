/**
 * 原创区自动建议队列（v71ap）。
 *
 * archiveSuggest 单次本地推理 1–3 分钟，且后端无缓存/无限频。
 * 这里用**串行队列 + 按稿去重**保证：同一时刻只有 1 个请求在飞，
 * 同一标题+正文不重复跑；关掉总开关后清队列、结果不回灌。
 */
import { ref, watch } from 'vue'
import { notesApi } from '../api/client'

export function createOriginalAutoSuggest({ autoSuggest, toast, getCurrent, onResult }) {
  const pending = []
  const done = new Set()
  const results = new Map()
  const pendingCount = ref(0)
  let running = false

  function currentKey() {
    const d = getCurrent() || {}
    return `draft:${String(d.title || '').trim()}|${String(d.body || '')
      .trim()
      .slice(0, 120)}`
  }

  function enqueue(key, title, body, isCurrent = false) {
    if (!autoSuggest.value) return
    if (String(body || '').trim().length < 40) return
    if (done.has(key) || pending.some((j) => j.key === key)) return
    pending.push({ key, title: String(title || ''), body: String(body), isCurrent })
    pendingCount.value = pending.length
    drain()
  }

  function enqueueCurrent() {
    const d = getCurrent() || {}
    enqueue(currentKey(), d.title, d.body, true)
  }

  function enqueueNote(note) {
    if (!note?.note_path) return
    enqueue(`note:${note.note_path}`, note.title || '', note.body || '')
  }

  async function drain() {
    if (running || !pending.length || !autoSuggest.value) return
    running = true
    const job = pending.shift()
    pendingCount.value = pending.length
    try {
      // v72d：自动建议走 keyword 秒出，绝不因为勾选了自动就挂住 1–3 分钟
      const r = await notesApi.archiveSuggest(job.title, job.body, 'keyword')
      // 在途期间用户可能关了开关：结果丢弃，不回灌
      if (!autoSuggest.value) return
      results.set(job.key, r)
      done.add(job.key)
      if (done.size > 100) done.clear()
      if (job.isCurrent && job.key === currentKey()) {
        onResult?.(r)
      } else {
        toast?.(`已为《${job.title || '未命名'}》生成建议`, 'ok')
      }
    } catch (e) {
      if (autoSuggest.value) toast?.('自动建议失败：' + (e.message || e), 'error')
    } finally {
      running = false
      drain()
    }
  }

  function clearPending() {
    pending.length = 0
    done.clear()
    pendingCount.value = 0
  }

  watch(autoSuggest, (on) => {
    if (!on) clearPending()
  })

  return { enqueue, enqueueCurrent, enqueueNote, clearPending, pendingCount, results }
}
