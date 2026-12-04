import { ref } from 'vue'
import { askConfirm } from './useConfirm'
import { tagsApi } from '../api/taxonomy'

/**
 * 标签的改名 / 删除 / 查看（v64）。
 *
 * 为什么单独成文件：`useReview.js` 已经 479 行，贴到 500 行硬上限
 * （`backend/tests/frontend_structure_test.py` 的 MAX_LINES=500），
 * 而这三件事和「审阅表单」没有关系，只是词表维护动作。
 *
 * 语义（和用户 2026-11-20 的要求一致）：
 *   · 改名 → 所有用到旧名的笔记一起改（后端 /api/tags/rename 已经这么实现）
 *   · 删除 → 真删；有笔记在用会被后端 400 拒绝，提示「只能改名或合并」
 *   · 查看 → 列出该标签下的笔记，点一条跳阅读页
 */
export function useTagAdmin(toast) {
  const busyTag = ref('')
  const peekTag = ref('')
  const peekNotes = ref([])
  const peeking = ref(false)

  async function renameTag(name, onRenamed) {
    const next = window.prompt(`把标签「${name}」改名为：`, name)
    if (next === null) return false
    const dst = String(next).trim()
    if (!dst || dst === name) return false
    busyTag.value = name
    try {
      const r = await tagsApi.rename(name, dst)
      const affected = r?.affected ?? r?.updated ?? 0
      toast?.(affected ? `已改名，${affected} 篇笔记同步更新` : `已改名为「${dst}」`, 'success')
      onRenamed?.(name, dst)
      return true
    } catch (e) {
      toast?.(`改名失败：${e.detail || e.message || e}`, 'error')
      return false
    } finally {
      busyTag.value = ''
    }
  }

  async function deleteTag(name, onDeleted) {
    const ok = askConfirm({
      lines: String(
        `删除标签「${name}」？\n\n只有在没有任何笔记使用它时才能删掉；\n如果有笔记在用，会提示你改用「改名」或「合并」。`
      ).split('\n'),
      danger: true
    })
    if (!ok) return false
    busyTag.value = name
    try {
      await tagsApi.remove(name)
      toast?.(`已删除标签「${name}」`, 'success')
      onDeleted?.(name)
      return true
    } catch (e) {
      toast?.(`删不掉：${e.detail || e.message || e}（有笔记在用时只能改名或合并）`, 'warn')
      return false
    } finally {
      busyTag.value = ''
    }
  }

  async function peekByName(name) {
    if (peekTag.value === name && peekNotes.value.length) {
      peekTag.value = ''
      peekNotes.value = []
      return
    }
    peeking.value = true
    try {
      const r = await tagsApi.notesWithTag(name)
      peekNotes.value = (r?.notes || []).slice(0, 30)
      peekTag.value = name
      if (!peekNotes.value.length) toast?.(`「${name}」下还没有笔记`, 'info')
    } catch (e) {
      toast?.(`查不到：${e.message || e}`, 'error')
    } finally {
      peeking.value = false
    }
  }

  return {
    busyTag,
    peekTag,
    peekNotes,
    peeking,
    renameTag,
    deleteTag,
    peekByName
  }
}
