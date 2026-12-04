<script setup>
/**
 * 统一下拉（PopSelect）—— 展开后的外观与**任务栏的浮层**完全一致。
 *
 * **为什么不用原生 `<select>`**：原生下拉由操作系统渲染，深色主题下
 * 是一块突兀的白底黑字，跟整个应用的气质完全对不上。用户明确要求
 * 「像创作模型这样的展开后样式要和任务栏的展开格式一致」，所以这里
 * 自绘一个：面板用 `--bg-elevated` + `--border-light` + `--shadow`，
 * 行高 22px、hover 用 `--bg-hover`，与 TaskGroupPop 同一套。
 *
 * **支持自由输入**（allowCustom）：AI 链的型号经常是用户自己从
 * 平台抄来的新名字（如 doubao-seed-2-1-pro-260915），下拉里没有，
 * 必须能手输。allowCustom 打开后顶部多一个输入框。
 *
 * 用法：
 *   <PopSelect v-model="value" :options="[{value,label,hint}]" />
 */
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'

const props = defineProps({
  /** 当前值（v-model） */
  modelValue: { type: [String, Number, null], default: null },
  /** 选项数组：{ value, label, hint? } */
  options: { type: Array, default: () => [] },
  /** 占位符（未选中时显示） */
  placeholder: { type: String, default: '请选择' },
  /** 允许手输不在列表里的值 */
  allowCustom: { type: Boolean, default: false },
  /** 手输框的占位提示 */
  customPlaceholder: { type: String, default: '手输…' },
  /** 触发器宽度（CSS 长度） */
  width: { type: String, default: '' },
  /** 触发器上方的说明文字（tooltip） */
  title: { type: String, default: '' },
  /**
   * 每行右侧显示删除叉号（v46）。
   * 模板 / 模型档位这类"用户自建列表"需要能就地删掉某一项，
   * 不用再跳去设置页。
   */
  deletable: { type: Boolean, default: false },
  /** 列表底部「+ 添加…」按钮文案；留空则不显示 */
  addLabel: { type: String, default: '' }
})

const emit = defineEmits(['update:modelValue', 'change', 'delete', 'add'])

const open = ref(false)
const customText = ref('')
const root = ref(null)

const currentLabel = computed(() => {
  const hit = props.options.find((o) => o.value === props.modelValue)
  if (hit) return hit.label
  if (props.modelValue === null || props.modelValue === undefined || props.modelValue === '') {
    return props.placeholder
  }
  // 手输的值：直接显示它
  return String(props.modelValue)
})

function toggle() {
  open.value = !open.value
  if (open.value) customText.value = ''
}

function pick(opt) {
  emit('update:modelValue', opt.value)
  emit('change', opt.value)
  open.value = false
}

/** 删某一行：不关闭下拉（用户可能连续删几条）。 */
function removeOption(opt) {
  emit('delete', opt)
}

/** 底部「添加」入口：交给父组件弹表单，这里只负责收起下拉。 */
function onAdd() {
  open.value = false
  emit('add')
}

function applyCustom() {
  const v = customText.value.trim()
  if (!v) return
  emit('update:modelValue', v)
  emit('change', v)
  open.value = false
}

/** 点外面 → 收起。用捕获阶段监听，避免面板自身点击被误判。 */
function onDocClick(e) {
  if (!open.value) return
  if (root.value && !root.value.contains(e.target)) open.value = false
}

function onKey(e) {
  if (e.key === 'Escape' && open.value) open.value = false
}

onMounted(() => {
  document.addEventListener('click', onDocClick, true)
  document.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick, true)
  document.removeEventListener('keydown', onKey)
})
</script>

