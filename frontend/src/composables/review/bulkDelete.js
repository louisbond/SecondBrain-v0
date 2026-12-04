/**
 * 批量删除素材（v70 从 useWorkbenchReview.js 抽出）。
 *
 * 抽出的原因：v70 加完"多选真的能批量删"后那个文件到 533 行，
 * 超过前端单文件 500 行硬上限（`backend/tests/frontend_structure_test.py`）。
 *
 * ── 为什么要这个模块（用户 2026-11-22 报的问题）──
 * 原话：「多选全选在删除时不起作用，只能一个个删减」。
 *
 * 根因：`removeCurrent` 只删 `current`，完全没看 `checked` ——
 * 多选态下用户勾了想删的几条、点「🗑 删除」，删的却是当前选中的那一条，
 * 勾选成了纯装饰。
 *
 * 语义要点：
 *   · 逐条调接口（后端 `DELETE /api/items/{id}` 是一条一个事务），
 *     单条失败不影响其它 —— 批量操作里"全成功或全失败"不现实；
 *   · 失败清单要回给用户（否则用户以为全删了，实际漏了几条）；
 *   · 删完必须清空 `checked` 并让列表/文件树刷新。
 */
import { itemsApi } from '../../api/client'
import { askConfirm } from '../../composables/useConfirm'
import { emitDataChanged } from '../dataSync'
import { buildDeleteConfirmText, buildBatchDeleteConfirmText } from './deletePreview'

/**
 * 弹确认框（单条走详细清单，多条走批量清单）。
 *
 * 单条时会查 `GET /{id}/related` 把 A 层原文 / 音频 / B 层成品 / 引用它的
 * C 层笔记都列出来；批量时不查（N 次网络往返太慢），改用一句统一提示。
 *
 * @param {Array<{id:number,title?:string}>} targets
 * @returns {Promise<boolean>} 用户是否确认
 */
export async function askDeleteConfirm(targets) {
  const text =
    targets.length === 1
      ? await buildDeleteConfirmText(targets[0])
      : await buildBatchDeleteConfirmText(targets)
  const single = targets.length === 1
  return askConfirm({
    title: single ? '删除这条素材' : `删除 ${targets.length} 条素材`,
    lines: String(text)
      .split('\n')
      .filter((l) => l.trim()),
    danger: true
  })
}

/**
 * 批量删除。
 *
 * @param {Array<{id:number,title?:string}>} targets
 * @returns {Promise<{ok:number, failed:Array<{id:number,title:string,error:string}>,
 *                    deletedNotes:number}>}
 */
export async function deleteMany(targets) {
  let ok = 0
  let deletedNotes = 0
  const failed = []
  for (const it of targets || []) {
    try {
      const r = await itemsApi.del(it.id)
      ok += 1
      deletedNotes += r?.deleted_notes?.length || 0
    } catch (e) {
      failed.push({
        id: it.id,
        title: it.title || `#${it.id}`,
        error: String(e?.message || e)
      })
    }
  }
  // v70h：删成功后广播 —— 任务栏 / 任务列表 / 看板都要同步掉。
  // 不加这句的话，在审阅区删完，任务栏数字还挂着（用户说的"假删除"）。
  if (ok > 0) emitDataChanged('review')
  return { ok, failed, deletedNotes }
}

/**
 * 把删除结果翻译成一句 toast。
 *
 * 分三种情况：全成功 / 部分失败 / 全失败 —— 部分失败时**必须点名**
 * 前两条失败原因，否则用户只知道"有几条没删掉"却不知道是哪几条、为什么。
 *
 * @returns {{ text: string, type: 'success'|'warn' }}
 */
export function describeDeleteResult({ ok, failed, deletedNotes }) {
  const tail = deletedNotes ? `，连带删除 ${deletedNotes} 个成品` : ''
  if (!failed.length) {
    return { text: `已删除 ${ok} 条${tail}`, type: 'success' }
  }
  const names = failed
    .slice(0, 2)
    .map((f) => `${f.title}（${f.error}）`)
    .join('；')
  const more = failed.length > 2 ? ` 等 ${failed.length} 条` : ''
  if (!ok) {
    return { text: `删除失败：${names}${more}`, type: 'warn' }
  }
  return { text: `已删除 ${ok} 条${tail}；失败 ${failed.length} 条：${names}${more}`, type: 'warn' }
}
