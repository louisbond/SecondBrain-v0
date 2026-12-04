<script setup>
/**
 * 应用外壳：侧边导航 + 顶栏 + 内容区。
 *
 * 顶栏在 LAN 开启时显示实际端口提示（§3.1：被占自动顺延并在 UI 顶部提示）。
 */
import { ref, onMounted, onUnmounted, computed, provide, watch, defineAsyncComponent } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { healthApi, reviewApi, recapApi } from './api/client'
import { useGlobalTasks } from './composables/useGlobalTasks'
import { buildSidebarStats } from './composables/sidebarStats'
import { startAttentionHeartbeat } from './composables/useAttention'
import TokenGate from './components/TokenGate.vue'
import GlobalTaskBar from './components/GlobalTaskBar.vue'
// v58：报表低频，异步加载让 markdown-it/highlight/mermaid 进独立 chunk
const ReportModal = defineAsyncComponent(() => import('./components/ReportModal.vue'))
import ConfirmDialog from './components/ConfirmDialog.vue'
import { confirmState, settleConfirm } from './composables/useConfirm'

const route = useRoute()
const router = useRouter()

const health = ref(null)
/** v39：健康检查里失败的关键项（侧边栏提示用）。 */
const failedChecks = computed(() =>
  (health.value?.checks || []).filter((c) => !c.ok).map((c) => c.name)
)
/** v58：迁移失败暂停写入时的提示文案 */
const writeBlocked = computed(() => health.value?.write_blocked || '')
// 全局任务状态：顶栏任务条、侧边栏计数共用一份轮询（composable 是单例）
const tasks = useGlobalTasks()
const { stats } = tasks
/**
 * 失败任务数。
 *
 * 原来只看 `ai_failed`，于是「抓取失败」（extract_failed）在侧边栏显示 0，
 * 而采集区/状态页里明明有一堆红条 —— 两处口径打架。
 * 这里把两个失败状态一起算，与 StatusStrip 的 fail 分组一致。
 */
const failedCount = computed(
  () => (stats.value.by_status?.ai_failed || 0) + (stats.value.by_status?.extract_failed || 0)
)
const pendingCount = ref(0)
const toastHost = ref(null)
// v33：侧边栏「每周回顾」用的本周数据（用户：把每周回顾覆盖到本机状态那里）
const week = ref({})

/**
 * 侧边栏四项统计（v71t）。
 *
 * 派生逻辑在 `composables/sidebarStats.js` —— 本文件所在的 src 根目录
 * 有 500 行预算闸，写在这里会超。那边也写了"为什么 0 值不显示"的依据。
 */
const sidebarStats = computed(() =>
  buildSidebarStats({
    week: week.value,
    stats: stats.value,
    failedCount: failedCount.value
  })
)
/**
 * v68：周报弹窗 → **生成报表**弹窗（日报 / 周报 / 月报 + 保存到 D 层）。
 * 用户要求把「生成本周周报」改成列表选择 + 【生成】+【保存报表】。
 */
const reportOpen = ref(false)
// 全局刷新信号：窗口重新获得焦点 / 切换路由时自增，视图 watch 它重拉数据。
// 没有它就会出现"状态不同步"——顶栏计数在更新，页面里的列表还是旧的。
const refreshSignal = ref(0)

const navItems = [
  { to: '/workbench', icon: '⇪', label: '采集区' },
  { to: '/process', icon: '✓', label: '加工区' },
  { to: '/original', icon: '✎', label: '原创区' },
  // v67（2026-11-21 用户要求）：「首页」改名「整合区」，位置挪到
  // 原创区与看板之间。语义上也更对 —— 这一页是搜索 + 图谱 + 文件树
  // 的汇总视图，不是"起点"，放在创作之后、看板之前的"回头看"位置更合理。
  // 路由仍是 `/`，老书签和内部跳转不用改。
  { to: '/', icon: '⌂', label: '整合区' },
  { to: '/stats', icon: '▦', label: '看板' },
  // v37：设置并入管理区；v38 用户要求导航就叫「设置」（两页已是一页）
  { to: '/manage', icon: '⚙', label: '设置' }
]

