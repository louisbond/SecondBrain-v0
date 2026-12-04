/**
 * API 客户端。
 *
 * 统一处理 JSON、错误提示、LAN token。
 */

const BASE = ''

// 手机/别的电脑第一次访问时，用设置页复制出来的「带 token 链接」打开：
//   http://192.168.0.2:7688/?token=xxxx
// 静态页壳不需要 token，但后续每个 /api 请求都要。这里把 token 从地址栏
// 收进 localStorage，之后所有请求都带 x-sb-token；同时立刻从地址栏抹掉，
// 免得它留在浏览历史、截图或"分享此页"里。
const query = new URLSearchParams(window.location.search)
const urlToken = query.get('token') || ''
let lanToken = urlToken || localStorage.getItem('sb_token') || getCookieToken()

export function setToken(token) {
  lanToken = token || ''
  if (token) {
    localStorage.setItem('sb_token', token)
    // cookie 是给「localStorage 被清/微信内置浏览器换了存储分区」兜底的：
    // 后端也认这个 cookie，刷新后不用再拿一次链接。
    document.cookie = `sb_token=${encodeURIComponent(token)}; path=/; max-age=31536000; SameSite=Lax`
  } else {
    localStorage.removeItem('sb_token')
    document.cookie = 'sb_token=; path=/; max-age=0; SameSite=Lax'
  }
}

function getCookieToken() {
  const hit = document.cookie.split('; ').find((part) => part.startsWith('sb_token='))
  return hit ? decodeURIComponent(hit.slice('sb_token='.length)) : ''
}

if (urlToken) {
  setToken(urlToken)
  query.delete('token')
  const rest = query.toString()
  window.history.replaceState(
    null,
    '',
    window.location.pathname + (rest ? `?${rest}` : '') + window.location.hash
  )
}

export function getToken() {
  return lanToken
}

/**
 * 路径段编码。
 *
 * note_path 形如 `03_Notes/2026-11-01-中文标题.md`，含中文与 `/`。
 * 直接拼进 URL 会让浏览器按非 ASCII 发送请求行而失败，
 * 必须逐段 encodeURIComponent 后再用 `/` 连接。
 */
function encodePath(path) {
  return String(path || '')
    .split('/')
    .map((seg) => encodeURIComponent(seg))
    .join('/')
}

/**
 * 笔记详情页的路由地址。
 *
 * note_path 是**绝对路径**（含盘符 `D:`），盘符里的冒号必须编码，
 * 否则会被当成 URL 的 scheme。所有跳转到阅读页的地方都用这个函数，
 * 免得各处自己拼 —— 之前 NoteView 用裸路径、HomeView 用 window.location.href，
 * 两种行为不一致（后者还会整页重载，丢掉 SPA 状态）。
 */
export function noteRoute(path) {
  return `/note/${encodePath(path)}`
}

class ApiError extends Error {
  constructor(message, status, detail) {
    super(typeof message === 'string' ? message : String(message))
    this.status = status
    this.detail = detail
  }
}

/** 把后端错误响应转成人能读的文本。

FastAPI 的 422 校验错误返回 detail 是**数组**：
  {detail: [{loc: ['body','entries',0,'url'], msg: 'Field required', type: 'value_error.missing'}]}
直接 String(数组) 会得到 "[object Object]"——用户完全看不懂。
 */
function readableError(data, status) {
  const fallback = `HTTP ${status}`
  if (!data || typeof data !== 'object') {
    return typeof data === 'string' && data ? data : fallback
  }
  const detail = data.detail
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail)) {
    const parts = detail.map((d) => {
      if (!d || typeof d !== 'object') return String(d)
      const loc = Array.isArray(d.loc) ? d.loc.filter((x) => x !== 'body').join('.') : ''
      const msg = d.msg || '校验失败'
      return loc ? `${loc}：${msg}` : msg
    })
    if (parts.length) return parts.join('；')
  }
  if (detail && typeof detail === 'object') {
    if (typeof detail.message === 'string') return detail.message
    try {
      return JSON.stringify(detail)
    } catch {
      /* 忽略 */
    }
  }
  return fallback
}

