/** 统计看板 API（独立成文件：client.js 已到 500 行棘轮上限）。 */
import { api } from './client'

export const statsApi = {
  // days 越界由后端夹到 [1,90]，前端不重复校验
  overview: (days = 7) => api.get(`/api/stats/overview?days=${days}`),

  // v45：A/B/C/D 四层的入库 MD 内容情况 + 四模块状态
  layers: () => api.get('/api/stats/layers'),

  // v45：D 层（系统日志）按需导出成一份 MD 报表
  exportDLayer: () => api.post('/api/stats/layers/d/export', {}),

  // v47：看板图表数据（漏斗 / 平台 / 分区 / 四层占比 / AI 参与率 / 周序列）
  charts: (days = 7) => api.get(`/api/stats/charts?days=${days}`)
}
