<script setup>
/**
 * 看板 · 待补手稿侧栏卡（v46 从 StatsView 抽出）。
 *
 * 抽出的原因：StatsView 加完四层 / 适配 / 本地模型三块后到 228 行，
 * 超过页面主壳的行数上限 —— 主壳只该做编排。
 *
 * 内容是原来那 4 张统计卡里唯一不与「四层」重复的一项：
 * 入库了但没写自己判断的篇数，附带 AI 参与率与关联数。
 */
defineProps({
  /** 待补手稿篇数 */
  missing: { type: Number, default: 0 },
  /** 笔记总数 */
  notes: { type: Number, default: 0 },
  /** AI 参与率（0–1 小数） */
  coverage: { type: Number, default: 0 },
  /** 双向链接总数 */
  links: { type: Number, default: 0 }
})

// `coverage` prop 保留（父组件还在传），但 v68 起不再展示百分比。
</script>

<template>
  <div class="card side-note">
    <div class="card-title"><span>✍</span> 待补手稿</div>
    <div class="side-num">{{ missing }}</div>
    <div class="dim side-desc">共 {{ notes }} 篇笔记里，入库了但没写自己的判断</div>
    <!-- v68：去掉「AI 参与率」（已独立成「AI 工作流」卡，这里重复且口径不同会打架） -->
    <div class="side-meta dim">关联 {{ links }} 条</div>
  </div>
</template>

<style scoped>
.side-note {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.side-num {
  font-size: calc(28px * var(--fs-scale, 1));
  font-weight: 650;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
.side-desc {
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
}
.side-meta {
  margin-top: auto;
  font-size: calc(10.5px * var(--fs-scale, 1));
  padding-top: 8px;
}
</style>