/**
 * 默认请求超时（毫秒）。
 *
 * v39：以前 fetch **没有任何超时** —— 后端卡住（AI 生成、ASR、索引重建）
 * 时界面就一直转圈，用户既看不到提示也等不到结果，只能强刷。
 * 成熟软件的每个网络调用都必须有上限：
 *   · 普通读接口 30s 足够
 *   · 长任务（模板化解析 / 备份 / 索引）单独放宽
 */
const DEFAULT_TIMEOUT_MS = 30000

/**
 * 读接口超时。
 *
 * 实测所有 GET 都在毫秒级（最慢的 /api/settings 约 0.6s），10s 已经极宽松。
 * 缩短它的唯一目的是配合下面的自动重试：程序重启后 WebView 会复用旧 TCP
 * 连接，首屏那几个 GET 会一直挂到超时 —— 30s 等一轮用户直接以为坏了。
 */
const GET_TIMEOUT_MS = 10000

/** 重试前等待，让旧连接彻底断开（逐次退避，累计约 3.1s）。 */
const RETRY_DELAYS_MS = [300, 800, 2000]

async function request(path, options = {}) {
  const explicit = Number(options.timeout) > 0
  const method = String(options.method || 'GET').toUpperCase()
  const isGet = method === 'GET'
  const timeout = explicit ? Number(options.timeout) : isGet ? GET_TIMEOUT_MS : DEFAULT_TIMEOUT_MS
  // 只重试「幂等 + 用默认超时」的 GET。
  // 两次真实踩坑：
  //   1. 程序重启后 WebView 复用了指向旧进程的 TCP 连接，首个 GET 一直挂到超时；
  //   2. 刚双击启动时后端还在做模块冷加载（实测冷启动 30s+），首屏 GET 直接失败。
  // 写操作绝不重试 —— 会重复入库。
  // 重试的判定是 status === 0（网络层失败），4xx/5xx 是业务结果，不重试。
  const retriable = isGet && !explicit
  const maxAttempts = retriable ? RETRY_DELAYS_MS.length + 1 : 1
  let lastErr = null
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    try {
      return await _request(path, options, timeout)
    } catch (err) {
      lastErr = err
      const isNetwork = err && err.status === 0
      if (!retriable || !isNetwork || attempt === maxAttempts - 1) throw err
      await new Promise((r) => setTimeout(r, RETRY_DELAYS_MS[attempt]))
    }
  }
  throw lastErr
}

async function _request(path, options, timeout) {
  const headers = {
    ...(options.headers || {})
  }
  if (options.body && !(options.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'
  }
  if (lanToken) headers['x-sb-token'] = lanToken

  // 超时控制：AbortController（浏览器原生，不引依赖）
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)
  const startedAt = Date.now()

  let res
  try {
    res = await fetch(BASE + path, { ...options, headers, signal: controller.signal })
  } catch (err) {
    // 超时和"连不上"要分开说：前者是后端忙/卡，后者是没启动
    if (err && err.name === 'AbortError') {
      // 10s/30s 的普通接口用「分钟」取整会变成「0 分钟」或「1 分钟」，
      // 与实际等待时长不符；不到 1 分钟就按秒说。
      const waited =
        timeout >= 60000
          ? `${Math.round(timeout / 60000)} 分钟`
          : `${Math.round(timeout / 1000)} 秒`
      throw new ApiError(
        `等待超过 ${waited}仍未返回。` +
          '本地模型开启深度思考时 800 字可能需要 10–20 分钟，任务通常仍在后台执行——' +
          '先别重复点击，稍后刷新页面看结果；若长时间无变化，到「设置 → 常规设置 → 网络诊断」看诊断。',
        0,
        String(err)
      )
    }
    throw new ApiError('无法连接后端服务，请确认 SecondBrain 正在运行', 0, String(err))
  } finally {
    clearTimeout(timer)
    if (options.onSlow) {
      const cost = Date.now() - startedAt
      if (cost > timeout * 0.6) options.onSlow(cost)
    }
  }

  // v72b：后端 {code, detail} 原样透传。旧版把 401 写死成一句假话，
  // LAN 关着也说已开启，用户照着排查一路走错。
  const text = await res.text()
  if (res.status === 401 || res.status === 403) {
    let payload
    try {
      payload = JSON.parse(text)
    } catch {
      /* 老后端非 JSON：用状态码兜底 */
    }
    const code = payload?.code || (res.status === 403 ? 'lan_disabled' : 'token_invalid')
    const message =
      payload?.detail ||
      (res.status === 403 ? '局域网访问未开启，或口令尚未生成' : '访问口令不正确')
    window.dispatchEvent(new CustomEvent('sb:auth-required', { detail: { code, message } }))
    throw new ApiError(message, res.status, text)
  }

  let data = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = text
    }
  }

  if (!res.ok) {
    throw new ApiError(readableError(data, res.status), res.status, data)
  }
  return data
}

