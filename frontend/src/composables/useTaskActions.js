/**
 * 单条任务的重试 / 删除（v71）。
 *
 * ## 为什么需要单独一个「重试」
 *
 * 用户实测：一条语音转写卡了 3.5 小时，界面上**没有任何可点的出口**。
 * 查代码发现原因有两层：
 *
 * 1. 状态页的「重试」按钮写的是 `v-if="item.state === 'fail'"` ——
 *    卡在跑的任务是 `state='run'`，按钮根本不出现。
 * 2. 就算手动调 `POST /api/items/{id}/retry` 也没用：后端只接受
 *    `extract_failed / ai_failed / pending_review / extracted …`，
 *    对 `extracting` 直接 400「当前状态 extracting 不可重试」。
 *    所以"卡住的转写"在后端**没有一条能重跑的路**。
 *
 * ## 所以前端把两件事串起来
 *
 *   `jobs/terminate`（把条目推进失败态 + 取消 job）
 *     → `items/retry`（按失败态重新入队）
 *
 * 这两步都是已有接口，语义也正好接得上：terminate 把 `extracting`
 * 变成 `extract_failed`（见 `core/termination.py`），而 `retry` 对
 * `extract_failed` 就是重跑抓取（含转写）。不改后端就能给用户出口。
 *
 * ## 已知限制（已报给后端）
 *
 * `terminate` 只能改库里的状态，**杀不掉已经在跑的 Python 线程**
 * （后端 `reclaim` 正在修）。所以重试后旧线程可能还在写。
 * 界面上的表现是"重试了但进度又跳回旧值"——这不是这里能解决的，
 * 不在此处假装解决（比如假装成功、把按钮变成转圈十分钟）。
 */
import { itemsApi, jobsApi } from '../api/client'

/** 还在跑、需要先停才能重试/删除的状态。与后端 TERMINATE_TARGETS 的键一致。 */
export const RUNNING_STATES = new Set([
  'queued',
  'extracting',
  'extracted',
  'raw_ready',
  'ready_to_parse',
  'ai_processing',
  'pending_review'
])

/**
 * 先停掉这条上的 job（失败不阻塞后续动作）。
 *
 * 不阻塞是刻意的：job 可能刚好自己结束了，那时 terminate 会返回
 * 「这条已经结束了，终止不了」——那是**成功**的前置条件，不该报错给用户。
 *
 * @param {number} itemId
 */
async function stopJobs(itemId) {
  try {
    await jobsApi.terminate(itemId)
    return true
  } catch {
    return false
  }
}

/**
 * 重试一条素材。
 *
 * @param {object} item 需要 `id` 与 `status`
 * @returns {Promise<{ok: boolean, message: string}>}
 */
export async function retryItem(item) {
  if (!item?.id) return { ok: false, message: '没有可重试的条目' }
  const stuck = RUNNING_STATES.has(String(item.status || ''))
  if (stuck) {
    // 跑着的任务直接 end 掉再重排；否则后端会 400
    await stopJobs(item.id)
  }
  try {
    await itemsApi.retry(item.id)
    return {
      ok: true,
      message: stuck ? '已停止当前这次并重新排队' : '已重新排队'
    }
  } catch (e) {
    return { ok: false, message: String(e?.message || e) }
  }
}

/**
 * 删除一条素材（含原文/音频/成品，进回收站）。
 *
 * @param {object} item
 * @returns {Promise<{ok: boolean, message: string}>}
 */
export async function deleteItem(item) {
  if (!item?.id) return { ok: false, message: '没有可删除的条目' }
  if (RUNNING_STATES.has(String(item.status || ''))) {
    // 正在写的 worker 会在文件删掉后继续写 → 先停再删
    await stopJobs(item.id)
  }
  try {
    const r = await itemsApi.del(item.id)
    const extra = r?.deleted_notes?.length ? `，连带删除 ${r.deleted_notes.length} 个成品` : ''
    const back = r?.recoverable ? '（已放入回收站，30 天内可恢复）' : ''
    return { ok: true, message: `已删除${extra}${back}` }
  } catch (e) {
    return { ok: false, message: String(e?.message || e) }
  }
}
