<script setup>
/**
 * 数据看板（页面壳）：只做「取数 + 编排」。
 *
 * 数据来自两条只读接口：
 *   · GET /api/stats/overview —— 窗口、卡片、总量、日序列
 *   · GET /api/stats/charts   —— 六个图表的数据（漏斗/平台/分区/四层/AI 率）
 * 两条互不依赖，并行取；卡片、趋势、面板、图表各是独立子组件，
 * 页面本体守住行数上限，别再把逻辑搬回来。
 */
import { ref, computed, onMounted, inject } from 'vue'
import { statsApi } from '../api/stats'
import LayerPanel from '../components/stats/LayerPanel.vue'
import ManuscriptCard from '../components/stats/ManuscriptCard.vue'
import ChartGrid from '../components/stats/ChartGrid.vue'
import { usePersisted } from '../composables/usePersisted'

const toast = inject('toast')

const data = ref(null)
const chartsData = ref(null)
const loading = ref(false)
const days = usePersisted('stats.days', 7, {
  // 只认预设窗口：存档里出现别的值（老版本或手改）就回默认，
  // 否则会请一个超出后端口径的窗口进来，看板数字对不上
  validate: (v) => [7, 30, 90].includes(Number(v))
})
const WINDOWS = [7, 30, 90]

async function load() {
  loading.value = true
  try {
    // 两个请求并行：串行会让首屏多等一个来回
    const [ov, ch] = await Promise.all([
      statsApi.overview(days.value),
      statsApi.charts(days.value).catch(() => null)
    ])
    data.value = ov
    chartsData.value = ch
  } catch (err) {
    toast?.(`统计加载失败：${err?.message || err}`, 'error')
  } finally {
    loading.value = false
  }
}

function pick(window) {
  if (days.value === window) return
  days.value = window
  load()
}

onMounted(load)

const win = computed(() => data.value?.window || {})
const cards = computed(() => data.value?.cards || {})
const totals = computed(() => data.value?.totals || {})
const series = computed(() => data.value?.series || [])
const groups = computed(() => data.value?.status_groups || {})
const graph = computed(() => data.value?.graph || {})
const degraded = computed(() => data.value?.degraded || [])
</script>

<template>
  <div class="stats-page" :class="{ loading }">
    <div class="page-head">
      <div>
        <h2>数据看板</h2>
        <p class="dim">
          窗口 {{ win.start }} → {{ win.end }}，对照上一段 {{ win.previous?.start }} →
          {{ win.previous?.end }}
        </p>
      </div>
      <div class="win-switch">
        <button
          v-for="w in WINDOWS"
          :key="w"
          class="win-btn"
          :class="{ active: days === w }"
          @click="pick(w)"
        >
          {{ w }} 天
        </button>
      </div>
    </div>

    <div v-if="degraded.length" class="degrade">
      部分统计不可用：{{ degraded.join('、') }}（其它数字仍可信）
    </div>

    <!-- 四层总览放在最上面 —— 先看「库里各层有多少东西」，再看窗口内的增量 -->
    <LayerPanel class="block" />

    <!--
      v67：去掉「平台适配能力」（用户要求）。
      v68：**「本地模型设置」也移走** → 常规设置页（用户要求）。
      看板只留"看数据"的东西，配置项回设置页 —— 这是两类不同的活。
    -->

    <!-- v47 图表区：六个各答一问的图（漏斗 / 趋势 / 来源 / 分区 / 四层 / AI 率） -->
    <ChartGrid
      :charts="chartsData"
      :series="series"
      :start="win.start"
      :end="win.end"
      :groups="groups"
      :graph="graph"
    />

    <ManuscriptCard
      :missing="cards.manuscript_missing?.value ?? 0"
      :notes="totals.notes ?? 0"
      :coverage="cards.ai_coverage?.value ?? 0"
      :links="totals.links ?? 0"
      class="block"
    />
  </div>
</template>

<style scoped>
.stats-page {
  padding: 18px 20px 40px;
  max-width: 1180px;
  margin: 0 auto;
  transition: opacity 0.2s ease;
}

.stats-page.loading {
  opacity: 0.6;
}

.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.page-head h2 {
  margin: 0 0 4px;
  font-size: calc(19px * var(--fs-scale, 1));
  color: var(--text);
}

.dim {
  color: var(--text-dim);
  font-size: calc(12.5px * var(--fs-scale, 1));
  margin: 0;
}

.win-switch {
  display: flex;
  gap: 4px;
  padding: 3px;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: 999px;
}

.win-btn {
  border: 0;
  background: transparent;
  color: var(--text-muted);
  font-size: calc(12.5px * var(--fs-scale, 1));
  padding: 4px 12px;
  border-radius: 999px;
  cursor: pointer;
}

.win-btn.active {
  background: var(--accent-soft);
  color: var(--accent);
}

.degrade {
  margin-bottom: 10px;
  padding: 7px 10px;
  border: 1px solid rgba(251, 191, 36, 0.35);
  background: rgba(251, 191, 36, 0.08);
  border-radius: var(--radius-sm);
  color: var(--warn);
  font-size: calc(12.5px * var(--fs-scale, 1));
}

.block {
  margin-bottom: 14px;
}
</style>