export const api = {
  get: (path, options) => request(path, { ...(options || {}) }),
  post: (path, body, options) =>
    request(path, {
      ...(options || {}),
      method: 'POST',
      body: body === undefined ? undefined : JSON.stringify(body)
    }),
  put: (path, body, options) =>
    request(path, { ...(options || {}), method: 'PUT', body: JSON.stringify(body) }),
  patch: (path, body, options) =>
    request(path, { ...(options || {}), method: 'PATCH', body: JSON.stringify(body) }),
  del: (path, options) => request(path, { ...(options || {}), method: 'DELETE' }),
  /**
   * 带 body 的 DELETE（v71j）。
   *
   * HTTP 规范里 DELETE 可以带 body（RFC 9110 §9.3.5 没有禁止，
   * 只是说语义未定义 —— 服务端要么用要么忽略）。回收站批量删除
   * 要传一批 id，用 body 比塞进 query 干净：114 个 id 的 URL
   * 会超长（浏览器约 2KB 上限），而 body 没这个限制。
   *
   * 单独一个方法而不是给 `del` 加参数：现有 ~20 处 `api.del(path)`
   * 调用都是无 body 的，加参数会让每个调用点都要想一遍"我要不要传 body"。
   */
  delBody: (path, body, options) =>
    request(path, {
      ...(options || {}),
      method: 'DELETE',
      body: body === undefined ? undefined : JSON.stringify(body)
    })
}

// ---- 具体接口 --------------------------------------------------------

export const healthApi = {
  get: () => api.get('/api/health')
}

export const collectApi = {
  parse: (text) => api.post('/api/collect/parse', { text }),
  /**
   * 提交采集条目。
   *
   * 参数是**整个请求体**，字段与后端 SubmitRequest 一一对应
   * （entries / force_similar）—— 调用方直接透传，不要在这里再包一层。
   *
   * 坑：早先签名是 `submit(entries, forceSimilar)`，
   * 而调用方传了 `{entries: [...]}` → 请求体变成
   * `{entries: {entries: [...]}}` → 后端 422「Input should be a valid list」。
   * 采集区入库因此**从来没成功过**，且前端 catch 到 422 只弹了
   * 一句看不懂的提示。
   */
  submit: (payload) => api.post('/api/collect/submit', payload),
  stats: () => api.get('/api/collect/stats')
}

export const itemsApi = {
  list: (params = {}) => {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') qs.append(k, v)
    })
    return api.get(`/api/items?${qs.toString()}`)
  },
  get: (id) => api.get(`/api/items/${id}`),
  // 按 A 层路径（或裸文件名）回查条目：阅读页「查看原文」用，
  // 替代「拉 500 条列表客户端过滤」的旧做法（分页一深就找不到）。
  byInbox: (path) => api.get(`/api/items/by-inbox?path=${encodeURIComponent(path)}`),
  content: (id) => api.get(`/api/items/${id}/content`),
  manualFill: (id, text, title) => api.post(`/api/items/${id}/manual-fill`, { text, title }),
  // FormData 不能走 api.post（它会 JSON.stringify），直接调 request
  uploadMedia: (id, file) => {
    const fd = new FormData()
    fd.append('file', file)
    return request(`/api/items/${id}/upload-media`, {
      method: 'POST',
      body: fd,
      timeout: 900000
    })
  },
  // 直接上传视频/音频建条目（不需要先有链接）——
  // 抖音/快手匿名不给直链时，用户自己保存视频再导入是唯一可靠的路。
  uploadNew: (file) => {
    const fd = new FormData()
    fd.append('file', file)
    return request('/api/items/upload', {
      method: 'POST',
      body: fd,
      // 500MB 的文件读盘 + 抽音频可能几十秒，别在 5 分钟就断
      timeout: 900000
    })
  },
  // 带时间码的分段（播放器跳转 + 校对）
  segments: (id) => api.get(`/api/items/${id}/segments`),
  retry: (id) => api.post(`/api/items/${id}/retry`),
  // 已采集 → 未加工（入库）：采集队列核实无误后送进加工队列
  del: (id) => api.del(`/api/items/${id}`),
  related: (id) => api.get(`/api/items/${id}/related`), // v65 删除前预览派生物
  patch: (id, payload) => api.patch(`/api/items/${id}`, payload),
  remove: (id) => api.del(`/api/items/${id}`),
  confirmCollect: (id) => api.post(`/api/items/${id}/confirm-collect`)
}

