import { createRouter, createWebHistory } from 'vue-router'

/**
 * 六区（每区独立页面，不做长滚动合并）：
 *   首页   /                  搜索（上）+ 图谱（中）+ 回顾（下）
 *   采集区 /workbench         收集素材 + 图文加工存储（经济工具拿原文）
 *   加工区 /process           核准 + 解析（先设模板/字数 → AI 总结 → 不满意附手稿）
 *   原创区 /original          写自己的东西（空模板骨架，与加工区并列）
 *   设置   /manage            **管理 + 设置合并**（分区标签/解析模板/创作模板/
 *                            AI 与密钥/采集与存储/维护与系统）
 *   设置   /settings         已并入管理区，这里只做重定向
 *   状态   /status            任务流水线完整页（**非一级导航**，
 *                               从采集区/加工区的状态横条「全部 →」跳入）
 */
/**
 * v73（审查报告 1.8）：旧路由命中埋点。
 * 以前这些 redirect 没人知道还有没有旧书签在用，改页面时只能全留着。
 * 现在每次命中记一笔到 localStorage，控制台执行
 * `JSON.parse(localStorage.getItem('sb_legacy_redirects'))` 即可看到各条命中数；
 * 连续两个版本为 0 的才删。
 */
const LEGACY_KEY = 'sb_legacy_redirects'
/**
 * @param {string} from 用户实际请求的旧路径（计数键 —— 必须按旧路径记，
 *                      否则 /insight 与 /search 都指向 / 时会混成一笔，
 *                      就分不清哪条旧书签还在用了）
 * @param {string} to   重定向目标路径
 */
function legacy(from, to) {
  try {
    const hits = JSON.parse(localStorage.getItem(LEGACY_KEY) || '{}')
    hits[from] = (hits[from] || 0) + 1
    localStorage.setItem(LEGACY_KEY, JSON.stringify(hits))
  } catch {
    /* 隐私模式 localStorage 不可用：埋点失败绝不能挡住跳转 */
  }
  return to
}

/** @type {import('vue-router').RouteRecordRaw[]} */
const routes = [
  {
    path: '/',
    name: 'home',
    component: () => import('@/views/HomeView.vue'),
    meta: { title: '整合区' }
  },
  {
    path: '/workbench',
    name: 'workbench',
    component: () => import('@/views/WorkbenchView.vue'),
    meta: { title: '采集区' }
  },
  {
    path: '/process',
    name: 'process',
    component: () => import('@/views/ProcessView.vue'),
    meta: { title: '加工区' }
  },
  {
    path: '/original',
    name: 'original',
    component: () => import('@/views/OriginalView.vue'),
    meta: { title: '原创区' }
  },
  {
    // v61：独立的文件管理页（导航不变，首页文件树的「文件管理 ↗」跳这里）
    path: '/files',
    name: 'files',
    component: () => import('@/views/FilesView.vue'),
    meta: { title: '文件管理' }
  },
  {
    path: '/stats',
    name: 'stats',
    component: () => import('@/views/StatsView.vue'),
    meta: { title: '数据看板' }
  },
  {
    path: '/manage',
    name: 'manage',
    component: () => import('@/views/ManageView.vue'),
    meta: { title: '设置' }
  },
  // v37：设置页已并入管理区（用户："管理区和设置合并"）。
  // 保留这条路由做重定向，老的链接/书签不至于 404。
  {
    path: '/settings',
    redirect: '/manage'
  },
  {
    path: '/status',
    name: 'status',
    component: () => import('@/views/StatusView.vue'),
    meta: { title: '任务状态' }
  },
  // v0.12（2026-11-18）：队列页 —— 任务状态栏 hover 展开后点「查看全部」进来。
  // 单组视角（/status 是全流水线视角）。?stage=<组 key>&item=<条目 id>
  {
    path: '/queue',
    name: 'queue',
    component: () => import('@/views/QueueView.vue'),
    meta: { title: '队列' }
  },
  {
    path: '/note/:path(.*)',
    name: 'note',
    component: () => import('@/views/NoteView.vue'),
    meta: { title: '阅读' }
  },
  // ---- 旧入口（重定向，书签与历史不失效）----
  { path: '/insight', redirect: () => legacy('/insight', '/') },
  { path: '/settings/storage', redirect: () => legacy('/settings/storage', '/settings') },
  { path: '/settings/system', redirect: () => legacy('/settings/system', '/settings') },
  { path: '/process/parse', redirect: () => legacy('/process/parse', '/process') },
  { path: '/process/compose', redirect: () => legacy('/process/compose', '/original') },
  { path: '/features', redirect: () => legacy('/features', '/manage') },
  { path: '/collect', redirect: () => legacy('/collect', '/workbench') },
  // v70：**这里曾经还有一条 `{ path: '/queue', redirect: '/workbench' }`**，
  // 排在 `/queue` 正式路由之后 —— Vue Router 取最后一条匹配，于是
  // 整个队列页永远打不开：任务栏 hover 里点「查看全部」或点任意一条笔记，
  // 都会跳回采集区，用户报的「点击全部任务中的笔记会报错」就是这个。
  // 队列页已经不需要重定向了，删掉。
  { path: '/review', redirect: () => legacy('/review', '/process') },
  { path: '/write', redirect: () => legacy('/write', '/original') },
  { path: '/search', redirect: () => legacy('/search', '/') },
  { path: '/recap', redirect: () => legacy('/recap', '/') },
  { path: '/tags', redirect: () => legacy('/tags', '/manage') }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

/**
 * v68（用户要求）：软件启动时的默认页面从「整合区」改为「采集区」。
 *
 * 为什么用 `beforeEach` 而不是把 `/` 的 component 换掉：
 * `/` 还是整合区（导航里要点得到），只是**首次进入**时改去 `/workbench`。
 *
 * 判定"首次进入"用 `booted` 标志而不是查 `location`：
 * 用户后来主动点导航回整合区时不该被再弹走。
 */
let booted = false

router.beforeEach((to) => {
  if (booted) return true
  booted = true
  // 只有"落在根路径"才改道；深链接（如 /note/xxx、带 query 的）保持原样
  if (to.path === '/' && !Object.keys(to.query || {}).length) {
    return { path: '/workbench', replace: true }
  }
  return true
})

router.afterEach((to) => {
  document.title = to.meta?.title ? `${to.meta.title} · SecondBrain` : 'SecondBrain'
})

export default router
