<script setup>
/**
 * 添加自定义组件（v48）。
 *
 * 组件区允许用户把自己装的工具（如 ffprobe）也纳入检测。
 * 名字 + 可执行文件路径，保存后与内置组件一起被探测。
 */
import { inject, ref } from 'vue'
import { componentsApi } from '../../api/components'
import PathField from '../PathField.vue'

const emit = defineEmits(['added'])
const toast = inject('toast', null)

const newName = ref('')
const newPath = ref('')
const adding = ref(false)

async function addCustom() {
  const name = newName.value.trim()
  const path = newPath.value.trim()
  if (!name || !path) {
    toast?.('名字与路径都要填', 'warn')
    return
  }
  adding.value = true
  try {
    await componentsApi.addCustom(name, path)
    newName.value = ''
    newPath.value = ''
    toast?.('组件已添加', 'success')
    emit('added')
  } catch (e) {
    toast?.('添加失败：' + (e.detail || e.message || e), 'error')
  } finally {
    adding.value = false
  }
}
</script>

<template>
  <div class="comp-add">
    <input v-model="newName" class="path-input" placeholder="组件名，如 ffprobe" />
    <PathField
      v-model="newPath"
      mode="file"
      title="选择组件可执行文件"
      filter="可执行文件 (*.exe;*)|*.exe;*"
      placeholder="可执行文件路径"
    />
    <button class="btn ghost sm" :disabled="adding" @click="addCustom">＋ 添加组件</button>
  </div>
</template>

<style scoped>
.comp-add {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}
.path-input {
  flex: 1;
  min-width: 140px;
  height: 26px;
  padding: 0 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  font-size: calc(11px * var(--fs-scale, 1));
}
.path-input.grow {
  flex: 2;
}
</style>
