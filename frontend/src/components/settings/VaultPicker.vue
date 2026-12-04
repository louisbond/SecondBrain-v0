<script setup>
/**
 * Vault 路径组合框（v71af）。
 *
 * 为什么不用原生 <datalist>：它会按输入框当前值过滤候选，切到新库后
 * 下拉里只剩这一个 —— 用户说「添加完新的旧的怎么没了，切换很鸡肋」。
 * 这里自己画菜单：不管输入框当前是什么，历史库始终全部列出。
 *
 * 纯受控组件：值由父组件持有，选中历史库只发事件，不自己改配置。
 */
import { onBeforeUnmount, onMounted, ref } from 'vue'

defineProps({
  modelValue: { type: String, default: '' },
  paths: { type: Array, default: () => [] }
})

const emit = defineEmits(['update:modelValue', 'choose', 'submit'])

const open = ref(false)
const box = ref(null)
// v73：收敛两条语句为一个方法，避免 Prettier 拆成 Vue 无法编译的多行
const choosePath = (p) => {
  open.value = false
  emit('choose', p)
}

function onDocClick(e) {
  if (box.value && !box.value.contains(e.target)) open.value = false
}

onMounted(() => document.addEventListener('click', onDocClick))
onBeforeUnmount(() => document.removeEventListener('click', onDocClick))
</script>

<template>
  <div ref="box" class="vault-combo-wrap">
    <input
      :value="modelValue"
      class="vault-combo"
      type="text"
      spellcheck="false"
      placeholder="vault 根目录（点右侧箭头选历史库，或直接粘贴路径）"
      title="点箭头展开全部历史库；手动粘贴路径后按 Enter 切换"
      @input="emit('update:modelValue', $event.target.value)"
      @keydown.enter.prevent="emit('submit')"
      @focus="open = true"
    />
    <button
      type="button"
      class="vault-caret"
      :title="open ? '收起历史库' : '展开全部历史库'"
      @click.stop="open = !open"
    >
      ▾
    </button>
    <div v-if="open" class="vault-menu">
      <div class="vault-menu-head">历史库 · {{ paths.length }} 个</div>
      <button
        v-for="p in paths"
        :key="p"
        type="button"
        class="vault-menu-item"
        :class="{ active: p === modelValue }"
        :title="p"
        @click.stop="choosePath(p)"
      >
        {{ p }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.vault-combo-wrap {
  position: relative;
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
}
.vault-combo {
  flex: 1;
  min-width: 0;
  padding-right: 30px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.vault-caret {
  position: absolute;
  right: 2px;
  top: 50%;
  transform: translateY(-50%);
  border: 0;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 2px 6px;
}
.vault-caret:hover {
  color: var(--accent);
}
.vault-menu {
  position: absolute;
  z-index: 30;
  top: calc(100% + 4px);
  left: 0;
  right: 0;
  max-height: 240px;
  overflow-y: auto;
  padding: 4px;
  border: 1px solid var(--border-light);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  box-shadow: 0 12px 28px rgba(0, 0, 0, 0.45);
}
.vault-menu-head {
  padding: 3px 8px 6px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.vault-menu-item {
  display: block;
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--text);
  text-align: left;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.vault-menu-item:hover,
.vault-menu-item.active {
  background: var(--accent-soft);
  color: var(--accent);
}
</style>
