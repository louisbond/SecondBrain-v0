<script setup>
/**
 * 看板图表区（v47 抽出）。
 *
 * 用户要求「去掉没用的数据图，换成有用的数据图，形式可多样，起码五个」。
 * 这里放六个图，每个回答一个**不同**问题，不重复口径：
 *
 *   ① 采集漏斗   —— 卡在哪一步（已采集 → 待审阅 → 待加工 → 已入库）
 *   ② 采集趋势   —— 这段时间有没有在动
 *   ③ 素材来源   —— 素材主要从哪个平台来
 *   ④ 分区分布   —— 库里的内容偏哪一块
 *   ⑤ 四层占比   —— 四个存储层各装了多少文件
 *   ⑥ AI 参与率  —— 有多少笔记真的被 AI 处理过
 *   ⑦ 状态分档   —— 素材卡在哪一档（在途/待处理/已入库/失败/其它）
 *   ⑧ 图谱规模   —— 节点、关系、手稿、分区、标签各多少
 *
 * 抽出的原因：StatsView 是页面主壳，只该做「取数 + 编排」；
 * 六个图连带样式有 60 多行，留在主壳里会把它顶过行数上限。
 */
import { computed } from 'vue'
import TrendChart from './TrendChart.vue'
import StatusBars from './StatusBars.vue'
import GraphSizeCard from './GraphSizeCard.vue'
import AiWorkflowCard from './AiWorkflowCard.vue'
import HBarChart from '../charts/HBarChart.vue'
import BarChart from '../charts/BarChart.vue'
import DonutChart from '../charts/DonutChart.vue'

const props = defineProps({
  /** GET /api/stats/charts 的返回体 */
  charts: { type: Object, default: null },
  /** 总览里的日序列（趋势图用） */
  series: { type: Array, default: () => [] },
  /** 窗口起止（趋势图坐标轴用） */
  start: { type: String, default: '' },
  end: { type: String, default: '' },
  /** 素材状态分档（在途/待处理/已入库/失败/其它） */
  groups: { type: Object, default: () => ({}) },
  /** 图谱规模（节点/关系/手稿/分区/标签） */
  graph: { type: Object, default: () => ({}) }
})

const platforms = computed(() => props.charts?.platforms || [])
const partitions = computed(() => props.charts?.partitions || [])
/**
 * 近 7 天采集量 → 柱状图（v68）。
 *
 * 后端一直在算 `weekly`（按天补齐的采集序列），但前端从没用过 ——
 * 折线图用的是 `series`（采集/入库双序列），两者口径相近但用途不同：
 * 折线看**趋势走向**，柱状看**每天的绝对量对比**。用户要求"常规图都要有"，
 * 这里正好补上竖向柱。
 */
const weeklyBars = computed(() =>
  (props.charts?.weekly || []).map((w) => ({
    label: String(w.date || '').slice(5), // MM-DD
    value: Number(w.value) || 0
  }))
)
const levels = computed(() => props.charts?.levels || [])
const aiWorkflow = computed(() => props.charts?.ai_workflow || null)

/**
 * v72b：空库时趋势/占比/分档/图谱四张卡全是 0，仍各占 168px —— 看板一屏
 * 全是空框。这里折叠它们，但用 v-show 保留 DOM（图表是 SVG，折叠不影响
 * 后续数据到达时的渲染）。
 *
 * 注意「四层占比」levels 即使空库也有 4 条 0 值记录（后端补齐四层），
 * 所以判据必须是「有非零值」，不能只看数组长度。
 */
const hasPositive = (rows, keys) => (rows || []).some((r) => keys.some((k) => Number(r?.[k]) > 0))

const seriesHasData = computed(() => hasPositive(props.series, ['collected', 'reviewed']))
const levelsHasData = computed(() => hasPositive(levels.value, ['count', 'value']))
const groupsHasData = computed(() => Object.values(props.groups || {}).some((v) => Number(v) > 0))
const graphHasData = computed(() => Object.values(props.graph || {}).some((v) => Number(v) > 0))
</script>

