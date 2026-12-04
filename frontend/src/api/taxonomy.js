/**
 * 分类与模板接口：标签词表 / 分区树 / 创作模板。
 *
 * 从 `client.js` 拆出（那个文件已到 500 行棘轮上限）。
 * 这三组接口的共同点：都是「用户维护的分类体系」，都不涉及采集与 AI 链路，
 * 所以放在一起；采集/AI/笔记的接口仍留在 client.js。
 */
import { api } from './client'

export const tagsApi = {
  vocabulary: () => api.get('/api/tags'),
  // v71ad：编辑器「添加标签」候选（只读词表；空 query 给高频标签）
  suggest: (q = '', limit = 10) =>
    api.get(`/api/tags/suggest?q=${encodeURIComponent(q)}&limit=${limit}`),
  notesWithTag: (name) => api.get(`/api/tags/${encodeURIComponent(name)}/notes`),
  merge: (src, dst) => api.post('/api/tags/merge', { src, dst }),
  mergePartition: (src, dst) => api.post('/api/tags/merge-partition', { src, dst }),
  rename: (src, dst) => api.post('/api/tags/rename', { src, dst }),
  deactivate: (name) => api.post('/api/tags/deactivate', { name }),
  // v61：真删除。有笔记在用 → 后端 400，前端提示「只能改名或合并」
  remove: (name) => api.del(`/api/tags/${encodeURIComponent(name)}`),
  add: (name) => api.post('/api/tags', { name }),
  addPartition: (name) => api.post('/api/tags/partitions', { name }),
  seed: () => api.post('/api/tags/seed')
}

/**
 * 文件夹（= 分区）。v71ac：目录写操作必须走这一组接口，
 * 它同时改磁盘、partitions 表与笔记 frontmatter —— 旧的 partitionsApi
 * 只改数据库，直接调用会造成"树上新、库里旧"的分裂。
 */
export const foldersApi = {
  manifest: (path) => api.get(`/api/folders/manifest?path=${encodeURIComponent(path)}`),
  create: (name, parent = '03_Notes', source = 'new') =>
    api.post('/api/folders', { name, parent, source }),
  rename: (path, name) => api.put(`/api/folders/rename?path=${encodeURIComponent(path)}`, { name }),
  move: (path, parent) => api.put(`/api/folders/move?path=${encodeURIComponent(path)}`, { parent }),
  remove: (path, digest) => api.delBody(`/api/folders?path=${encodeURIComponent(path)}`, { digest })
}

export const noteTemplatesApi = {
  list: () => api.get('/api/note-templates'),
  create: (payload) => api.post('/api/note-templates', payload),
  update: (id, payload) => api.put(`/api/note-templates/${id}`, payload),
  remove: (id) => api.del(`/api/note-templates/${id}`),
  restoreDefaults: () => api.post('/api/note-templates/restore-defaults')
}

/**
 * 分区树。
 *
 * v71ar 修正：`list()` 与 `tree()` 自 v44 起返回**完全相同的形状**
 * `{partitions, tree}`。曾经 tree() 只返回 `{tree}`，前端把整个对象当数组，
 * 导致原创区无法入库 —— 这个坑已在后端路由注释里留档。
 * 两个端点都保留只是为了兼容历史调用方，取 `r.tree` 即可。
 */
export const partitionsApi = {
  list: () => api.get('/api/partitions'),
  tree: () => api.get('/api/partitions/tree'),
  create: (name, parentId = null) => api.post('/api/partitions', { name, parent_id: parentId }),
  update: (id, payload) => api.put(`/api/partitions/${id}`, payload),
  remove: (id) => api.del(`/api/partitions/${id}`),
  subtree: (id) => api.get(`/api/partitions/${id}/subtree`),
  seedFromVault: () => api.post('/api/partitions/seed-from-vault')
}

/**
 * 未归类的笔记：没被归到任何分区下、且未归档。
 *
 * 任务栏右侧的「未归类 · 库中 N 条」入口用它 —— 点开列出这些笔记，
 * 点一条直接进阅读页。
 */
export const uncategorizedApi = {
  list: (limit = 50) => api.get(`/api/notes/uncategorized?limit=${limit}`)
}
