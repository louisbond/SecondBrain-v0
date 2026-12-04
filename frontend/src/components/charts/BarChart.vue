<script setup>
/**
 * 柱状图（v68 看板用，v69 修横向拉伸）。
 *
 * 项目零第三方依赖（打包体积 + 离线可用），所以用 SVG 手绘。
 * 和 HBarChart 的区别：那个是**横向**条（适合"名称较长、条目少"），
 * 这个是**纵向**柱（适合"按时间/类别等距分布、看走势与对比"）。
 *
 * v69 修的坑：以前 viewBox 固定 320 宽 + preserveAspectRatio="none"，
 * 卡片实际 860px 宽时整张图被横向拉伸 2.7 倍——柱子变成大色块，
 * 文字也被拉宽并被裁掉（"11-15" 显示成 "11-1"）。
 * 现在用 ResizeObserver 量容器真实宽度当 viewBox 宽度，1 单位 = 1 像素，
 * 不再变形，标签也不会被切。
 *
 * 用法：
 *   <BarChart :items="[{label:'周一', value:3}, ...]" unit="条" />
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({
  items: { type: Array, default: () => [] },
  unit: { type: String, default: '' },
  /** 柱色，默认用主色 */
  color: { type: String, default: '' },
  emptyText: { type: String, default: '暂无数据' },
  /** 图高（不含标签） */
  height: { type: Number, default: 110 },
  /** 单柱最大宽度：柱子太胖会显得笨重，周数据这种少量点尤其明显 */
  maxBarWidth: { type: Number, default: 46 }
})

const wrap = ref(null)
/** 容器实测宽度（px）。0 时用兜底值，首帧不至于算不出几何。 */
const boxW = ref(0)

let ro = null
onMounted(() => {
  if (!wrap.value || typeof ResizeObserver === 'undefined') return
  ro = new ResizeObserver((entries) => {
    const w = entries[0]?.contentRect?.width || 0
    if (w > 0) boxW.value = Math.round(w)
  })
  ro.observe(wrap.value)
  boxW.value = Math.round(wrap.value.getBoundingClientRect().width) || 0
})
onBeforeUnmount(() => {
  ro?.disconnect()
  ro = null
})

/** viewBox 宽度：有实测就用实测，否则给个常见的卡片内宽兜底。 */
const vbW = computed(() => boxW.value || 620)

const max = computed(() => Math.max(1, ...props.items.map((i) => Number(i.value) || 0)))

/** 每根柱的几何。宽度按容器真实宽度切分，柱宽再夹一个上限。 */
const bars = computed(() => {
  const n = Math.max(1, props.items.length)
  const W = vbW.value
  const gap = n > 14 ? 3 : 10
  const slot = (W - gap * (n - 1)) / n
  const w = Math.min(props.maxBarWidth, slot)
  return props.items.map((it, i) => {
    const v = Number(it.value) || 0
    const h = Math.max(v > 0 ? 2 : 0, Math.round((v / max.value) * props.height))
    return {
      // 柱在各自 slot 里居中，少量数据时不会贴边
      x: i * (slot + gap) + (slot - w) / 2,
      y: props.height - h,
      w,
      h,
      v,
      label: String(it.label ?? ''),
      color: it.color || props.color || 'var(--accent)'
    }
  })
})

/** 标签抽稀：每个标签至少占 46px 才不会糊在一起，宽了就不用抽。 */
const labelStep = computed(() => {
  const n = bars.value.length
  if (!n) return 1
  return Math.max(1, Math.ceil((n * 46) / vbW.value))
})
</script>

<template>
  <div ref="wrap" class="bc">
    <div v-if="!items.length" class="bc-empty">{{ emptyText }}</div>
    <svg v-else :viewBox="`0 0 ${vbW} ${height + 24}`" class="bc-svg">
      <!-- 基线 -->
      <line :x1="0" :y1="height" :x2="vbW" :y2="height" stroke="var(--border)" stroke-width="1" />
      <g v-for="(b, i) in bars" :key="i">
        <rect :x="b.x" :y="b.y" :width="b.w" :height="b.h" rx="3" :fill="b.color" class="bc-bar">
          <title>{{ b.label }}：{{ b.v }}{{ unit }}</title>
        </rect>
        <!-- 数值：只在柱子够高时画，否则挤在基线附近看不清 -->
        <text v-if="b.h > 14" :x="b.x + b.w / 2" :y="b.y - 5" class="bc-val" text-anchor="middle">
          {{ b.v }}
        </text>
        <text
          v-if="i % labelStep === 0"
          :x="b.x + b.w / 2"
          :y="height + 16"
          class="bc-lb"
          text-anchor="middle"
        >
          {{ b.label }}
        </text>
      </g>
    </svg>
  </div>
</template>

<style scoped>
.bc {
  width: 100%;
}
.bc-empty {
  padding: 28px 8px;
  text-align: center;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.bc-svg {
  width: 100%;
  height: auto;
  display: block;
  overflow: visible;
}
.bc-bar {
  transition:
    opacity 0.16s ease,
    filter 0.16s ease;
}
.bc-bar:hover {
  opacity: 0.82;
}
.bc-val {
  font-size: calc(10px * var(--fs-scale, 1));
  fill: var(--text-dim);
  font-variant-numeric: tabular-nums;
}
.bc-lb {
  font-size: calc(9.5px * var(--fs-scale, 1));
  fill: var(--text-dim);
}
</style>
