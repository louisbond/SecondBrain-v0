<script setup>
/**
 * 通用路径输入（v58）：**浏览按钮为主，输入框为备选**。
 *
 * 用户明确要求：「输入路径一般是备选，喜欢打开文件管理器选，软件中类似的都要改」。
 * 所以组件把「浏览」按钮放在最显眼的位置（且默认 autofocus 不到输入框），
 * 手输保留给粘贴路径 / 无图形环境等场景。
 */
import { ref } from 'vue'
import { settingsApi } from '../api/client'

const props = defineProps({
  modelValue: { type: String, default: '' },
  mode: { type: String, default: 'dir' },        // dir | file
  title: { type: String, default: '选择路径' },
  filter: { type: String, default: '' },
  placeholder: { type: String, default: '' },
  disabled: { type: Boolean, default: false }
})
const emit = defineEmits(['update:modelValue', 'picked'])
const picking = ref(false)
const err = ref('')

async function browse() {
  if (picking.value) return
  picking.value = true
  err.value = ''
  try {
    const d = await settingsApi.pickPath({
      mode: props.mode,
      title: props.title,
      filter: props.filter,
      remember_vault: false
    })
    if (d.cancelled) return
    if (!d.ok) throw new Error(d.error || '选择失败')
    emit('update:modelValue', d.path)
    emit('picked', d.path)
  } catch (e) {
    err.value = String(e.message || e).slice(0, 120)
  } finally {
    picking.value = false
  }
}
</script>

<template>
  <div class="path-field" :class="{ invalid: err }">
    <button
      class="btn sm browse-btn"
      type="button"
      :disabled="disabled || picking"
      :title="title"
      @click="browse"
    >
      {{ picking ? '选择中…' : (mode === 'file' ? '浏览文件…' : '浏览文件夹…') }}
    </button>
    <input
      class="path-input grow"
      :value="modelValue"
      :placeholder="placeholder"
      :disabled="disabled"
      @input="emit('update:modelValue', $event.target.value)"
    />
    <span v-if="err" class="pf-err" :title="err">!</span>
  </div>
</template>

<style scoped>
.path-field {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.browse-btn {
  flex: 0 0 auto;
  white-space: nowrap;
}
.path-input {
  flex: 1 1 auto;
  min-width: 0;
  height: 26px;
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--bg-input, var(--bg-elevated));
  color: var(--text);
  font-family: var(--mono);
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.pf-err {
  color: var(--danger);
  cursor: help;
  font-weight: 500;
}
</style>
