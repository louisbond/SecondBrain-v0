<script setup>
/**
 * 编辑器顶栏：模式切换 / 大纲 / 插入链接 / 字数 / 保存。
 *
 * 从 MarkdownEditor 拆出（原组件 669 行，超过仓库 500 行棘轮）。
 * 纯展示：所有状态由父组件持有。
 */
defineProps({
  mode: { type: String, default: 'ir' },
  modes: { type: Array, default: () => [] },
  outline: { type: Boolean, default: false },
  chars: { type: Number, default: 0 },
  minutes: { type: Number, default: 1 },
  readonly: { type: Boolean, default: false },
  /** v67：正在上传插入的文件（按钮置灰，避免连点上传两次） */
  uploading: { type: Boolean, default: false },
  /** v71ad：当前是精简（移动端）工具栏 */
  mobileTools: { type: Boolean, default: false }
})

const emit = defineEmits([
  'set-mode',
  'toggle-outline',
  'insert-link',
  'insert-file',
  'toggle-tools',
  'save'
])
</script>

<template>
  <div class="sb-editor-bar">
    <div class="sb-modes">
      <button
        v-for="m in modes"
        :key="m.key"
        class="sb-mode"
        :class="{ active: mode === m.key }"
        :disabled="readonly"
        @click="emit('set-mode', m.key)"
      >
        {{ m.label }}
      </button>
    </div>
    <button
      class="sb-icon"
      :class="{ active: outline }"
      title="大纲（Ctrl+Shift+O）"
      @click="emit('toggle-outline')"
    >
      ☰
    </button>
    <button class="sb-icon" title="插入笔记链接（Ctrl+K）" @click="emit('insert-link')">⛓</button>
    <!-- v67：插入文件（图片嵌入 / 其它文件给链接），所有编辑模式都有 -->
    <button
      class="sb-icon"
      :disabled="readonly || uploading"
      :title="uploading ? '上传中…' : '插入文件（图片会嵌入，其它文件给链接）'"
      @click="emit('insert-file')"
    >
      {{ uploading ? '◷' : '⊞' }}
    </button>
    <!-- v71ad：工具栏档位切换（Vditor 工具栏只在构造时生成，切换要重建实例） -->
    <button
      class="sb-icon"
      :class="{ active: mobileTools }"
      :title="mobileTools ? '当前精简工具栏 · 点击恢复完整 20 项' : '设置移动端工具栏（精简）'"
      @click="emit('toggle-tools')"
    >
      ⚙
    </button>
    <span class="sb-stat">{{ chars }} 字 · 约 {{ minutes }} 分钟</span>
    <button class="sb-save" title="保存（Ctrl+S）" @click="emit('save')">保存</button>
  </div>
</template>

<style scoped>
.sb-editor-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.sb-modes {
  display: flex;
  gap: 2px;
  padding: 2px;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: 999px;
}

.sb-mode {
  border: 0;
  background: transparent;
  color: var(--text-muted);
  font-size: calc(12px * var(--fs-scale, 1));
  /* 26px = 紧凑控件档，与旁边 26×26 图标钮齐平 */
  display: inline-flex;
  align-items: center;
  min-height: var(--ctrl-h-sm, 26px);
  padding: 2px 10px;
  border-radius: 999px;
  cursor: pointer;
}

.sb-mode.active {
  background: var(--accent-soft);
  color: var(--accent);
}

.sb-icon {
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-muted);
  font-size: calc(14px * var(--fs-scale, 1));
  width: 26px;
  height: 26px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.sb-icon:hover,
.sb-icon.active {
  border-color: var(--border);
  color: var(--text);
}

.sb-stat {
  margin-left: auto;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
}

.sb-save {
  border: 1px solid var(--accent-border);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: calc(12px * var(--fs-scale, 1));
  display: inline-flex;
  align-items: center;
  min-height: var(--ctrl-h-sm, 26px);
  padding: 2px 12px;
  border-radius: 999px;
  cursor: pointer;
}
</style>