export const jobsApi = {
  list: (params = {}) => {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') qs.append(k, v)
    })
    return api.get(`/api/jobs?${qs.toString()}`)
  },
  retryFailed: () => api.post('/api/jobs/retry-failed'),
  cancel: (id) => api.post(`/api/jobs/${id}/cancel`),
  // 终止**正在跑**的任务（cancel 只对 pending 生效）。
  // 后端端点见 docs/INLINE_CONFIG_REBUILD_PLAN-2026-11-18.md §3。
  terminate: (itemId) => api.post(`/api/jobs/terminate/${itemId}`)
}

/**
 * AI 长任务的请求超时（毫秒）。
 *
 * ## 为什么默认 30 秒不够（v71l，2026-11-30）
 *
 * 默认超时是 30s，但本地模型实测：
 *   · `POST /api/recap/report`          → 57815ms / 56416ms
 *   · `POST /api/notes/archive-suggest` → 67346ms / 45321ms
 *
 * 也就是说用户点「生成报表」后，前端必然先弹一个超时提示，而**后端还在跑**，
 * 跑完的结果没人接 —— 用户看到的是「生成失败」，白等一场。
 *
 * `parse/batch` 早就显式设了 1800s，这几个是漏配，不是设计。
 *
 * 取 10 分钟：后端单次 LLM 超时是 300s（`ai_providers.py` 的 `timeout=300`），
 * 留一倍余量，覆盖"本地模型深度思考 800 字要 10-20 分钟"的边缘情况。
 */
const AI_TIMEOUT_MS = 600000

export const reviewApi = {
  pending: () => api.get('/api/review/pending'),
  needManuscript: () => api.get('/api/review/need-manuscript'),
  get: (id) => api.get(`/api/review/${id}`),
  confirm: (id, payload) => api.post(`/api/review/${id}/confirm`, payload),
  // v63 手动触发归档建议。本地模型实测 1–3 分钟，走统一 AI_TIMEOUT_MS（600s）
  suggest: (id) => api.post(`/api/review/${id}/suggest`, null, { timeout: AI_TIMEOUT_MS }),
  skip: (id) => api.post(`/api/review/${id}/skip`)
}

export const searchApi = {
  query: (payload) => api.post('/api/search', payload),
  // v71x：智能检索走**本地 ollama**，实测可达 1–3 分钟。
  // 统一走 AI_TIMEOUT_MS（600s），不要在这里写"180 秒"之类的过期数字。
  smart: (q, n = 12) =>
    api.post('/api/search/smart', { query: q, limit: n }, { timeout: AI_TIMEOUT_MS }),
  vocabulary: () => api.get('/api/search/vocabulary'),
  similar: (p, k = 10) =>
    api.get(`/api/search/similar?note_path=${encodeURIComponent(p)}&top_k=${k}`),
  backlinks: (p) => api.get(`/api/search/backlinks?note_path=${encodeURIComponent(p)}`),
  graph: (p) => api.get(`/api/search/graph?note_path=${encodeURIComponent(p)}`)
}

