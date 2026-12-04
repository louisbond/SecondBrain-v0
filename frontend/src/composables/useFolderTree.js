/**
 * 文件夹（= 分区）操作状态（v71ac，2026-12-02）。
 *
 * 为什么抽成 composable：FileTreeFourLayers 有 500 行红线额度，
 * 四个弹窗的状态 + 操作调用塞进组件会直接爆掉。
 *
 * 所有写操作都走 `foldersApi`（磁盘 + partitions 表 + frontmatter 三处同步），
 * 绝不直接调 partitionsApi —— 那条路只改数据库，会造成"树上新、库里旧"。
 */

import { ref } from 'vue'
import { foldersApi } from '../api/taxonomy'

export function useFolderTree({ toast, onChanged, confirm }) {
  /** 当前选中的目录（只高亮联动，不过滤文件列表 —— 用户明确要求） */
  const selectedDir = ref('')
  const busy = ref(false)
  const dialog = ref({ kind: '', path: '', name: '', parent: '', source: 'new', manifest: null })

  /** tree 用闭包捕获，避免 computed 里拿 arguments 这种骚操作。 */
  function dirsOf(tree) {
    const out = []
    const walk = (nodes, depth) => {
      for (const n of nodes || []) {
        if (n.kind !== 'dir') continue
        out.push({
          path: n.path,
          name: n.name,
          depth,
          label: `${'　'.repeat(depth)}${n.label || n.name}`
        })
        walk(n.children, depth + 1)
      }
    }
    walk(tree, 0)
    return out
  }

  function select(path) {
    selectedDir.value = path
  }

  function open(kind, node = {}) {
    dialog.value = {
      kind,
      path: node.path || '',
      name: node.name || '',
      parent: kind === 'create' ? selectedDir.value || '03_Notes' : '',
      source: 'new',
      manifest: null
    }
  }

  function close() {
    dialog.value = { kind: '', path: '', name: '', parent: '', source: 'new', manifest: null }
  }

  async function run(fn, successMsg) {
    busy.value = true
    try {
      const res = await fn()
      toast?.(successMsg, 'ok')
      close()
      onChanged?.()
      return res
    } catch (e) {
      toast?.(`操作失败：${e?.detail || e?.message || e}`, 'error')
      return null
    } finally {
      busy.value = false
    }
  }

  function createFolder() {
    const d = dialog.value
    return run(
      () => foldersApi.create(d.name, d.parent || '03_Notes', d.source),
      `已创建文件夹「${d.name}」`
    )
  }

  function renameFolder() {
    const d = dialog.value
    return run(() => foldersApi.rename(d.path, d.name), `已改名为「${d.name}」`)
  }

  function moveFolder() {
    const d = dialog.value
    return run(() => foldersApi.move(d.path, d.parent), '已移动文件夹')
  }

  async function deleteFolder() {
    const d = dialog.value
    if (!d.manifest) {
      // 先拉清单让用户确认（删除必须清单先算后删）
      try {
        d.manifest = await foldersApi.manifest(d.path)
      } catch (e) {
        toast?.(`读清单失败：${e?.detail || e?.message || e}`, 'error')
      }
      return
    }
    const ok = await confirm?.(
      `删除「${d.path}」及其 ${d.manifest.file_count} 个文件、${d.manifest.inbound_refs.length} 处引用？此操作不可撤销。`
    )
    if (!ok) return
    return run(() => foldersApi.remove(d.path, d.manifest.digest), '已删除文件夹')
  }

  return {
    selectedDir,
    busy,
    dialog,
    dirsOf,
    select,
    open,
    close,
    createFolder,
    renameFolder,
    moveFolder,
    deleteFolder
  }
}
