<script setup>
/**
 * 环形图（v47 看板用）。
 *
 * 单值模式（只有一个数）→ 画成「进度环」，中间显示百分比；
 * 多段模式 → 画成占比环，下方带图例。
 *
 * 用 SVG 的 stroke-dasharray 画弧：不依赖 canvas，缩放不失真，
 * 也不需要引第三方图表库。
 */
import { computed } from 'vue'

const props = defineProps({
  /** [{label, value, color?}] */
  items: { type: Array, default: () => [] },
  /** 环直径（px） */
  size: { type: Number, default: 120 },
  /** 环线宽 */
  thickness: { type: Number, default: 12 },
  /** 单值模式的中心大字（不传则显示百分比） */
  centerText: { type: String, default: '' },
  /** 中心小字 */
  centerSub: { type: String, default: '' }
})

const total = computed(() => props.items.reduce((s, i) => s + (Number(i.value) || 0), 0))
const only = computed(() => (props.items.length === 1 ? props.items[0] : null))

/** 环的半径与周长（SVG 坐标） */
const r = computed(() => (props.size - props.thickness) / 2)
const C = computed(() => 2 * Math.PI * r.value)

const PALETTE = ['#4f9cf9', '#35c48e', '#f5a524', '#e8657f', '#8b6cf0', '#22b8cf', '#f97316']

/** 每一段：dash 长度与偏移量 */
const arcs = computed(() => {
  const t = total.value || 1
  let acc = 0
  return props.items.map((it, i) => {
    const v = Number(it.value) || 0
    const frac = v / t
    const len = frac * C.value
    const seg = {
      len,
      // 从 12 点方向开始画：整体旋转 -90°
      offset: -acc * C.value,
      color: it.color || PALETTE[i % PALETTE.length],
      label: it.label,
      value: v,
      pct: Math.round(frac * 100)
    }
    acc += frac
    return seg
  })
})
</script>

<template>
  <div class="dc">
    <svg :width="size" :height="size" :viewBox="`0 0 ${size} ${size}`" class="dc-svg">
      <g :transform="`rotate(-90 ${size / 2} ${size / 2})`">
        <!-- 底环 -->
        <circle
          :cx="size / 2"
          :cy="size / 2"
          :r="r"
          fill="none"
          stroke="var(--bg-input)"
          :stroke-width="thickness"
        />
        <!-- 数据段 -->
        <circle
          v-for="(a, i) in arcs"
          :key="i"
          :cx="size / 2"
          :cy="size / 2"
          :r="r"
          fill="none"
          :stroke="a.color"
          :stroke-width="thickness"
          :stroke-dasharray="`${a.len} ${C - a.len}`"
          :stroke-dashoffset="a.offset"
          stroke-linecap="butt"
        />
      </g>
      <!-- 中心文字 -->
      <text
        :x="size / 2"
        :y="size / 2 - 2"
        text-anchor="middle"
        dominant-baseline="middle"
        class="dc-main"
      >
        {{ centerText || (only ? Math.round((only.value || 0) * 100) + '%' : total) }}
      </text>
      <text v-if="centerSub" :x="size / 2" :y="size / 2 + 16" text-anchor="middle" class="dc-sub">
        {{ centerSub }}
      </text>
    </svg>

    <!-- 图例（多段时） -->
    <div v-if="items.length > 1" class="dc-legend">
      <span v-for="(a, i) in arcs" :key="i" class="dc-lg">
        <i :style="{ background: a.color }"></i>
        {{ a.label }} <b class="mono">{{ a.value }}</b>
      </span>
    </div>
  </div>
</template>

<style scoped>
.dc {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}
.dc-svg {
  flex: none;
}
.dc-main {
  fill: var(--text);
  font-size: calc(17px * var(--fs-scale, 1));
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.dc-sub {
  fill: var(--text-dim);
  font-size: calc(9.5px * var(--fs-scale, 1));
}
.dc-legend {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 4px 10px;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.dc-lg {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.dc-lg i {
  width: 7px;
  height: 7px;
  border-radius: 2px;
  display: inline-block;
}
.dc-lg b {
  color: var(--text);
  font-weight: 600;
}
</style>