<template>
  <div ref="root" class="ps" :style="width ? { width } : null">
    <button
      class="ps-trigger"
      :class="{ open, empty: !modelValue }"
      :title="title"
      type="button"
      @click="toggle"
    >
      <span class="ps-label">{{ currentLabel }}</span>
      <span class="ps-caret">▾</span>
    </button>

    <div v-if="open" class="ps-pop">
      <!-- 手输框：AI 链型号常变，下拉里没有 -->
      <div v-if="allowCustom" class="ps-custom">
        <input
          v-model="customText"
          class="ps-input"
          :placeholder="customPlaceholder"
          @keydown.enter="applyCustom"
          @keydown.stop
        />
        <button class="ps-ok" type="button" @click="applyCustom">↵</button>
      </div>

      <div class="ps-list">
        <div
          v-for="opt in options"
          :key="String(opt.value)"
          class="ps-row"
          :class="{ on: opt.value === modelValue }"
        >
          <button class="ps-pick" type="button" @click="pick(opt)">
            <span class="ps-name">{{ opt.label }}</span>
            <span v-if="opt.hint" class="ps-hint">{{ opt.hint }}</span>
          </button>
          <!-- 删除叉号：只对用户自建列表开放（deletable），
               且内置项（opt.locked）不给叉号 —— 删了下次还会出现。 -->
          <button
            v-if="deletable && !opt.locked"
            class="ps-del"
            type="button"
            title="删除这一项"
            @click.stop="removeOption(opt)"
          >
            ✕
          </button>
        </div>
        <div v-if="!options.length" class="ps-empty">没有可选项</div>

        <!-- 列表底部「+ 添加…」：模板 / 模型档位就地新增 -->
        <button v-if="addLabel" class="ps-add" type="button" @click="onAdd">
          {{ addLabel }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
/*
  外观与 TaskGroupPop 完全一致：
  面板 = --bg-elevated + --border-light + --shadow；
  行高 22px、hover = --bg-hover；选中行用 --accent。
*/
.ps {
  position: relative;
  display: inline-flex;
  flex: 0 0 auto;
}

.ps-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  max-width: 100%;
  padding: 0 9px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border, #33353d);
  background: var(--bg-elevated, #22242b);
  color: var(--text, #e6e7ea);
  font-size: calc(12px * var(--fs-scale, 1));
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
}
.ps-trigger:hover {
  border-color: var(--accent-border, #6c8cff);
}
.ps-trigger.open {
  border-color: var(--accent, #7c6cf0);
}
.ps-trigger.empty {
  color: var(--text-dim, #9a9daa);
}

.ps-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ps-caret {
  flex: none;
  font-size: calc(10px * var(--fs-scale, 1));
  color: var(--text-dim, #9a9daa);
}

.ps-pop {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 60;
  min-width: 100%;
  max-width: 380px;
  padding: 8px;
  border-radius: var(--radius);
  border: 1px solid var(--border-light);
  background: var(--bg-elevated);
  box-shadow: var(--shadow);
}

.ps-custom {
  display: flex;
  align-items: center;
  gap: 4px;
  padding-bottom: 6px;
  margin-bottom: 4px;
  border-bottom: 1px dashed var(--line);
}

.ps-input {
  flex: 1;
  min-width: 0;
  height: 22px;
  padding: 0 7px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border);
  background: var(--bg-input, #1b1c22);
  color: var(--text);
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.ps-input:focus {
  outline: none;
  border-color: var(--accent);
}

.ps-ok {
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border);
  background: transparent;
  color: var(--text-dim);
  font-size: calc(11px * var(--fs-scale, 1));
  cursor: pointer;
}
.ps-ok:hover {
  color: var(--accent);
  border-color: var(--accent-border);
}

.ps-list {
  max-height: 190px;
  overflow-y: auto;
}

.ps-row {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  height: 22px;
  padding: 0 4px 0 6px;
  border-radius: var(--radius-xs);
  color: var(--text-dim);
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.ps-row:hover {
  background: var(--bg-hover);
  color: var(--text);
}
.ps-row.on {
  color: var(--accent);
  font-weight: 600;
}

/* 可点区：占满整行，叉号在外面 */
.ps-pick {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 0;
  height: 100%;
  padding: 0;
  border: none;
  background: transparent;
  color: inherit;
  font-size: inherit;
  text-align: left;
  cursor: pointer;
}

/* 删除叉号：hover 该行才显形，避免列表看着很吵 */
.ps-del {
  flex: none;
  width: 18px;
  height: 18px;
  padding: 0;
  border: none;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-dim);
  font-size: calc(10px * var(--fs-scale, 1));
  line-height: 1;
  cursor: pointer;
  opacity: 0;
}
.ps-row:hover .ps-del {
  opacity: 1;
}
.ps-del:hover {
  background: color-mix(in srgb, var(--danger) 18%, transparent);
  color: var(--danger);
}

.ps-add {
  display: block;
  width: 100%;
  margin-top: 4px;
  padding: 4px 6px;
  border: none;
  border-top: 1px dashed var(--line);
  border-radius: 0;
  background: transparent;
  color: var(--accent);
  font-size: calc(11.5px * var(--fs-scale, 1));
  text-align: left;
  cursor: pointer;
}
.ps-add:hover {
  background: var(--bg-hover);
}

.ps-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ps-hint {
  flex: none;
  margin-left: auto;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  opacity: 0.8;
}

.ps-empty {
  padding: 6px 2px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
}

/* 手机端（v69k）：390px 宽下「创作模型 [qwen3.8-flash ▾] 思考强度」这种
   一行放不下，`.ps` 是 `flex: 0 0 auto` 不会收缩，于是被挤出容器右侧
   并被外层 `overflow: hidden` 裁掉（实测 right=476 > 390，用户只能看到半截）。

   处理：允许收缩 + 单行省略。不能改成换行 —— 下拉旁边的说明文字
   本来就该跟着控件走，拆行反而更难读。 */
@media (max-width: 720px) {
  .ps {
    flex: 1 1 auto;
    max-width: 100%;
    min-width: 0;
  }
  .ps-trigger {
    max-width: 100%;
    min-width: 0;
  }
}
</style>
