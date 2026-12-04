<script setup>
/**
 * 双链候选浮层。
 *
 * 只负责渲染与派发事件；键盘上下选择在 MarkdownEditor 里处理
 * （浮层内的按钮不能抢焦点，否则光标离开正文，插入位置就丢了）。
 */
defineProps({
  open: { type: Boolean, default: false },
  left: { type: Number, default: 0 },
  top: { type: Number, default: 0 },
  items: { type: Array, default: () => [] },
  active: { type: Number, default: 0 },
  // v71ad：note=引用 / embed=嵌入 / tag=添加标签，同一浮层三种插入形态
  mode: { type: String, default: 'note' }
})

const emit = defineEmits(['choose', 'hover'])

/** 层级 → 角标（与 stageHints 的三层口径一致）。 */
const LEVEL_LABEL = { inbox: 'A', processed: 'B', note: 'C' }
</script>

<template>
  <div v-if="open" class="sb-picker" :style="{ left: left + 'px', top: top + 'px' }">
    <div class="sb-picker-head">
      {{ mode === 'tag' ? '添加标签' : mode === 'embed' ? '嵌入内容' : '引用笔记' }}
      <span class="sb-picker-hint">↑↓ 选择 · Enter 插入 · Esc 关闭</span>
    </div>
    <div v-if="!items.length" class="sb-picker-empty">
      {{ mode === 'tag' ? '词表里没有匹配的标签' : '没有匹配的笔记' }}
    </div>
    <button
      v-for="(item, i) in items"
      :key="item.note_path || item.name || item.title"
      class="sb-picker-item"
      :class="{ active: i === active }"
      @mousedown.prevent="emit('choose', item)"
      @mouseenter="emit('hover', i)"
    >
      <span class="sb-picker-title">{{ item.title }}</span>
      <!-- v69d：三层都要标对。以前只有 note→C、其余全算 B，
           A 层（inbox）的原文被错标成 B 层，引用时看不出引用的是半成品。 -->
      <span class="sb-picker-level">
        {{ mode === 'tag' ? `${item.count || 0} 篇` : LEVEL_LABEL[item.level] || 'B' }}
      </span>
    </button>
  </div>
</template>

<style scoped>
.sb-picker {
  position: absolute;
  z-index: 40;
  width: 280px;
  max-height: 260px;
  overflow-y: auto;
  background: var(--bg-elevated);
  border: 1px solid var(--border-light);
  border-radius: var(--radius);
  box-shadow: 0 12px 28px rgba(0, 0, 0, 0.45);
  padding: 4px;
}

.sb-picker-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  padding: 4px 8px 6px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-muted);
}

.sb-picker-hint {
  color: var(--text-dim);
  font-size: calc(10.5px * var(--fs-scale, 1));
}

.sb-picker-empty {
  padding: 10px 8px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim);
}

.sb-picker-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--text);
  font-size: calc(12.5px * var(--fs-scale, 1));
  text-align: left;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.sb-picker-item.active {
  background: var(--accent-soft);
}

.sb-picker-title {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sb-picker-level {
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  border: 1px solid var(--border);
  border-radius: var(--radius-xs);
  padding: 0 4px;
}
</style>
