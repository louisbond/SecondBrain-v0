/**
 * 核准卡的多选 + 批量删除（v70 从 ReviewCard.vue 抽出）。
 *
 * 抽出的原因：ReviewCard.vue 到 514 行，超过前端单文件 500 行硬上限
 * （`backend/tests/frontend_structure_test.py`）。
 *
 * ── 为什么需要它（用户 2026-11-22）──
 *   「多选全选在删除时不起作用，只能一个个删减」。
 *
 * 核准卡自己有独立的 `multiMode` / `checked`（与采集区审阅区那套不是一个），
 * 而删除按钮以前固定调 `removeCurrent()` —— 只删当前那一条，勾选纯装饰。
 */
import { computed, ref } from 'vue'
import { askConfirm } from '../../composables/useConfirm'
import { deleteMany, describeDeleteResult } from './bulkDelete'

/**
 * @param {object} deps
 * @param {import('vue').Ref<Array>} deps.fileList 当前列表（用于把勾选 id 映射成条目）
 * @param {import('vue').Ref} deps.current 当前选中条目
 * @param {Function} deps.removeCurrent 删单条的既有实现（useReview 提供）
 * @param {Function} deps.loadQueue 刷新队列
 * @param {import('vue').Ref} deps.toastRef toast 函数
 */
export function useBulkSelect({ fileList, current, removeCurrent, loadQueue, toastRef }) {
  const multiMode = ref(false)
  const checked = ref(new Set())

  function toggleCheck(id) {
    const next = new Set(checked.value)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    checked.value = next
  }

  const allChecked = computed(
    () => fileList.value.length > 0 && fileList.value.every((f) => checked.value.has(f.id))
  )

  function toggleAll() {
    checked.value = allChecked.value ? new Set() : new Set(fileList.value.map((f) => f.id))
  }

  /** 退出多选态时清空勾选（否则残留 id 会让下次批量算错范围）。 */
  function onMultiToggle() {
    if (!multiMode.value) checked.value = new Set()
  }

  /* v71g：模板给解构出的 ref 赋值不回写 .value → 必须走 setter。 */
  function setMultiMode(v) {
    multiMode.value = Boolean(v)
    if (!multiMode.value) checked.value = new Set()
  }

  /** 有没有"按勾选批量"的范围（决定删除按钮的文案与禁用状态）。 */
  const hasSelection = computed(() => multiMode.value && checked.value.size > 0)

  /**
   * 删除：有勾选就批量，否则删当前那一条。
   *
   * 批量前把清单摊开（一次删 20 条只弹"删除选中项？"是不可接受的风险）。
   */
  async function removeSelected() {
    const picked = hasSelection.value ? fileList.value.filter((f) => checked.value.has(f.id)) : []
    if (!picked.length) {
      await removeCurrent()
      checked.value = new Set()
      return
    }

    const lines = [`删除这 ${picked.length} 条素材？`]
    for (const it of picked.slice(0, 20)) lines.push(`· ${it.title || `#${it.id}`}`)
    if (picked.length > 20) lines.push(`… 还有 ${picked.length - 20} 条`)
    lines.push('', '原文（A 层）与 B/C 层成品会一并删除，不可恢复。')
    if (
      !(await askConfirm({
        title: '删除素材',
        lines: String(lines.join('\n')).split('\n'),
        danger: true
      }))
    )
      return

    const res = await deleteMany(picked)
    const msg = describeDeleteResult(res)
    toastRef.value?.(msg.text, msg.type)
    checked.value = new Set()
    current.value = null
    await loadQueue()
  }

  return {
    multiMode,
    setMultiMode,
    checked,
    allChecked,
    hasSelection,
    toggleCheck,
    toggleAll,
    onMultiToggle,
    removeSelected
  }
}
