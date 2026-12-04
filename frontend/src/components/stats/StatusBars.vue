<script setup>
/**
 * 素材状态分档：把八个内部状态收敛成四档 + other。
 *
 * other 恒显示（即使是 0），因为它是「有未登记状态」的唯一信号 ——
 * 藏起来的话，以后新增状态会被静默吞掉，总量对不上也看不出来。
 */
import { computed } from 'vue'

const props = defineProps({
  groups: { type: Object, default: () => ({}) }
})

const META = [
  { key: 'in_flight', label: '在途', cls: 'run', hint: '排队 / 抓取 / AI 生成中' },
  { key: 'waiting', label: '待处理', cls: 'wait', hint: '未入 A 层 / 已入 A 层未加工 / 待核准' },
  // done 档只含 reviewed（B 层已落盘）。采集的 raw_ready 是 A 层，在 waiting 档，
  // 所以这里必须写明「B 层」，否则和采集区的「已入 A 层」听起来是同一件事。
  { key: 'done', label: '已入 B 层', cls: 'done', hint: '核准完成，摘要已写入 02_Processed' },
  { key: 'failed', label: '失败', cls: 'fail', hint: '抓取或 AI 失败，可重试' },
  { key: 'other', label: '其它', cls: 'other', hint: '未登记的状态' }
]

const rows = computed(() =>
  META.map((meta) => {
    const bucket = props.groups[meta.key] || {}
    return {
      ...meta,
      total: Object.values(bucket).reduce((sum, n) => sum + n, 0),
      detail: Object.entries(bucket)
    }
  })
)

const max = computed(() => Math.max(1, ...rows.value.map((r) => r.total)))
</script>

<template>
  <div class="card">
    <div class="card-title">素材状态分档</div>
    <div v-for="row in rows" :key="row.key" class="grow">
      <div class="grow-head">
        <span>{{ row.label }}</span>
        <span class="grow-num">{{ row.total }}</span>
      </div>
      <div class="grow-track">
        <div
          class="grow-fill"
          :class="row.cls"
          :style="{ width: (row.total / max) * 100 + '%' }"
        ></div>
      </div>
      <div v-if="row.detail.length" class="grow-detail">
        <span v-for="[name, n] in row.detail" :key="name">{{ name }} {{ n }}</span>
      </div>
      <div v-else class="grow-detail">{{ row.hint }}</div>
    </div>
  </div>
</template>

<style scoped>
.card {
  margin-bottom: 0;
  background: var(--bg-panel);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 16px;
}

.card-title {
  font-size: calc(13px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text-muted);
  letter-spacing: 0.6px;
  margin: 0 0 12px;
}

.grow {
  margin-bottom: 12px;
}

.grow-head {
  display: flex;
  justify-content: space-between;
  font-size: calc(12.5px * var(--fs-scale, 1));
  color: var(--text-muted);
  margin-bottom: 4px;
}

.grow-num {
  font-variant-numeric: tabular-nums;
  color: var(--text);
}

.grow-track {
  height: 7px;
  border-radius: var(--radius-xs);
  background: var(--bg-input);
  overflow: hidden;
}

.grow-fill {
  height: 100%;
  border-radius: var(--radius-xs);
  transition: width 0.35s ease;
}

.grow-fill.run {
  background: var(--accent);
}

.grow-fill.wait {
  background: var(--warn);
}

.grow-fill.done {
  background: var(--human);
}

.grow-fill.fail {
  background: var(--danger);
}

.grow-fill.other {
  background: var(--text-dim);
}

.grow-detail {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 4px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
}
</style>
