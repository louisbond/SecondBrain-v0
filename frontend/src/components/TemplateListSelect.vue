<script setup>
/**
 * 模板列表下拉（v48 抽出，加工区与采集区共用）。
 *
 * 为什么抽出来：用户要求排版提示词的列表「样式和创作要求的模板列表**完全一致**」。
 * 两处各写一遍，早晚会走样；共用一个组件，一致性就是结构保证的。
 *
 * 能力：
 *   · 下拉选一项（带 hint 说明）
 *   · 每项右侧叉号删除（deletable）
 *   · 底部「+ 添加…」→ 就地展开新建表单（名字 + 正文，可粘贴内容）
 *   · 内置项不可删（由调用方决定 deletable 的粒度：这里只按 opt.locked 判断）
 */
import { ref } from 'vue'
import PopSelect from './PopSelect.vue'

const props = defineProps({
  /** 当前选中值 */
  modelValue: { type: [String, Number], default: null },
  /** 选项：{value, label, hint, locked?} */
  options: { type: Array, default: () => [] },
  placeholder: { type: String, default: '请选择' },
  width: { type: String, default: '200px' },
  title: { type: String, default: '' },
  /** 底部添加按钮文案；留空则不显示 */
  addLabel: { type: String, default: '' },
  /** 新建表单的名字输入提示 */
  namePlaceholder: { type: String, default: '新名称' },
  /** 新建表单的正文输入提示 */
  bodyPlaceholder: { type: String, default: '正文内容（可直接粘贴）' },
  /** 是否允许删除（内置项仍不可删） */
  deletable: { type: Boolean, default: true }
})

const emit = defineEmits(['update:modelValue', 'delete', 'create'])

const adding = ref(false)
const newName = ref('')
const newBody = ref('')
const busy = ref(false)

function openAdd() {
  adding.value = true
  newName.value = ''
  newBody.value = ''
}

function cancelAdd() {
  adding.value = false
  newName.value = ''
  newBody.value = ''
}

async function submit() {
  const name = newName.value.trim()
  if (!name || busy.value) return
  busy.value = true
  try {
    await emit('create', { name, body: newBody.value })
    cancelAdd()
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="tls">
    <PopSelect
      :model-value="modelValue"
      :options="options"
      :placeholder="placeholder"
      :width="width"
      :title="title"
      :deletable="props.deletable"
      :add-label="addLabel"
      @update:model-value="(v) => emit('update:modelValue', v)"
      @delete="(opt) => emit('delete', opt)"
      @add="openAdd"
    />

    <!-- 新建表单：名字 + 正文（可直接粘贴写好的内容） -->
    <div v-if="adding" class="tls-new">
      <input
        v-model="newName"
        class="tls-new-input"
        :placeholder="namePlaceholder"
        @keydown.enter="submit"
        @keydown.esc="cancelAdd"
      />
      <textarea
        v-model="newBody"
        class="tls-new-body"
        rows="4"
        :placeholder="bodyPlaceholder"
      ></textarea>
      <div class="tls-new-ops">
        <div class="spacer" style="flex: 1"></div>
        <button class="btn sm" :disabled="busy" @click="submit">添加</button>
        <button class="btn ghost sm" @click="cancelAdd">取消</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.tls {
  display: inline-flex;
  flex-direction: column;
  min-width: 0;
}
.tls-new {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  flex: 1 1 100%;
  padding-top: 6px;
}
/* v52：字号与全站单行控件统一 12px（原来 11.5px 与下拉文字不同高） */
.tls-new-input {
  flex: 1;
  min-width: 140px;
  min-height: var(--ctrl-h-sm, 26px);
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  font-size: calc(12px * var(--fs-scale, 1));
}
.tls-new-body {
  flex: 1 1 100%;
  min-height: 84px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.65;
  resize: vertical;
}
.tls-new-body:focus,
.tls-new-input:focus {
  outline: none;
  border-color: var(--accent);
}
.tls-new-ops {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1 1 100%;
}
</style>
