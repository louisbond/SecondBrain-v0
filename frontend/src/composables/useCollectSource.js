/**
 * 采集来源状态（手动 / 剪贴板 / 浏览器扩展深链）。
 *
 * 从 CollectSection.vue 抽出：主壳已经接近 500 行棘轮，
 * 而"来源"这套逻辑（深链消费 + 剪贴板结果 + 回填）与采集动作本身正交。
 */
import { ref, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { parseDeepLink } from './useClipboardCapture.js'

/**
 * @param {{rawText: import('vue').Ref<string>, toast?: Function}} deps
 *        rawText：采集框文本 ref（深链/剪贴板结果回填进去）
 */
export function useCollectSource({ rawText, toast }) {
  const route = useRoute()
  const router = useRouter()

  const origin = ref('manual')
  const entries = ref([])
  const skipped = ref([])
  const supported = typeof navigator !== 'undefined' && !!navigator?.clipboard?.readText

  /**
   * 消费扩展深链：/workbench?url=..&title=..&source=ext
   * 只回填采集框，**不自动提交** —— 采集会落盘，必须用户确认。
   */
  function consumeDeepLink() {
    const q = route.query || {}
    if (!q.url) return
    const parsed = parseDeepLink(q)
    if (!parsed.entries.length) return
    origin.value = parsed.origin
    entries.value = parsed.entries
    skipped.value = parsed.rejected || []
    rawText.value = parsed.entries.map((e) => (e.title ? `${e.title} ${e.url}` : e.url)).join('\n')
    // 清 query，避免刷新重复导入
    const rest = { ...q }
    delete rest.url
    delete rest.title
    delete rest.source
    router.replace({ path: route.path, query: rest })
  }

  /** 剪贴板读取结果（CollectSourceBar 内已解析） */
  function onCaptured(payload) {
    origin.value = payload.origin || 'paste'
    entries.value = payload.entries || []
    skipped.value = payload.skipped || []
    if (payload.entries?.length) {
      rawText.value = payload.entries.map((e) => e.url).join('\n')
    }
    toast?.(
      payload.entries?.length
        ? `从剪贴板读到 ${payload.entries.length} 条链接`
        : '剪贴板里没有链接',
      payload.entries?.length ? 'success' : 'warn'
    )
  }

  /** 批量面板确认：把选中条目写回采集框 */
  function onConfirm(rows) {
    rawText.value = rows.map((r) => (r.title ? `${r.title} ${r.url}` : r.url)).join('\n')
    entries.value = []
    skipped.value = []
  }

  onMounted(consumeDeepLink)

  return {
    origin,
    entries,
    skipped,
    supported,
    consumeDeepLink,
    onCaptured,
    onConfirm
  }
}