export const notesApi = {
  list: (params = {}) => {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => (v ?? '') !== '' && qs.append(k, v))
    return api.get(`/api/notes?${qs.toString()}`)
  },
  // note_path 含中文与路径分隔符，必须做 URL 编码
  get: (path) => api.get(`/api/notes/${encodePath(path)}`),
  create: (payload) => api.post('/api/notes', payload),
  update: (path, payload) => api.put(`/api/notes/${encodePath(path)}`, payload),
  remove: (path) => api.del(`/api/notes/${encodePath(path)}`),
  move: (notePath, toDir) => api.post('/api/notes/move', { note_path: notePath, to_dir: toDir }),
  // v64：文件管理页原地改名（只换文件名，不换目录）
  rename: (np, nn) => api.post('/api/notes/rename', { note_path: np, new_name: nn }),
  importExternal: (content, title) => api.post('/api/notes/import', { content, title }),
  inspiration: (title, body, topK = 5) =>
    api.post('/api/notes/inspiration', { title, body, top_k: topK }),
  // v72d：默认 keyword 秒出（不调本地模型）；mode='ai' 才是慢速深度建议。
  // 用字符串拼接而非模板字符串：契约测试要解析 body 字面量里的第一个 '{'。
  archiveSuggest: (t, b, mode = 'keyword') =>
    api.post(
      '/api/notes/archive-suggest?mode=' + mode,
      { title: t, body: b },
      { timeout: mode === 'keyword' ? 20000 : AI_TIMEOUT_MS }
    ),
  archive: (path) => api.post(`/api/notes/${encodePath(path)}/archive`),
  // 双链：补全候选 + 反向链接（谁引用了我）
  suggest: (q = '', limit = 12) =>
    api.get(`/api/notes/suggest?q=${encodeURIComponent(q)}&limit=${limit}`),
  backlinks: (path, limit = 50) =>
    api.get(`/api/notes/backlinks?path=${encodeURIComponent(path)}&limit=${limit}`),
  /** 补写个人手稿（已入库但手稿为空的 B 层笔记）。 */
  fillManuscript: (path, manuscript) =>
    api.post('/api/notes/manuscript', { note_path: path, manuscript })
}

export const recapApi = {
  card: () => api.get('/api/recap/card'),
  // weekly 会跑本地模型写周报正文，几十秒起步 → 放宽（v71l）
  weekly: (o = 0) =>
    api.post(`/api/recap/weekly?week_offset=${o}`, null, { timeout: AI_TIMEOUT_MS }),
  weeklyPreview: (o = 0) => api.get(`/api/recap/weekly-preview?week_offset=${o}&with_digest=0`),
  weeklyDigest: (o = 0) =>
    api.post(`/api/recap/weekly-digest?week_offset=${o}`, null, { timeout: AI_TIMEOUT_MS }),
  buildReport: (k) =>
    // v68 报表：daily/weekly/monthly。实测 56-58s，原来走默认 30s → 必然假失败
    api.post(`/api/recap/report?kind=${k}`, null, { timeout: AI_TIMEOUT_MS }),
  saveReport: (k, l, b) => api.post('/api/recap/report/save', { kind: k, label: l, body: b }),
  reports: () => api.get('/api/recap/reports')
}
export const settingsApi = {
  get: () => api.get('/api/settings'),
  providers: () => api.get('/api/settings/providers'),
  switchProvider: (provider) => api.post('/api/settings/provider', { provider }),
  resetProvider: () => api.post('/api/settings/provider/reset'),
  setAutoFallback: (enabled) => api.post('/api/settings/auto-fallback', { enabled }),
  setLan: (allowLan, token) => api.post('/api/settings/lan', { allow_lan: allowLan, token }),
  restart: () => api.post('/api/settings/restart', null, { timeout: 15000 }),
  setVault: (path) => api.post('/api/settings/vault', { path }),
  recentVaults: () => api.get('/api/settings/vaults'),
  pickFolder: () => api.post('/api/settings/pick-folder'),
  // v58：通用路径选择（文件/文件夹），替代手输路径
  pickPath: (payload) => api.post('/api/settings/pick-path', payload),
  reindex: () => api.post('/api/settings/reindex'),
  scan: () => api.post('/api/settings/scan'),
  rebuildEmbeddings: () => api.post('/api/settings/embeddings/rebuild'),
  getPrompt: () => api.get('/api/settings/prompt'),
  savePrompt: (template) => api.put('/api/settings/prompt', { template }),
  autostart: () => api.get('/api/settings/autostart'),
  enableAutostart: () => api.post('/api/settings/autostart/enable'),
  disableAutostart: () => api.post('/api/settings/autostart/disable'),
  neverSleep: () => api.post('/api/settings/power/never-sleep'),
  getAiKey: () => api.get('/api/settings/ai-key'),
  saveAiKey: (payload) => api.post('/api/settings/ai-key', payload),
  // v46：添加模型前先检验端点（通过后才进可选列表）
  testAiKey: (payload) => api.post('/api/settings/ai-key/test', payload),
  // v47：从可选列表里删掉一个模型
  forgetAiModel: (model) => api.post('/api/settings/ai-model/forget', { model }),
  // 本地模型（ollama）：采集区 / 加工区就地控件用
  saveOllamaSettings: (payload) => api.post('/api/settings/ollama', payload),
  // 就地模型控件：跟随当前生效 provider（ollama / openai_compat）
  getAiModel: () => api.get('/api/settings/ai-model'),
  saveAiModel: (payload) => api.post('/api/settings/ai-model', payload),
  // VideoToNo 配置面板整合：模型档案 / 推理强度 / 识别策略 / ASR 模型目录
  getAiProfiles: () => api.get('/api/settings/ai-profiles'),
  // v58：saveAiProfiles（整组覆盖）已删 —— 全前端无调用方，且与档案单条维护接口重复
  // v57：用户自建「AI 接口」（地址 + 密钥 + 模型），替代内置模型预设
  saveAiProfile: (payload) => api.post('/api/settings/ai-profiles/save', payload),
  activateAiProfile: (id) => api.post('/api/settings/ai-profiles/activate', { id }),
  deleteAiProfile: (id) => api.del(`/api/settings/ai-profiles/${encodeURIComponent(id)}`),
  testAiProfile: (payload) => api.post('/api/settings/ai-profiles/test', payload),
  fetchAiProfileModels: (id) =>
    api.get(`/api/settings/ai-profiles/${encodeURIComponent(id)}/models`),
  // 一键修正：按档案里的模型顺序逐个探活，第一个可用的设为默认
  autofixAiModel: () => api.post('/api/settings/ai-model/autofix'),
  getAsrModels: () => api.get('/api/settings/asr-models'),
  saveAsrModel: (payload) => api.post('/api/settings/asr-model', payload),
  // 提取链提示词模板（创作链模板在管理 → 解析模板）
  getPrompts: () => api.get('/api/settings/prompts'),
  savePrompts: (payload) => api.post('/api/settings/prompts', payload),
  resetPrompts: (scope = 'extract') =>
    api.post(`/api/settings/prompts/reset?scope=${encodeURIComponent(scope)}`),
  // 适配器实测：拿一条真实链接跑一次抓取（不写库）
  probeAdapter: (url) => api.post('/api/settings/adapters/probe', { url }, { timeout: 120000 }),
  getParserApi: () => api.get('/api/settings/parser-api'),
  getParserPresets: () => api.get('/api/settings/parser-api/presets'),
  saveParserApi: (payload) => api.post('/api/settings/parser-api', payload),
  testParserApi: (url) => api.post('/api/settings/parser-api/test', { url }),
  shutdown: () => api.post('/api/settings/shutdown')
}

