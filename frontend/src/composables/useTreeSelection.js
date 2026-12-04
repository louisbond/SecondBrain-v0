/**
 * 知识库树的多选状态（v71aa，用户 2026-12-01）。
 *
 * ## 为什么抽出来
 *
 * 用户原话：「a 删除完了，关联的 b/c 没变化。该部分还得加上多选模块」。
 *
 * 多选逻辑塞进 `FileTreeFourLayers.vue` 后该目录超了结构红线额度，
 * 而这块本身是自洽的（一份选中集合 + 全选/清空 + 批量删除），
 * 与渲染无关 —— 抽成纯逻辑模块就能被别处复用（文件管理页要同样的东西）。
 *
 * ## 用 Set 而不是数组
 *
 * `has()` 是 O(1)。树展开后可能有上百个文件，每条都 `Array.includes`
 * 在滑动/全选时会肉眼可见地卡。Set 换成新实例是为了触发 Vue 的响应式
 * （直接 `set.add()` 改原对象，Vue 追踪不到）。
 *
 * @param {import('vue').Ref<Array>} tree vault-tree 的原始树
 * @param {(path: string) => Promise<any>} remove 单条删除（由调用方注入，
 *   这样这里不依赖具体 API，测试也不用打网络）
 * @param {(msg: string, type?: string) => void} toast
 * @param {() => void} onChanged 全部删完后回调（父组件刷新树/图谱）
 */

import { computed, ref } from 'vue'

export function useTreeSelection({ tree, remove, toast, onChanged, confirm: askConfirm }) {
  const multiMode = ref(false)
  const checked = ref(new Set())
  const busy = ref(false)

  /** 树上全部文件（含折叠在目录里的）。全选要能选到看不见的。 */
  const allFiles = computed(() => {
    const out = []
    const walk = (nodes) => {
      for (const n of nodes || []) {
        if (n.kind === 'file') out.push(n)
        else walk(n.children)
      }
    }
    walk(tree.value || [])
    return out
  })

  const count = computed(() => checked.value.size)
  const allChecked = computed(
    () => allFiles.value.length > 0 && allFiles.value.every((f) => checked.value.has(f.path))
  )

  function toggle(path) {
    const next = new Set(checked.value)
    if (next.has(path)) next.delete(path)
    else next.add(path)
    checked.value = next
  }

  function selectAll() {
    checked.value = allChecked.value ? new Set() : new Set(allFiles.value.map((f) => f.path))
  }

  function clear() {
    checked.value = new Set()
  }

  function setMode(on) {
    multiMode.value = on
    if (!on) clear()
  }

  /**
   * 批量删除。
   *
   * **逐条删、单条失败不中断**：用户选了 12 条，其中 1 条被占用删不掉，
   * 不该让另外 11 条也不删。最后汇总报告。
   *
   * 每条都走 cascade 删除 → 后端按层清理 items 与派生物，
   * 所以 A 层素材的 B/C 产物会一起走（用户报的"删了 a，b/c 没变化"）。
   */
  async function removeChecked() {
    const targets = allFiles.value.filter((f) => checked.value.has(f.path))
    if (!targets.length || busy.value) return

    const preview = targets
      .slice(0, 8)
      .map((f) => `· ${String(f.path).split('/').slice(-2).join('/')}`)
      .join('\n')
    const more = targets.length > 8 ? `\n… 还有 ${targets.length - 8} 个` : ''
    const okDel = askConfirm
      ? await askConfirm({
          title: `删除 ${targets.length} 个文件`,
          lines: [
            `删除这 ${targets.length} 个文件？`,
            preview,
            more,
            '',
            '删除 A 层原素材时，它的 B 层成品与引用它的 C 层笔记会一起删掉。',
            '不可恢复。'
          ].filter((x) => x !== ''),
          danger: true
        })
      : true
    if (!okDel) return

    busy.value = true
    let ok = 0
    const fails = []
    try {
      for (const f of targets) {
        try {
          await remove(f.path)
          ok += 1
        } catch (e) {
          fails.push(`${String(f.path).split('/').pop()}：${e?.detail || e?.message || e}`)
        }
      }
      clear()
      if (ok) toast?.(`已删除 ${ok} 个文件`, 'success')
      if (fails.length) {
        toast?.(`${fails.length} 个删除失败：${fails[0]}`, 'error', 6000)
      }
      onChanged?.()
    } finally {
      busy.value = false
    }
  }

  return {
    multiMode,
    checked,
    busy,
    allFiles,
    count,
    allChecked,
    toggle,
    selectAll,
    clear,
    setMode,
    removeChecked
  }
}
