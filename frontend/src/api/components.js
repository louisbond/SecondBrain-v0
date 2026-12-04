/**
 * 外部组件 / 本地模型相关 API（v46）。
 *
 * 为什么单独成文件：`client.js` 已经顶到 500 行硬上限，
 * 再往里塞方法就要触发结构测试失败。这里按领域拆出来。
 */
import { api } from './client'

export const componentsApi = {
  /** 组件真实状态（yt-dlp / ffmpeg / 转写模型 / 自定义） */
  list: () => api.get('/api/settings/components'),
  /** 给内置组件指定自定义可执行路径（传空字符串 = 清除，回到自动探测） */
  setPath: (key, path) => api.post('/api/settings/components/path', { key, path }),
  /** 添加自定义组件 */
  addCustom: (name, path, desc = '') =>
    api.post('/api/settings/components/custom', { name, path, desc }),
  /** 移除自定义组件 */
  removeCustom: (key) => api.post('/api/settings/components/custom/remove', { key, path: '' }),
  /** 切换嵌入模型（v69i）。后端会清空旧向量 —— 维度不同的向量混用算出的相似度是垃圾。 */
  setEmbeddingModel: (model) => api.post('/api/settings/embedding/model', { model }),

  // ---- 多版本共存（v69j）----
  /** 某组件的可选版本（带 installed / active 标记） */
  versions: (key) => api.get(`/api/settings/components/versions?key=${encodeURIComponent(key)}`),
  /** 下载安装某版本（后台线程，立刻返回；进度查 download） */
  installVersion: (key, version) =>
    api.post('/api/settings/components/version/install', { key, version, switch: true }),
  /** 停止下载（半成品文件会被删掉） */
  cancelVersion: (key) => api.post('/api/settings/components/version/cancel', { key, path: '' }),
  /** 当前下载进度；没有下载时 download 为 null */
  downloadProgress: (key) =>
    api.get(`/api/settings/components/download?key=${encodeURIComponent(key)}`),
  /** 把某个已装版本设为生效版本 */
  activateVersion: (key, version) =>
    api.post('/api/settings/components/version/activate', { key, version, switch: true })
}

export const ollamaApi = {
  /** 本地模型全量状态：服务 / 版本 / 已装模型 / 错误 */
  status: () => api.get('/api/settings/ollama/status'),
  /** 拉取模型（后台任务，返回 task） */
  pull: (name) => api.post('/api/settings/ollama/pull', { name }),
  /** 查询拉取进度 */
  pullStatus: (id) => api.get(`/api/settings/ollama/pull/${id}`),
  /** 开/关「缺少本地模型时自动拉起」 */
  setAutoStart: (enabled) => api.post('/api/settings/auto-start-ollama', { enabled })
}

export const asrApi = {
  /** 下载一档转写模型（后台任务） */
  download: (modelId) => api.post('/api/settings/asr-model/download', { model_id: modelId }),
  /** 下载进度 */
  downloadStatus: (id) => api.get(`/api/settings/asr-model/download/${id}`),
  /** 接入本地已有模型目录（不下载） */
  useLocal: (path, modelId = '') =>
    api.post('/api/settings/asr-model/local', { path, model_id: modelId })
}