export const uploadApi = {
  screenshot: (file) => {
    const fd = new FormData()
    fd.append('file', file)
    return request('/api/upload', { method: 'POST', body: fd })
  }
}

export { ApiError }

export const workbenchApi = {
  status: (limit = 50) => api.get(`/api/workbench/status?limit=${limit}`),
  reviewQueue: (limit = 500) => api.get(`/api/workbench/review-queue?limit=${limit}`), // 顶栏全局进度：只回汇总 + 当前在跑的那一条，2 秒一次也不重
  progress: () => api.get('/api/workbench/progress'),
  // v71h（用户 2026-11-29）：「为什么需要有重启才能解决的问题，那刷新岂不
  // 很鸡肋」—— 他说得对。这个端点会把停滞超过 10 分钟的任务真的退回队列，
  // 而不是只重新拉一次数据。
  refresh: () => api.post('/api/workbench/refresh', {}),
  // 加工区「AI 总结」用：解析模板 + 字数档位（不属于采集链路）
  templates: () => api.get('/api/workbench/templates'),
  createTemplate: (payload) => api.post('/api/workbench/templates', payload),
  updateTemplate: (id, payload) => api.put(`/api/workbench/templates/${id}`, payload),
  deleteTemplate: (id) => api.del(`/api/workbench/templates/${id}`),
  parse: (payload) => api.post('/api/workbench/parse', payload, { timeout: 1800000 }),
  // v0.12（2026-11-18）：多选文件批量总结（每篇各一篇）/ 合并成一篇。
  // 后端端点见 docs/INLINE_CONFIG_REBUILD_PLAN-2026-11-18.md §6。
  parseBatch: (payload) => api.post('/api/workbench/parse/batch', payload, { timeout: 1800000 }),
  // 粘贴一段文字直接生成笔记（不基于已有条目）。
  parseText: (payload) => api.post('/api/workbench/parse/text', payload, { timeout: 1800000 }),
  charsPresets: () => api.get('/api/workbench/chars-presets'),
  graph: (limit = 400) => api.get(`/api/workbench/graph?limit=${limit}`),
  // v71w：三层分别成图（用户：「a/b/c 层要分成三棵树状图」）
  graphThreeTrees: (limit = 400) => api.get(`/api/workbench/graph/three-trees?limit=${limit}`),
  // v71w：图谱节点操作（改名 / 移动 / 手动连关系）
  graphRename: (path, title) => api.post('/api/workbench/graph/rename', { path, title }),
  graphMove: (path, targetDir) =>
    api.post('/api/workbench/graph/move', { path, target_dir: targetDir }),
  graphAddEdge: (source, target, label = '') =>
    api.post('/api/workbench/graph/edge', { source, target, label }),
  graphRemoveEdge: (source, target) =>
    api.del(
      `/api/workbench/graph/edge?source=${encodeURIComponent(source)}&target=${encodeURIComponent(target)}`
    ),
  vaultTree: () => api.get('/api/workbench/vault-tree'),
  aggregate: () => api.get('/api/workbench/aggregate'),
  diagnose: () => api.get('/api/workbench/diagnose'),
  cleanCache: () => api.post('/api/workbench/cache/clean'),
  backup: () => api.post('/api/workbench/backup'),
  toggleQueue: (itemId) => api.post(`/api/workbench/queue/${itemId}/toggle`),
  insertScreenshot: (itemId, payload) =>
    api.post(`/api/workbench/items/${itemId}/screenshots`, payload),
  removeScreenshot: (itemId, index) =>
    api.del(`/api/workbench/items/${itemId}/screenshots/${index}`)
}

