<script setup>
/**
 * 文件夹四个弹窗（v71ac）：新建 / 改名 / 移动 / 删除确认。
 *
 * 受控组件：状态由 useFolderTree 持有，这里只渲染 + 改字段 + 发事件。
 * 删除是两阶段：第一次点只拉清单，第二次才带 digest 真删（清单先算后删）。
 */
import { computed } from 'vue'

const props = defineProps({
  dialog: { type: Object, required: true },
  dirs: { type: Array, default: () => [] },
  busy: { type: Boolean, default: false }
})
const emit = defineEmits(['close', 'field', 'create', 'rename', 'move', 'delete'])

const isCreate = computed(() => props.dialog.kind === 'create')
const isImport = computed(() => props.dialog.source === 'import')
/** 导入一律 C 层：下拉只给 03_Notes 及其子目录。 */
const parentOptions = computed(() =>
  isImport.value
    ? props.dirs.filter((d) => d.path === '03_Notes' || d.path.startsWith('03_Notes/'))
    : props.dirs
)
const title = computed(
  () =>
    ({
      create: '＋ 新建文件夹',
      rename: '✎ 重命名文件夹',
      move: '⇄ 移动文件夹',
      delete: '✕ 删除文件夹'
    })[props.dialog.kind] || ''
)
const action = computed(
  () =>
    ({ create: 'create', rename: 'rename', move: 'move', delete: 'delete' })[props.dialog.kind] ||
    ''
)
function set(key, value) {
  emit('field', key, value)
}
</script>

<template>
  <div v-if="dialog.kind" class="ft4-mask" @click.self="emit('close')">
    <div class="ft4-modal">
      <div class="ft4-mhead">
        <span class="ft4-mtitle">{{ title }}</span>
        <span class="spacer" style="flex: 1"></span>
        <button class="btn ghost sm" @click="emit('close')">取消</button>
      </div>

      <div class="ft4-mbody">
        <template v-if="dialog.kind === 'delete'">
          <p v-if="!dialog.manifest">正在读取删除清单…</p>
          <template v-else>
            <p>
              目录：<b>{{ dialog.path }}</b>
            </p>
            <p>
              将删除 {{ dialog.manifest.file_count }} 个文件、{{
                dialog.manifest.child_partitions.length
              }}
              个子分区。
            </p>
            <p v-if="dialog.manifest.inbound_refs.length" class="danger-text">
              有 {{ dialog.manifest.inbound_refs.length }} 处反向引用会一并清理。
            </p>
          </template>
        </template>

        <template v-else>
          <label v-if="isCreate" class="ft4-field">
            <span>方式</span>
            <select :value="dialog.source" @change="set('source', $event.target.value)">
              <option value="new">新建空文件夹</option>
              <option value="import">导入已有文件夹（固定放 C 层）</option>
            </select>
          </label>
          <label class="ft4-field">
            <span>{{ isCreate ? '名称' : '新名称' }}</span>
            <input
              :value="dialog.name"
              placeholder="文件夹名称"
              @input="set('name', $event.target.value)"
            />
          </label>
          <label v-if="isCreate || dialog.kind === 'move'" class="ft4-field">
            <span>{{ dialog.kind === 'move' ? '目标父目录' : '父目录' }}</span>
            <select :value="dialog.parent" @change="set('parent', $event.target.value)">
              <option v-for="d in parentOptions" :key="d.path" :value="d.path">
                {{ d.label }}
              </option>
            </select>
          </label>
          <p v-if="isImport" class="dim">导入的文件夹一律放在 03_Notes（C 层原创）。</p>
        </template>
      </div>

      <div class="ft4-mhead">
        <span class="spacer" style="flex: 1"></span>
        <button
          class="btn primary sm"
          :disabled="busy || (dialog.kind === 'delete' && !dialog.manifest)"
          @click="emit(action)"
        >
          {{
            busy ? '处理中…' : dialog.kind === 'delete' && !dialog.manifest ? '读取清单…' : '确定'
          }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ft4-field {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.ft4-field span {
  min-width: 76px;
  color: var(--text-dim);
  font-size: calc(12px * var(--fs-scale, 1));
}
.ft4-field input,
.ft4-field select {
  flex: 1;
  min-width: 0;
}
.danger-text {
  color: var(--danger);
}
</style>
