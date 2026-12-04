/**
 * 归档建议（v63）：按钮手动触发。
 *
 * 用户 2026-11-20 要求「建议模块改为按钮手动触发」：打开核准页不再自动跑
 * 本地模型，只有点了「✦ 生成建议」才入队。后端 `POST /api/review/{id}/suggest`
 * 往任务队列塞一个 `suggest` job（本地 ollama，不消耗外接 API 额度），
 * 跑完把结果写进 `ai_suggestions`，这里每 10 秒刷一次详情等它出现。
 * v71ar：本地模型实测 90–160 秒，轮询窗口放宽到 180 秒。
 *
 * 从 `useReview.js` 拆出来的原因：那个文件已经顶到前端 500 行上限
 * （`backend/tests/frontend_structure_test.py`），塞不下这段轮询逻辑。
 */
import { ref } from 'vue'
import { reviewApi } from '../../api/client'

// v58：v74 改成关键词秒出后，10 秒轮询太钝 —— 用户点完要等一轮
// 才看到建议，以为"没作用"。改 2 秒，总窗口 60 秒足够覆盖入队延迟。
const POLL_MS = 2000
const MAX_TRIES = 30

/** 详情里任何一类建议出现，就认为这次生成成功。 */
export function hasSuggestions(d) {
  if (!d) return false
  return Boolean(
    (d.suggested_tags || []).length ||
    (d.pending_tags || []).length ||
    (d.suggested_partitions || []).length ||
    (d.pending_partitions || []).length ||
    (d.keywords || []).length
  )
}

export function createSuggest({ current, toast }) {
  const suggestLoading = ref(false)
  let timer = null

  function clearTimer() {
    if (timer) {
      clearInterval(timer)
      timer = null
    }
  }

  function stop() {
    clearTimer()
    // 切条 / 关自动开关时立刻解锁，避免按钮一直转
    suggestLoading.value = false
  }

  async function requestSuggest({ quiet = false } = {}) {
    const id = current.value?.item?.id
    if (!id || suggestLoading.value) return
    // v71ar：pipeline 的 40 字门槛前置，别让用户白等 180 秒
    if (String(current.value?.item?.raw_text || '').trim().length < 40) {
      if (!quiet) toast('正文不足 40 字，不生成建议', 'warn')
      return
    }
    suggestLoading.value = true
    try {
      const r = await reviewApi.suggest(id)
      // v58：v74 起建议走关键词路径（jieba + 词表），毫秒级秒出，
      // 不再调本地模型 —— 旧文案"1-3分钟看任务条"会让人干等进度条。
      if (!quiet) toast(r?.message || '正在生成建议，通常几秒内出现在下方标签/分区行', 'info')
    } catch (e) {
      toast('生成建议失败：' + (e?.message || e), 'error')
      suggestLoading.value = false
      return
    }
    // 只清旧轮询，不解锁：loading 要覆盖到建议真正出现/超时
    clearTimer()
    let tries = 0
    timer = setInterval(async () => {
      tries += 1
      try {
        const data = await reviewApi.get(id)
        // 只换建议与摘要，**不动 form**：用户可能正在写手稿
        if (current.value?.item?.id === id) current.value = data
        if (hasSuggestions(data)) {
          stop()
          toast('建议已生成，点虚线标签即可采纳', 'success')
          return
        }
      } catch {
        /* 刷新失败不打断轮询 */
      }
      if (tries >= MAX_TRIES) {
        stop()
        toast('建议迟迟没出现，点顶部「刷新」重试一次；仍不行去任务条看 suggest 任务', 'warn')
      }
    }, POLL_MS)
  }

  return { suggestLoading, requestSuggest, stopSuggestTimer: stop }
}