/** Vault 索引维护（存量笔记扫描 / 批量补 AI） */
export const vaultApi = {
  scan: () => api.post('/api/vault/scan', null, { timeout: 300000 }),
  estimate: () => api.get('/api/vault/backfill/estimate'),
  progress: () => api.get('/api/vault/backfill/progress'),
  start: (force = false) => api.post('/api/vault/backfill/start', { force }, { timeout: 60000 }),
  retry: () => api.post('/api/vault/backfill/retry', null, { timeout: 60000 }),
  reset: () => api.post('/api/vault/backfill/reset')
}

/**
 * 回收站（批次 9）。
 *
 * 删除不再是"立即消失"：条目和它的文件先进回收站，30 天内可恢复。
 * 恢复会重建索引，所以耗时可能到秒级 —— 给足超时。
 */
export const trashApi = {
  list: () => api.get('/api/trash'),
  detail: (id) => api.get(`/api/trash/${encodeURIComponent(id)}`),
  restore: (id) =>
    api.post(`/api/trash/${encodeURIComponent(id)}/restore`, null, { timeout: 120000 }),
  purge: (id) => api.del(`/api/trash/${encodeURIComponent(id)}`),
  /**
   * 批量彻底删除（v71j）。
   *
   * 用户要一次删掉回收站里几十条，逐条调 `purge` 就是几十次串行往返。
   * 后端有 `DELETE /api/trash/batch`：单条失败不中断整批，
   * 回 `{ok, deleted, failed:[{id, reason}]}`。
   *
   * 超时给长一点：每条 purge 内部是 rmtree（同步磁盘 IO），
   * 114 条在机械盘上可能十几秒。默认超时会把长批次打断成"整批失败"，
   * 而实际上大部分已经删掉了 —— 那比慢更难解释。
   */
  purgeMany: (ids) =>
    api.delBody('/api/trash/batch', { ids: (ids || []).map((x) => String(x)) }, { timeout: 300000 })
}

/**
 * 系统通知相关（v70ax）。
 *
 * 上报「窗口是否可见」，后端据此决定要不要发 Windows 系统通知 ——
 * 人在看软件时不发（软件内 toast 已经提示了），窗口在后台才发。
 * 这样系统提示与软件内提示永远只有一边会跳，不会重复也不会漏。
 */
export const systemApi = {
  attention: (visible) => api.post('/api/system/attention', { visible })
}
