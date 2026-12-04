<script setup>
/**
 * 采集 / 入库趋势折线。
 *
 * 纯 SVG，不引图表库：两条线、无交互，引一个 200KB 的依赖不值得。
 * 序列已由后端按天补齐，这里只做坐标映射；全 0 时把峰值钳到 1，避免除零。
 */
import { computed } from 'vue'

const props = defineProps({
  series: { type: Array, default: () => [] },
  start: { type: String, default: '' },
  end: { type: String, default: '' }
})

const chart = computed(() => {
  const W = 640
  const H = 130
  const pad = 8
  const rows = props.series
  if (!rows.length) return { W, H, collected: '', reviewed: '', max: 0 }

  const max = Math.max(1, ...rows.map((r) => Math.max(r.collected, r.reviewed)))
  const step = rows.length > 1 ? (W - pad * 2) / (rows.length - 1) : 0
  const y = (v) => H - pad - (v / max) * (H - pad * 2)
  const line = (key) =>
    rows
      .map((r, i) => `${i === 0 ? 'M' : 'L'}${(pad + i * step).toFixed(1)},${y(r[key]).toFixed(1)}`)
      .join(' ')

  return { W, H, collected: line('collected'), reviewed: line('reviewed'), max }
})
</script>

<template>
  <div class="card">
    <div class="card-title">
      采集与入库趋势
      <span class="legend"><i class="dot blue"></i>采集 <i class="dot green"></i>入库</span>
      <span class="dim small">峰值 {{ chart.max }}/天</span>
    </div>
    <svg :viewBox="`0 0 ${chart.W} ${chart.H}`" class="spark" preserveAspectRatio="none">
      <line
        v-for="n in 3"
        :key="n"
        :x1="0"
        :x2="chart.W"
        :y1="chart.H - 8 - (n - 1) * 44"
        :y2="chart.H - 8 - (n - 1) * 44"
        class="grid"
      />
      <path :d="chart.collected" class="line blue" />
      <path :d="chart.reviewed" class="line green" />
    </svg>
    <div class="x-axis">
      <span>{{ start }}</span>
      <span>{{ end }}</span>
    </div>
  </div>
</template>

<style scoped>
.card {
  margin-bottom: 0;
}

.card-title {
  font-size: calc(13px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text-muted);
  letter-spacing: 0.6px;
  margin: 0 0 12px;
  display: flex;
  align-items: center;
  gap: 8px;
}

.legend {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
  font-size: calc(11.5px * var(--fs-scale, 1));
  font-weight: 400;
  color: var(--text-dim);
}

.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  display: inline-block;
}

.dot.blue {
  background: var(--accent);
}

.dot.green {
  background: var(--human);
}

.dim {
  color: var(--text-dim);
}

.small {
  font-size: calc(11.5px * var(--fs-scale, 1));
  font-weight: 400;
}

.spark {
  width: 100%;
  height: 140px;
  display: block;
}

.grid {
  stroke: var(--border);
  stroke-width: 1;
  opacity: 0.5;
}

.line {
  fill: none;
  stroke-width: 2;
  stroke-linejoin: round;
  stroke-linecap: round;
}

.line.blue {
  stroke: var(--accent);
}

.line.green {
  stroke: var(--human);
}

.x-axis {
  display: flex;
  justify-content: space-between;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  margin-top: 4px;
}
</style>
