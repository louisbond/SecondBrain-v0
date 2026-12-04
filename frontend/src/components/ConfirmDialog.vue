<script setup>
/**
 * 通用确认弹窗（v70t）。
 *
 * ## 为什么需要（用户 2026-11-24）
 *
 * 原话：「弹窗好像有问题，检查所有的弹窗逻辑和内容是否合理。」
 *
 * 查下来最明显的问题是：**11 处删除确认全用原生 `window.confirm`** ——
 *
 *   composables/review/bulkDelete.js
 *   composables/review/itemActions.js
 *   composables/review/useBulkSelect.js
 *   composables/useItemActions.js
 *   composables/useTagAdmin.js
 *   components/AiProfilePanel.vue
 *   components/ModelPicker.vue
 *   components/settings/CookiePanel.vue
 *   components/settings/EmbeddingPicker.vue
 *   views/original/DraftTemplates.vue
 *   views/process/CreateRequirement.vue
 *
 * 原生弹窗在这个应用里有三个硬伤：
 *   ① 样式是系统默认的浅色方块，和深色主题完全不搭（很突兀）；
 *   ② WebView2 里标题栏常显示 `localhost:7688` 之类的地址，像出了 bug；
 *   ③ **不能显示富文本** —— 而删除预览是一份多行清单
 *      （"将删除 A 层原文 / 归档音频 / B 层成品…"），挤进原生框里读不清。
 *
 * ## 用法
 *
 * 声明式（推荐，能写任意模板）：
 *
 *   <ConfirmDialog v-model="show" title="删除素材" :lines="previewLines" danger @confirm="doDelete" />
 *
 * 命令式（替换 window.confirm 时最省事）：
 *
 *   const ok = await askConfirm({ title: '删除', lines: [...], danger: true })
 *
 * 命令式实现见 `composables/useConfirm.js` —— 它挂一个全局实例，
 * 任何地方 await 一行就能拿到布尔值，调用点不用改结构。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({
  /** 是否显示（v-model） */
  modelValue: { type: Boolean, default: false },
  title: { type: String, default: '确认操作' },
  /** 正文：数组每项一行（删除预览就是多行清单） */
  lines: { type: Array, default: () => [] },
  /** 单行正文（与 lines 二选一，lines 优先） */
  message: { type: String, default: '' },
  /** 确认按钮文案 */
  okText: { type: String, default: '确定' },
  cancelText: { type: String, default: '取消' },
  /** 危险操作（删除）→ 确认按钮用红色 */
  danger: { type: Boolean, default: false },
  /** 处理中（禁用按钮 + 文案变化） */
  busy: { type: Boolean, default: false }
})
const emit = defineEmits(['update:modelValue', 'confirm', 'cancel'])

const root = ref(null)

const bodyLines = computed(() =>
  props.lines.length ? props.lines : props.message ? [props.message] : []
)

function close() {
  emit('update:modelValue', false)
  emit('cancel')
}

function onConfirm() {
  if (props.busy) return
  emit('confirm')
}

/** Esc 关闭（与 FullTextModal 一致，避免两套交互习惯）。 */
function onKey(e) {
  if (!props.modelValue) return
  if (e.key === 'Escape') {
    e.stopPropagation()
    close()
  } else if (e.key === 'Enter' && !e.shiftKey) {
    // Enter 直接确认：删除确认这种"看完就点"的场景更快
    e.preventDefault()
    onConfirm()
  }
}

onMounted(() => document.addEventListener('keydown', onKey))
onUnmounted(() => document.removeEventListener('keydown', onKey))

/** 打开时把焦点放到取消按钮上 —— 误按 Enter 不会直接删数据。 */
const cancelBtn = ref(null)
watch(
  () => props.modelValue,
  (v) => {
    if (v) {
      // 危险操作默认聚焦「取消」；普通确认聚焦「确定」
      requestAnimationFrame(() => {
        if (props.danger) cancelBtn.value?.focus()
        else root.value?.querySelector('.cd-ok')?.focus()
      })
    }
  }
)
</script>

<template>
  <Teleport to="body">
    <Transition name="cd">
      <div v-if="modelValue" class="cd-mask" @click.self="close">
        <div ref="root" class="cd-box" role="dialog" aria-modal="true">
          <div class="cd-head">
            <span class="cd-title">{{ title }}</span>
            <button class="cd-x" title="关闭（Esc）" @click="close">✕</button>
          </div>

          <div class="cd-body">
            <p v-for="(ln, i) in bodyLines" :key="i" class="cd-line">{{ ln }}</p>
          </div>

          <div class="cd-foot">
            <button ref="cancelBtn" class="btn ghost sm" :disabled="busy" @click="close">
              {{ cancelText }}
            </button>
            <button
              class="btn sm cd-ok"
              :class="danger ? 'cd-danger' : 'primary'"
              :disabled="busy"
              @click="onConfirm"
            >
              {{ busy ? '处理中…' : okText }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.cd-mask {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(0, 0, 0, 0.55);
  padding: 24px;
}
.cd-box {
  width: min(460px, 100%);
  max-height: 80vh;
  display: flex;
  flex-direction: column;
  background: var(--bg-card, #161b22);
  border: 1px solid var(--border, #30363d);
  border-radius: 10px;
  box-shadow: 0 16px 48px rgba(0, 0, 0, 0.5);
  overflow: hidden;
}
.cd-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border, #30363d);
  flex: none;
}
.cd-title {
  font-weight: 600;
  font-size: calc(13.5px * var(--fs-scale, 1));
}
.cd-x {
  margin-left: auto;
  background: none;
  border: none;
  color: var(--text-dim, #8b949e);
  cursor: pointer;
  font-size: calc(13px * var(--fs-scale, 1));
  padding: 2px 6px;
  border-radius: 4px;
}
.cd-x:hover {
  background: var(--bg-input, #1c2128);
  color: var(--text, #e1e8f2);
}
.cd-body {
  padding: 14px;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}
.cd-line {
  margin: 0 0 6px;
  font-size: calc(12.5px * var(--fs-scale, 1));
  line-height: 1.65;
  color: var(--text, #e1e8f2);
  word-break: break-word;
  white-space: pre-wrap;
}
.cd-line:last-child {
  margin-bottom: 0;
}
.cd-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 11px 14px;
  border-top: 1px solid var(--border, #30363d);
  flex: none;
}
.cd-danger {
  background: var(--danger);
  border-color: var(--danger);
  color: #fff;
}
.cd-danger:hover:not(:disabled) {
  filter: brightness(1.08);
}

/* 过渡：轻微缩放 + 淡入，比原生弹窗有"从界面里长出来"的感觉 */
.cd-enter-active,
.cd-leave-active {
  transition: opacity 0.16s ease;
}
.cd-enter-from,
.cd-leave-to {
  opacity: 0;
}
.cd-enter-active .cd-box {
  animation: cd-pop 0.18s ease-out;
}
@keyframes cd-pop {
  from {
    transform: translateY(6px) scale(0.985);
  }
  to {
    transform: none;
  }
}
</style>
