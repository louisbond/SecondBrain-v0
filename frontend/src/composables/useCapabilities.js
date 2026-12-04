/**
 * 能力探测（单例）—— `/api/capabilities`。
 *
 * 为什么单独一个 composable：
 *  · 这是**进程级事实**（装没装 OCR、模型在不在），几分钟才变一次，
 *    不该跟着 2 秒/6 秒的任务轮询反复拉；
 *  · 多个页面要用（设置页自检、加工区的 AI 按钮），各拉一次就是三个请求。
 *
 * 和自检卡（`/api/diagnostics`）的分工：
 *  · capabilities = **能不能用 + 为什么不能用**（毫秒级，进程内判断）
 *  · diagnostics  = **现在有没有出问题**（含 DNS/代理/Web 探测，要几十秒）
 * 所以这里只拉 capabilities，不动 diagnostics。
 */
import { computed, ref } from 'vue'
import { api } from '../api/client'

const caps = ref(null)
const error = ref('')
/**
 * 上次探测成功的时间戳（毫秒）。
 *
 * v71j（用户 2026-11-29：「能力卡片感觉不稳定，和摆设差不多」）。
 *
 * 这张卡的数据是**缓存的**：后端 30 秒 TTL，前端拉到就不再重拉。
 * 用户装完 OCR 组件回来一看还是红的，会以为「重新探测」按钮没生效。
 * 把时间戳带到界面上，用户能自己判断"这是刚才的结论还是早上的"。
 */
const fetchedAt = ref(0)
let loading = false
let loaded = false
/** 进行中的请求（并发调用 ensure 时共用一次） */
let inflight = null

async function fetchCaps(force) {
  if (inflight) return inflight
  loading = true
  // `refresh=1` 绕过后端 30 秒缓存 —— 只有用户点「重新探测」时才需要
  // （装完组件不重启程序）。首次加载用缓存版，省掉那 3 秒。
  const url = force ? '/api/capabilities?refresh=1' : '/api/capabilities'
  inflight = (async () => {
    try {
      caps.value = await api.get(url)
      error.value = ''
      fetchedAt.value = Date.now()
      loaded = true
    } catch (e) {
      // 后端刚启动时可能还没就绪。保持 null，界面按"未知"处理，不弹窗。
      error.value = String(e?.message || e)
    } finally {
      loading = false
      inflight = null
    }
  })()
  return inflight
}

/** 重新探测（绕过缓存）。界面上的「⟳ 重新探测」调它。 */
function refresh() {
  return fetchCaps(true)
}

/**
 * 不可用项（供界面直接遍历）。
 *
 * 语义：`available === false` 或 `configured === false` 才算不可用。
 * `frontend_built` / `vault.writable` 这类布尔字段单独判断 ——
 * 它们没有 `available` 键，硬套会让"前端没构建"看起来像正常。
 */
const problems = computed(() => {
  const d = caps.value
  if (!d) return []
  const out = []
  const push = (key, label, ok, reason) => {
    if (!ok) out.push({ key, label, reason: reason || '不可用' })
  }
  push('frontend', '前端界面', d.frontend_built !== false, '前端构建产物缺失（只跑得出 API）')
  push('asr', '语音转写', d.asr?.available !== false, d.asr?.reason)
  push('ocr', '画面文字', d.ocr?.available !== false, d.ocr?.reason)
  push('embedding', '语义检索', d.embedding?.available !== false, d.embedding?.reason)
  push('llm', 'AI 接口', d.llm?.configured !== false, d.llm?.reason)
  push('vault', '笔记库', d.vault?.writable !== false, d.vault?.reason)
  return out
})

/** 有没有探测结果（没拉到之前不显示"全部正常"） */
const known = computed(() => Boolean(caps.value))

/** 一次足够：拉到就不再自动拉（设置页的刷新按钮会显式调 refresh）。 */
function ensure() {
  if (!loaded && !loading) void fetchCaps(false)
}

export function useCapabilities() {
  ensure()
  return { caps, problems, known, error, fetchedAt, refresh }
}
