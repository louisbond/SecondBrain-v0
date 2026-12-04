/**
 * 运行日志 API（v58）。
 *
 * 单独成文件：`client.js` 已顶到 500 行硬上限（`frontend_structure_test.py`）。
 */
import { api } from './client'

export const logsApi = {
  /** 当前进程实际在写的日志文件与大小 */
  info: () => api.get('/api/settings/log-path'),
  /** 在资源管理器里打开日志所在目录 */
  openDir: () => api.post('/api/settings/open-log-dir'),
  /**
   * v60：在资源管理器里打开笔记库的某一层目录。
   * layer ∈ inbox / processed / notes / reports / logs / assets / archive / vault
   */
  openVaultDir: (layer) => api.post('/api/settings/open-vault-dir', { layer })
}