const portNotice = computed(() => {
  if (!health.value) return ''
  if (health.value.allow_lan) {
    // 顶栏要给的是「别人能打开的地址」，不是 127.0.0.1 —— 后者在手机上指向手机自己
    return `LAN 模式 · 手机访问 http://${health.value.lan_ip || health.value.host}:${health.value.port}`
  }
  return `本机 ${health.value.host}:${health.value.port}`
})

const searchModeWarning = computed(() => health.value?.search_mode_warning)

/** 侧边栏跳转（点计数直达对应页面）。第二参数可带状态筛选。 */
function go(path, filter) {
  const target = filter ? { path, query: { filter } } : path
  if (route.path !== path || (filter && route.query.filter !== filter)) {
    router.push(target)
  }
}

async function refresh() {
  try {
    health.value = await healthApi.get()
  } catch {
    health.value = null
  }
  try {
    const pending = await reviewApi.pending()
    pendingCount.value = (pending.items || []).length
  } catch {
    pendingCount.value = 0
  }
  try {
    // 侧边栏周回顾：只要计数（card 是轻量接口，不写文件、不调 AI）
    const c = await recapApi.card()
    week.value = c || {}
  } catch {
    week.value = {}
  }
}

/** v68：打开「生成报表」弹窗（类型选择 + 生成 + 保存都在弹窗里）。 */
function openReport() {
  reportOpen.value = true
}

/** 全局 toast 注入 */
// toast 去重：同一消息短时间内不重复弹
// （窗口反复 focus 时各视图会重复报错，不去重就变成弹窗刷屏）
const toastRecent = new Map()

function toast(message, type = 'info', timeout = 3600) {
  const key = `${type}:${message}`
  const now = Date.now()
  const last = toastRecent.get(key) || 0
  if (now - last < 3000) return
  toastRecent.set(key, now)
  // 清理过期的记录，避免无限增长
  if (toastRecent.size > 50) {
    for (const [k, t] of toastRecent) {
      if (now - t > 30000) toastRecent.delete(k)
    }
  }

  const id = Math.random().toString(36).slice(2)
  const item = { id, message, type }
  toastHost.value = toastHost.value || []
  toastHost.value.push(item)
  setTimeout(() => {
    if (toastHost.value) {
      toastHost.value = toastHost.value.filter((t) => t.id !== id)
    }
  }, timeout)
}

provide('toast', toast)
provide('refreshGlobal', refresh)
provide('refreshSignal', refreshSignal)

let timer = null
let focusHandler = null
/**
 * v70ax：「窗口可见」心跳的停止函数（卸载时调，避免定时器泄漏）。
 *
 * **必须在 setup 顶层赋值**（v70az 修）：`startAttentionHeartbeat()` 内部
 * 用 `onMounted` / `onBeforeUnmount` 注册，只有在 setup 执行期间调用才会生效。
 * 放到外层 `onMounted` 里调，那些钩子永远不会触发 → 心跳不跑 →
 * 后端以为用户不在看 → 系统通知照发（用户报「软件中也会弹出」）。
 */
const stopAttention = startAttentionHeartbeat()

// 切换页面 → 目标视图重新拉数据（保证看到的是最新状态）
watch(
  () => route.path,
  () => {
    refreshSignal.value += 1
  }
)

// 注意：这里**不能**用 beforeunload 来通知后端退出——
// 用户按 F5 刷新页面也会触发 beforeunload，会把服务误关掉。
// 桌面模式（pywebview）的关窗检测由后端的 window.events.closed 负责：
//   窗口关闭 → pywebview 事件 → stop_backend + os._exit(0) → 缓存数据保留在磁盘。

