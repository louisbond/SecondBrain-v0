/**
 * v70 新增的两组设置接口（从 api/client.js 拆出）。
 *
 * 拆分原因：`api/client.js` 到 524 行，超过前端单文件 500 行硬上限
 * （`backend/tests/frontend_structure_test.py` 棘轮）。
 * 这两组都是这一轮新加的、彼此相关（都属"采集前置配置"），
 * 单独成文件比继续往 client.js 里塞更清楚。
 */
import { api } from './client'

/**
 * 「启用 NVIDIA GPU 加速」（v70）。
 *
 * `get()` 返回的不只是开关值，还有**真实生效的设备**：
 * 用户勾了但 CUDA 起不来时 `active` 仍是 'cpu' + `gpu_error` 有值，
 * 界面据此显示"已勾选但降级"，而不是假装在加速。
 */
export const asrGpuApi = {
  get: () => api.get('/api/settings/asr-gpu'),
  set: (enabled) => api.post('/api/settings/asr-gpu', { enabled: Boolean(enabled) })
}

/**
 * 各平台登录态 Cookie（v70）。
 *
 * 为什么要有：B 站匿名请求拿不到字幕列表（`subtitle.subtitles` 恒为空），
 * 所以配了 Cookie 才能走"读字幕"这条快路，否则只能语音转写。
 *
 * scanXxx 三个方法是"扫码登录"的协议（v70 第二版，照 video-to-note）：
 *   scanStart（后端起独立浏览器窗口显示平台登录页）
 *   → scanStatus 轮询（1.5s，拿到 cookie 后后端已顺手存好）
 *   → scanCancel（用户取消时关窗）
 */
export const cookiesApi = {
  list: () => api.get('/api/settings/cookies'),
  save: (platform, cookie) => api.put('/api/settings/cookies', { platform, cookie }),
  clear: (platform) => api.del(`/api/settings/cookies/${platform}`),
  // 扫码登录（v70 第二版，照 video-to-note）：
  // 后端起一个独立浏览器窗口显示平台登录页，用户扫码后 CDP 直接取回 cookie。
  // 前端只负责开窗 + 轮询结果，拿到的 cookie 后端已顺手存好。
  scanStart: (platform, force = false) =>
    api.post('/api/settings/cookies/scan/start', { platform, force }),
  scanStatus: () => api.get('/api/settings/cookies/scan/status'),
  scanCancel: () => api.post('/api/settings/cookies/scan/cancel')
}