<template>
  <!--
    v68 布局重排（用户：「优化看板内的布局，尺寸大小，统计形式，动态效果等，
    不要千篇一律」）。

    旧版是"8 个一样大的卡按顺序平铺"，读起来像表格。现在按**问题的大小**
    分配面积，形成三个层次：
      · 主行：趋势（8 列，时间序列最吃宽度）+ 四层占比（4 列，紧凑环形）
      · 次行：AI 工作流（8 列，信息密度最高）+ 状态分档（4 列，条形）
      · 末行：来源（4）+ 分区（4）+ 图谱（4），三者同级，横向并列
    这样一眼能分出"主线 / 明细 / 附注"，而不是八张等权的卡。
  -->
  <div class="chart-grid">
    <!-- v72b：空库时四张纯 0 卡折叠，避免看板变成空框展览 -->
    <div
      v-if="!seriesHasData && !levelsHasData && !groupsHasData && !graphHasData"
      class="card chart-card span-12 empty-hint"
    >
      库还是空的 —— 采集或写一条笔记后，趋势、占比、状态与图谱才会出现在这里。
    </div>

    <div v-show="seriesHasData" class="card chart-card span-8">
      <div class="card-title"><span>▥</span> 采集趋势</div>
      <TrendChart :series="series" :start="start" :end="end" />
    </div>

    <div v-show="levelsHasData" class="card chart-card chart-card--center span-4">
      <div class="card-title"><span>▦</span> 四层占比</div>
      <DonutChart :items="levels" :size="130" center-text="" center-sub="层文件数" />
    </div>

    <!-- v68：AI 参与率 → AI 工作流（分 API / 本地两条链 + 任务分布） -->
    <AiWorkflowCard :data="aiWorkflow" class="span-8" />

    <!-- 状态分档：素材卡在哪一档（在途/待处理/已入库/失败/其它） -->
    <StatusBars
      v-show="groupsHasData"
      :groups="groups"
      class="chart-card chart-card--flat span-4"
    />

    <div class="card chart-card span-4">
      <div class="card-title"><span>⊕</span> 素材来源</div>
      <HBarChart :items="platforms" unit=" 条" empty-text="还没有素材" />
    </div>

    <div class="card chart-card span-4">
      <div class="card-title"><span>▤</span> 分区分布</div>
      <HBarChart :items="partitions" unit=" 篇" empty-text="还没有归到分区的笔记" />
    </div>

    <!-- 图谱规模：节点/关系/手稿/分区/标签（别处看不到的维度） -->
    <GraphSizeCard v-show="graphHasData" :graph="graph" class="span-4" />

    <!-- v68：近 7 天采集量（竖向柱状图，补"常规图表类型"里缺的一类） -->
    <div class="card chart-card span-12">
      <div class="card-title"><span>▥</span> 近 7 天采集量</div>
      <BarChart :items="weeklyBars" unit=" 条" empty-text="最近 7 天还没有采集" />
    </div>
  </div>
</template>

<style scoped>
/*
 * 图表网格（v48）：**12 列显式网格 + dense 填充**。
 *
 * 以前是 auto-fit minmax(320px, 1fr) 的平铺，8 个等宽卡换行后
 * 宽度对不齐，页面中间就留下空位。现在按内容密度与重要性分配面积：
 *   · 趋势图（时间序列，最吃宽度）→ 8 列
 *   · 漏斗 / 来源 / 分区 / 四层 / AI 率 / 状态 / 图谱 → 各 4 列
 * dense 让后续卡片自动填空，不会留下半行的空当。
 */
.chart-grid {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  grid-auto-flow: dense;
  gap: 12px;
  margin: 12px 0;
}
.empty-hint {
  min-height: 0;
  font-size: calc(12.5px * var(--fs-scale, 1));
  line-height: 1.7;
  color: var(--text-dim);
}
.chart-card {
  padding: 12px 14px 14px;
  min-height: 168px;
  /* v68：轻微入场动画 —— 8 张卡同时出现会显得呆板，错开 40ms 有节奏感 */
  animation: card-in 0.34s cubic-bezier(0.22, 1, 0.36, 1) both;
  transition:
    transform 0.18s ease,
    border-color 0.18s ease;
}
.chart-card:hover {
  transform: translateY(-1px);
  border-color: var(--accent);
}
@keyframes card-in {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
/* 错峰：第 2..7 张依次延后，读起来像"依次落位"而不是"啪一下全出来" */
.chart-card:nth-child(2) {
  animation-delay: 0.04s;
}
.chart-card:nth-child(3) {
  animation-delay: 0.08s;
}
.chart-card:nth-child(4) {
  animation-delay: 0.12s;
}
.chart-card:nth-child(5) {
  animation-delay: 0.16s;
}
.chart-card:nth-child(6) {
  animation-delay: 0.2s;
}
.chart-card:nth-child(7) {
  animation-delay: 0.24s;
}

/* 尊重系统"减少动效"设置 */
@media (prefers-reduced-motion: reduce) {
  .chart-card {
    animation: none;
    transition: none;
  }
}
.span-4 {
  grid-column: span 4;
}
.span-12 {
  grid-column: span 12;
}
.span-8 {
  grid-column: span 8;
}
/* 窄屏：全部退回整行，避免卡片被挤成一条缝 */
@media (max-width: 1100px) {
  .span-4,
  .span-8 {
    grid-column: span 6;
  }
}
@media (max-width: 760px) {
  .chart-grid {
    grid-template-columns: 1fr;
    /* v72c：dense 会把卡片塞进 span-12 撑出的隐式列里，
       结果 480px 屏上三张 span-4 并排、中文逐字竖排 + 横向滚动条。 */
    grid-auto-flow: row;
    grid-auto-columns: minmax(0, 1fr);
    min-width: 0;
  }
  /* 原来只重置了 4/8，漏了 12 —— 1 列网格里 span 12 会造 11 个隐式列，
     这是看板在手机上挤成一团的直接原因。 */
  .span-4,
  .span-8,
  .span-12 {
    grid-column: span 1;
  }
}
/* 环图卡片：图居中，标题在上 */
.chart-card--center {
  display: flex;
  flex-direction: column;
}
.chart-card--center :deep(.dc) {
  margin: auto 0;
}
/* StatusBars 自带 .card，这里只需去掉它的外边距 */
.chart-card--flat {
  margin-bottom: 0;
}
</style>
