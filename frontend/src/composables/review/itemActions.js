/**
 * 加工区的条目级动作（v70 从 useReview.js 抽出）。
 *
 * 抽出的原因：v70 收紧核准准入后 useReview.js 到 517 行，超过前端
 * 单文件 500 行硬上限（`backend/tests/frontend_structure_test.py`）。
 *
 * 这里放三个"对当前条目整体做点什么"的动作，它们只依赖注入进来的
 * ref，不关心表单与解析：
 *   · saveTitleNow —— 标题失焦即存（后端 rename_inbox 同步改文件名）
 *   · removeCurrent —— 删除条目（含源文件）
 *   · onItemUpdated —— 别的页面改名后同步本页缓存
 */
import { itemsApi } from '../../api/client'
import { askConfirm } from '../../composables/useConfirm'

export function createItemActions({ toast, current, form, loadQueue }) {
  /**
   * 别的页面改了标题（采集区行内改名）→ 同步这里的缓存。
   * 只更新 title / form.title，**不重拉整条**——否则用户正在写的手稿会被清空。
   */
  function onItemUpdated(ev) {
    const { id, title } = ev?.detail || {}
    if (!id) return
    const curId = current.value?.item?.id || current.value?.id
    if (curId === id) {
      if (current.value?.item) current.value.item.title = title
      form.value.title = title
    }
    loadQueue()
  }

  /** 标题框失焦即保存：改 DB title，后端 rename_inbox 会同步重命名 A 层 md。 */
  async function saveTitleNow() {
    const t = String(form.value?.title || '').trim()
    const id = current.value?.item?.id
    const old = String(current.value?.item?.title || '').trim()
    if (!id || !t || t === old) return
    try {
      const r = await itemsApi.patch(id, { title: t })
      current.value.item.title = t
      // v70：未审阅通过的条目还在缓存区，改名只改缓存文件（不会顺手入库）。
      // 后端 rename_inbox 已按 is_staged 分流，这里照旧写回路径。
      if (r?.renamed_to) current.value.item.inbox_path = r.renamed_to
      toast('标题已保存，文件名同步更新', 'success')
    } catch (e) {
      toast('改名失败：' + (e.message || e), 'error')
    }
  }

  /** 删除当前条目（含源文件），删完自动选队列里的下一条。 */
  async function removeCurrent() {
    const id = current.value?.item?.id || current.value?.id
    if (!id) return
    const name = current.value?.item?.title || current.value?.title || `#${id}`
    // v70t：改用统一样式的 askConfirm（原来用 window.confirm，
    // 在深色 WebView2 里很突兀，而且显示不了多行清单）。
    // 注意这里不能裸写 `confirm` —— 本文件有同名局部函数（核准提交）。
    const okGo = await askConfirm({
      title: '删除素材',
      lines: [`删除「${name}」？`, '原文文件会一并删掉，不可恢复。'],
      danger: true
    })
    if (!okGo) return
    try {
      await itemsApi.del(id)
      toast('已删除', 'success')
      current.value = null
      await loadQueue()
    } catch (e) {
      toast('删除失败：' + (e.message || e), 'error')
    }
  }

  return { onItemUpdated, saveTitleNow, removeCurrent }
}
