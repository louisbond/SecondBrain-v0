<script setup>
/**
 * 图谱规模（v47 抽出自 StockPanel）。
 *
 * StockPanel 原来把「素材总数 / 笔记总数 / 关联数 / AI 参与率」与
 * 「图谱规模」混在一张卡里 —— 前四项在四层与待补手稿卡里已经出现过，
 * 口径还不同源（notes vs items），同屏出现会变成自相矛盾的数字。
 *
 * 这里只留**别处看不到**的图谱维度：节点 / 关系 / 手稿 / 分区 / 标签。
 */
import { computed } from 'vue'

const props = defineProps({
  graph: { type: Object, default: () => ({}) }
})

const rows = computed(() => [
  { label: '图谱节点', value: Number(props.graph?.nodes) || 0, hint: '笔记与素材的节点总数' },
  { label: '关系', value: Number(props.graph?.edges) || 0, hint: '节点之间的连线数' },
  { label: '手稿', value: Number(props.graph?.manuscripts) || 0, hint: '带个人判断的笔记' },
  { label: '分区', value: Number(props.graph?.partitions) || 0, hint: '目录树里的分区数' },
  { label: '标签', value: Number(props.graph?.tags) || 0, hint: '打过的标签数' }
])

const max = computed(() => Math.max(1, ...rows.value.map((r) => r.value)))
</script>

<template>
  <div class="card gc">
    <div class="card-title"><span>⊛</span> 图谱规模</div>
    <div v-for="r in rows" :key="r.label" class="gc-row">
      <div class="gc-head">
        <span>{{ r.label }}</span>
        <b>{{ r.value }}</b>
      </div>
      <div class="gc-track">
        <div class="gc-fill" :style="{ width: (r.value / max) * 100 + '%' }"></div>
      </div>
      <div class="gc-hint">{{ r.hint }}</div>
    </div>
  </div>
</template>

<style scoped>
.gc {
  padding: 12px 14px 14px;
  min-height: 168px;
}
.gc-row {
  margin-bottom: 7px;
}
.gc-row:last-child {
  margin-bottom: 0;
}
.gc-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-muted);
  margin-bottom: 3px;
}
.gc-head b {
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
.gc-track {
  height: 6px;
  border-radius: var(--radius-xs);
  background: var(--bg-input);
  overflow: hidden;
}
.gc-fill {
  height: 100%;
  border-radius: var(--radius-xs);
  background: var(--accent);
  transition: width 0.35s ease;
}
.gc-hint {
  margin-top: 2px;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}
</style>
