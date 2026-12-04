<script setup>
/**
 * 阶段刻度尺（v68 从 GlobalTaskBar 抽出）。
 *
 * 六道工序一排小刻度，当前那段高亮 —— "一眼看出走到第几步"。
 * 抽出的原因：GlobalTaskBar 加完任务计时后到 511 行，超了前端 500 行棘轮。
 * 这块是纯展示（输入 stages + 当前索引），没有状态，最适合搬出去。
 */

defineProps({
  stages: { type: Array, default: () => [] },
  /** 当前阶段序号（0 起）；-1 表示还没开始 */
  index: { type: Number, default: -1 },
  /** 当前阶段名称（无障碍用） */
  label: { type: String, default: '' }
})
</script>

<template>
  <ol class="gtb-steps" :aria-label="`当前阶段：${label}`">
    <li
      v-for="(st, i) in stages"
      :key="st.key"
      class="gtb-step"
      :class="{ done: index > i, now: index === i, ahead: index < i }"
      :title="st.label"
    >
      <span class="gtb-tick"></span>
      <span class="gtb-step-label">{{ st.short }}</span>
    </li>
  </ol>
</template>

<style scoped>
.gtb-steps {
  display: flex;
  align-items: center;
  gap: 0;
  margin: 0;
  padding: 0;
  list-style: none;
  flex: 0 1 auto;
  min-width: 0;
}

/* 每一格等宽排列，刻度线在格内左侧 —— 连起来就是一把尺 */
.gtb-step {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0 0 0 6px;
  font-size: calc(10.5px * var(--fs-scale, 1));
  line-height: 1;
  color: var(--text-dim);
  white-space: nowrap;
}

.gtb-tick {
  width: 1px;
  height: 9px;
  background: var(--border);
  flex: none;
}

.gtb-step.done .gtb-tick {
  background: var(--accent);
  opacity: 0.55;
}
.gtb-step.done .gtb-step-label {
  color: var(--text-dim);
  opacity: 0.85;
}

/* 当前阶段：刻度加粗变亮 + 标签着色，余光可辨 */
.gtb-step.now .gtb-tick {
  width: 2px;
  height: 13px;
  background: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-soft);
}
.gtb-step.now .gtb-step-label {
  color: var(--accent);
  font-weight: 650;
}

.gtb-step.ahead .gtb-step-label {
  opacity: 0.55;
}

@media (prefers-reduced-motion: no-preference) {
  .gtb-step .gtb-tick {
    transition:
      height 0.2s ease,
      background-color 0.2s ease,
      box-shadow 0.2s ease;
  }
  .gtb-step .gtb-step-label {
    transition: color 0.2s ease;
  }
}

@media (max-width: 1100px) {
  .gtb-step-label {
    display: none;
  }
  .gtb-step {
    padding-left: 4px;
  }
}
</style>