onMounted(() => {
  // v39：把 toast 挂到 window，供 main.js 的全局错误兜底复用（样式统一 + 去重）
  window.__sbToast = toast
  // v70ax：上报「窗口是否可见」，供后端决定要不要发 Windows 系统通知。
  // 规则：人在看软件 → 只发软件内 toast；窗口在后台 → 才发系统通知，
  // 两边永远只有一边提示（用户 2026-11-27 报"不同步/有重合"）。
  //
  // **v70az 修：心跳的启动已挪到 setup 顶层**（见下面 `stopAttention = ...`）。
  // 原来写在这里（onMounted 内部），而 `startAttentionHeartbeat()` 内部
  // 又用了 `onMounted` 注册启动逻辑 —— **组件已挂载后再注册钩子不会执行**，
  // 于是心跳从来没跑起来（日志里只有 4 条 01:02 的记录，之后一片空白）。
  // 后端因此永远认为"用户不在看"，所有系统通知照发 —— 用户报的
  // 「在软件中也会弹出」就是这么来的。
  refresh()
  // 任务状态由 composable 自己轮询（进度 2s / 计数 5s），这里只启停
  tasks.start()
  timer = setInterval(refresh, 20000)
  // 窗口重新获得焦点 → 通知所有视图重拉数据
  // 窗口获得焦点 → 刷新数据。
  // **必须节流**：pywebview 里 focus 可能被反复触发，
  // 不节流就会让所有视图反复重载（→ 弹窗刷屏 + 网络请求刷爆）。
  let lastFocus = 0
  focusHandler = () => {
    const now = Date.now()
    if (now - lastFocus < 2000) return
    lastFocus = now
    refreshSignal.value += 1
    refresh()
  }
  window.addEventListener('focus', focusHandler)
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
  tasks.stop()
  if (stopAttention) stopAttention()
  if (focusHandler) window.removeEventListener('focus', focusHandler)
  if (window.__sbToast === toast) window.__sbToast = null
})
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="sidebar-brand">
        <h1>SecondBrain</h1>
        <!-- v39：版本号**从后端取**，不再前端硬编码。
             以前这里写死 v0.5.0，后端都迭代到 v38 了还显示 0.5.0 ——
             用户看到的版本和真实版本对不上。取不到时回退到 '—'（不显示假版本）。

             后端健康状态不 ok 时标红：v39 之前 /api/health 恒返回 ok:true，
             数据库坏了界面也看不出来。 -->
        <div class="version">
          <span
            class="health-dot"
            :class="health?.ok === false ? 'bad' : health ? 'ok' : ''"
            :title="
              health?.ok === false ? '后端异常：' + (failedChecks.join('、') || '未知') : '后端正常'
            "
          ></span>
          <template v-if="health?.version">v{{ health.version }}</template>
          <template v-else>·</template>
          · 本机
        </div>
      </div>
      <nav class="sidebar-nav">
        <RouterLink v-for="item in navItems" :key="item.to" :to="item.to" class="nav-item">
          <span class="nav-icon">{{ item.icon }}</span>
          <span>{{ item.label }}</span>
          <span v-if="item.to === '/process' && pendingCount > 0" class="nav-badge">{{
            pendingCount
          }}</span>
        </RouterLink>
      </nav>

      <!--
        v33：侧边栏这块从「本机状态」改成「每周回顾」
        （用户：把每周回顾覆盖到本机状态那里）。
        显示本周采集/入库/创作 + 待核准，底部一键生成周报。
        首页那个周回顾卡片已按用户要求去掉。
      -->
      <div v-if="sidebarStats.length" class="sidebar-status">
        <div class="sidebar-status-title">每周回顾</div>

        <!--
          v71t（用户 2026-11-30 第二次截图）：「这对嘛，你改的不够吧」。

          上一轮只把**任务栏**的 0 值分组藏了，左边这块漏了 ——
          截图里「失败任务 0」明晃晃挂着，旁边三个有数字。
          一个天天显示 0 的统计，用户要么以为坏了，要么开始忽略它。

          现在整块由 `sidebarStats` 驱动：**计数为 0 的不渲染**。
          四项全 0 时整块隐藏（新建的空库不该有一面墙的 0）。
        -->
        <button
          v-for="s in sidebarStats"
          :key="s.key"
          class="sidebar-stat"
          @click="go(s.to, s.filter)"
        >
          <span class="k">{{ s.label }}</span>
          <span class="v" :class="s.tone ? `is-${s.tone}` : ''">{{ s.count }}</span>
        </button>

        <button class="sidebar-weekly-btn" @click="openReport">生成报表</button>
      </div>

      <!--
        v71s（用户 2026-11-30）：「看起来毛病很多」——截图里侧边栏既有
        上面那四项统计，底部又重复一遍「共 N 条素材 / 本周采集 N 条」。

        「本周采集」在上下两处都出现，数字还一样，纯属重复。
        「共 N 条素材」的信息在「看板」页有完整呈现，侧边栏不必占位。

        所以整块底部统计去掉，只保留上面四个可点击的入口。
      -->
    </aside>

    <div class="main-area">
      <header class="topbar">
        <h2>{{ route.meta?.title || 'SecondBrain' }}</h2>
        <div class="spacer"></div>
        <!--
          v71t（用户 2026-11-30 第二次截图）：「待核准 3」在右上角和
          左边栏「库中待核准 3」是同一个数，同一个屏幕说两遍。

          侧边栏那个是可点击入口（点了去加工区），信息更完整，
          所以留那边、去掉这里。

          「待补手稿」保留 —— 侧边栏没有它，不存在重复。
        -->
        <span v-if="stats.need_manuscript" class="badge warn">
          待补手稿 {{ stats.need_manuscript }}
        </span>
        <button
          class="btn sm report-quick-btn"
          title="生成报表"
          aria-label="生成报表"
          @click="openReport"
        >
          ▥ 报表
        </button>
        <span class="dim mono">{{ portNotice }}</span>
      </header>

      <!-- 全局任务状态：置顶常驻，不依赖当前页面 -->
      <GlobalTaskBar />

      <!--
        v71ar：进度只在 GlobalTaskBar 显示。此前右上角 AiProgressBar 浮窗
        与任务条各算各的百分比（本地秒表 vs 服务端计时），同一任务出现
        73% / 63% 两个数。浮窗已移除，百分比/ETA 统一走后端 ai_activity。
      -->

      <main class="content">
        <!-- v58：迁移失败已暂停写入，提示根因 -->
        <div v-if="writeBlocked" class="alert danger">⛔ 数据库迁移失败，写操作已暂停（读正常）：{{ writeBlocked }}</div>
        <div v-if="searchModeWarning" class="alert warn">⚠ {{ searchModeWarning }}</div>
        <!--
          v50：页面切换过渡（对应 main.css 的 .view-enter-*）。

          v70m（用户 2026-11-24）：「右侧【知识库】的文件也打不开」。
          实测：点文件后 URL 正确跳到 /note/...，接口也 200，但页面是**白的** ——
          元素停在 `class="view-enter-from"`（opacity: 0），过渡永远没推进。

          根因是缺 `:key`。没有 key 时 Vue 会复用同一个组件实例，
          `mode="out-in"` 的"旧页离场 → 新页进场"链条在复用路径上会卡住，
          新页面就一直保持 enter-from 的透明态。

          两个修法一起上：
            ① 加 `:key="$route.fullPath"` —— 换路由就真的换组件实例
            ② 去掉 `mode="out-in"` —— 少一个"必须等离场完成"的前置条件，
               页面切换也更跟手
        -->
        <RouterView v-slot="{ Component, route: viewRoute }">
          <Transition name="view">
            <component :is="Component" :key="viewRoute.fullPath" />
          </Transition>
        </RouterView>
      </main>
    </div>

    <div class="toast-host">
      <div v-for="t in toastHost || []" :key="t.id" class="toast" :class="t.type">
        {{ t.message }}
      </div>
    </div>

    <!-- 手机端 LAN 访问缺口令时，给一个统一入口而不是让每个卡片各甩一条红字 -->
    <TokenGate />

    <!-- v68：生成报表弹窗（日报 / 周报 / 月报 + 保存到 D 层） -->
    <ReportModal :open="reportOpen" @close="reportOpen = false" />
    <!-- v70t：全局确认弹窗 —— 替换掉项目里 11 处原生 window.confirm -->
    <ConfirmDialog
      :model-value="confirmState.open"
      :title="confirmState.title"
      :lines="confirmState.lines"
      :message="confirmState.message"
      :ok-text="confirmState.okText"
      :cancel-text="confirmState.cancelText"
      :danger="confirmState.danger"
      @confirm="settleConfirm(true)"
      @cancel="settleConfirm(false)"
    />
  </div>
</template>

<style scoped>
/* 顶栏与任务条的样式都在各自组件里：
   GlobalTaskBar 自带布局与配色，App 只负责把它放在 topbar 下面。 */
</style>
