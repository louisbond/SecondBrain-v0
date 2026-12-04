<script setup>
/**
 * 横向条形图（v47 看板用）。
 *
 * 为什么自己画：项目零第三方依赖（打包体积 + 离线可用），
 * 而这一批图只需要「一排标签 + 长度条 + 数值」，用 SVG 二十行就够，
 * 不值得引 chart.js 那 200KB。
 *
 * 用法：
 *   <HBarChart :items="[{label:'抖音', value:12}, ...]" unit="条" />
 */
import { computed } from 'vue'

const props = defineProps({
  items: { type: Array, default: () => [] },
  /** 数值后缀，如「条」「篇」 */
  unit: { type: String, default: '' },
  /** 是否按最大值归一（true = 最长条占满，适合比较；false = 按总和占比） */
  normalize: { type: Boolean, default: true },
  /** 空态文案 */
  emptyText: { type: String, default: '暂无数据' }
})

const max = computed(() => {
  const vs = props.items.map((i) => Number(i.value) || 0)
  return Math.max(1, ...vs)
})

const total = computed(() => props.items.reduce((s, i) => s + (Number(i.value) || 0), 0))

function widthOf(v) {
  const n = Number(v) || 0
  if (!n) return 0
  if (props.normalize) return Math.max(2, Math.round((n / max.value) * 100))
  return total.value ? Math.max(2, Math.round((n / total.value) * 100)) : 0
}

function pctOf(v) {
  const n = Number(v) || 0
  if (!total.value) return '0%'
  return Math.round((n / total.value) * 100) + '%'
}
</script>

<template>
  <div class="hb">
    <div v-for="(it, i) in items" :key="i" class="hb-row">
      <span class="hb-label" :title="it.label">{{ it.label }}</span>
      <span class="hb-track">
        <span class="hb-fill" :style="{ width: widthOf(it.value) + '%' }" />
      </span>
      <span class="hb-value mono">{{ it.value }}{{ unit }}</span>
      <span class="hb-pct dim">{{ pctOf(it.value) }}</span>
    </div>
    <div v-if="!items.length" class="dim hb-empty">{{ emptyText }}</div>
  </div>
</template>

<style scoped>
.hb {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.hb-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.hb-label {
  flex: none;
  width: 92px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.hb-track {
  flex: 1;
  min-width: 0;
  height: 8px;
  border-radius: var(--radius-xs);
  background: var(--bg-input);
  overflow: hidden;
}
.hb-fill {
  display: block;
  height: 100%;
  border-radius: var(--radius-xs);
  background: linear-gradient(
    90deg,
    var(--accent),
    color-mix(in srgb, var(--accent) 55%, transparent)
  );
  transition: width 0.35s ease;
}
.hb-value {
  flex: none;
  width: 52px;
  text-align: right;
  color: var(--text);
  font-size: calc(11px * var(--fs-scale, 1));
}
.hb-pct {
  flex: none;
  width: 34px;
  text-align: right;
  font-size: calc(10.5px * var(--fs-scale, 1));
}
.hb-empty {
  padding: 12px 2px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  /* v72c：空态文字在窄卡里逐字竖排，很难读 */
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
/* v72c：手机窄屏收缩固定宽子项，避免 92+52+34+gap 撑破卡片 */
@media (max-width: 480px) {
  .hb-row {
    gap: 6px;
  }
  .hb-label {
    width: 72px;
  }
  .hb-value {
    width: 44px;
  }
  .hb-pct {
    width: 30px;
  }
}
</style>
