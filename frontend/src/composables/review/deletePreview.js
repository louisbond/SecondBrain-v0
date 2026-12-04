/**
 * 素材删除前的派生物预览（v70 从 useWorkbenchReview.js 抽出）。
 *
 * 抽出的原因：v70 加完轮询后 useWorkbenchReview.js 到 530 行，
 * 超过前端单文件 500 行硬上限（`backend/tests/frontend_structure_test.py`）。
 *
 * 语义（v65 用户定的，不要改）：
 *   A→B/C 是 1:1 单向关系 —— 删 A 素材要连带删成品，
 *   且删除前必须**把清单摊开**让用户看到自己将失去哪些文件。
 */
import { itemsApi } from '../../api/client'

/**
 * 拼出删除确认文案。
 *
 * 预览接口失败时返回普通确认文案，不影响删除本身（宁可少一句提示，
 * 也不能因为预览挂了让用户删不掉）。
 *
 * @returns {Promise<string>} 直接喂给 window.confirm 的多行文本
 */
export async function buildDeleteConfirmText(it) {
  let rel = null
  try {
    rel = (await itemsApi.related(it.id)).related
  } catch {
    // 预览失败就只做普通确认，不影响删除本身
  }
  const lines = [`删除「${it.title || it.id}」？`]
  if (rel) {
    const gone = []
    if (rel.inbox && rel.inbox.exists) gone.push('A 层原文 1 个')
    if (rel.audio && rel.audio.exists) {
      gone.push(rel.audio.shared ? '归档音频（与其它条目共用，文件保留）' : '归档音频 1 个')
    }
    if (rel.processed?.length) gone.push(`B 层成品 ${rel.processed.length} 个`)
    if (rel.citations?.length) gone.push(`引用它的 C 层笔记 ${rel.citations.length} 个`)
    if (gone.length) lines.push('', '会一起删掉：' + gone.join('、'))
    if (rel.citations?.length) {
      lines.push('', ...rel.citations.map((c) => `· C 层：${c.title || c.path}`))
    }
  }
  lines.push('', '删了不可恢复（B/C 层删掉不影响 A 层原素材，反向也一样）。')
  return lines.join('\n')
}

/**
 * 批量删除的确认文案（v70）。
 *
 * 用户报「多选全选在删除时不起作用」。修成批量后必须让用户**看清范围** ——
 * 一次删 20 条而只弹一句「删除选中项？」是不可接受的风险。
 *
 * 所以：逐条列出文件名；≤20 条时全列，更多时列前 20 条 + 省略提示。
 * 不逐条查 related（那是 N 次网络往返，批量删除时太慢），改为提示
 * "连带删除 B/C 层成品"，让用户知道清单已在后端展开。
 *
 * @param {Array<{id:number,title?:string}>} items
 * @returns {Promise<string>}
 */
export async function buildBatchDeleteConfirmText(items) {
  const list = items || []
  const MAX_LIST = 20
  const lines = [`删除这 ${list.length} 条素材？`]
  for (const it of list.slice(0, MAX_LIST)) {
    lines.push(`· ${it.title || `#${it.id}`}`)
  }
  if (list.length > MAX_LIST) {
    lines.push(`… 还有 ${list.length - MAX_LIST} 条`)
  }
  lines.push(
    '',
    '每条的 B 层成品与引用它的 C 层笔记会一并删除（A→B/C 是 1:1 单向关系）。',
    '删了不可恢复。'
  )
  return lines.join('\n')
}
