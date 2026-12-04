<script setup>
/**
 * 知识库树的多选工具栏（v71aa）。
 *
 * 拆出来的原因：`FileTreeFourLayers.vue` 所在目录有结构红线额度，
 * 塞进多选工具栏后超了 71 行。这个工具栏是自洽的一块 UI
 * （开关 + 全选 + 计数 + 批量删除），独立成组件最自然。
 *
 * 纯受控组件：状态全由 `useTreeSelection` 持有，这里只渲染 + 发事件。
 */
const props = defineProps({
  multiMode: { type: Boolean, default: false },
  allChecked: { type: Boolean, default: false },
  checkedCount: { type: Number, default: 0 },
  totalFiles: { type: Number, default: 0 },
  busy: { type: Boolean, default: false }
})

const emit = defineEmits(['toggle-mode', 'toggle-all', 'remove'])
</script>

<template>
  <div class="ft4-tools">
    <button
      class="btn ghost xs"
      :class="{ on: props.multiMode }"
      :title="props.multiMode ? '退出多选' : '勾选多个文件批量删除'"
      @click="emit('toggle-mode', !props.multiMode)"
    >
      {{ props.multiMode ? '完成' : '多选' }}
    </button>
    <template v-if="props.multiMode">
      <button class="btn ghost xs" :disabled="!props.totalFiles" @click="emit('toggle-all')">
        {{ props.allChecked ? '清空' : '全选' }}
      </button>
      <span class="dim ft4-selcount">{{ props.checkedCount }} 已选</span>
      <button
        class="btn ghost xs danger"
        :disabled="!props.checkedCount || props.busy"
        @click="emit('remove')"
      >
        {{ props.busy ? '删除中…' : `删除 ${props.checkedCount} 个` }}
      </button>
    </template>
  </div>
</template>

<style scoped>
.ft4-tools {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 6px 5px;
  flex: none;
}
.ft4-tools .btn.xs {
  font-size: calc(11px * var(--fs-scale, 1));
  padding: 2px 7px;
  line-height: 1.5;
}
.ft4-tools .btn.on {
  border-color: var(--accent);
  color: var(--accent);
  background: color-mix(in srgb, var(--accent, #6c8cff) 14%, transparent);
}
.ft4-tools .danger {
  color: var(--danger);
}
.ft4-selcount {
  font-size: calc(11px * var(--fs-scale, 1));
  margin-left: auto;
}
</style>
