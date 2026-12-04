/**
 * 排版提示词 API（v48）。
 *
 * 单独成文件：`client.js` 已顶到 500 行硬上限。
 */
import { api } from './client'

export const layoutApi = {
  /** 排版提示词列表（内置的「基础排版」在第一位） */
  list: () => api.get('/api/workbench/layout-prompts'),
  /** 新增一条排版提示词 */
  create: (name, body = '') => api.post('/api/workbench/layout-prompts', { name, body }),
  /** 删除一条（内置的不能删） */
  remove: (id) => api.del(`/api/workbench/layout-prompts/${id}`),
  /** v56：保存「自动排版用哪条提示词」到后端配置（0=原始） */
  select: (promptId) => api.post('/api/settings/layout-prompt', { prompt_id: promptId }),
  /** v56：读取当前自动排版提示词（从设置总览带出） */
  selected: async () => (await api.get('/api/settings')).collect?.layout_prompt_id ?? 0,
  /** 对某条素材的原文应用排版 */
  apply: (itemId, promptId = 0, text = '') =>
    api.post('/api/workbench/layout/apply', {
      item_id: itemId,
      prompt_id: promptId,
      text
    })
}
