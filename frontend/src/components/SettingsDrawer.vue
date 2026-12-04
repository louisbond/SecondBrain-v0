<script setup>
/**
 * 设置抽屉（v46 自检修复）。
 *
 * 为什么需要它：`SettingsView.vue` 从来没有注册过路由，而识别设置、
 * 总结模型档案、面向接口提示词、创作模板正文编辑这些面板都挂在
 * `SettingsAi` / `SettingsCollect` 里 —— 等于**整批功能不可达**。
 * 用户上一轮要求「合并到采集区或加工区，并从原位置删除」，
 * 但一口气塞五块又太笨重（用户随后要求去掉那个折叠块）。
 *
 * 折中方案：每个面板只在使用它的地方留一个入口按钮，点开这个抽屉。
 * 抽屉是 Teleport 到 body 的浮层，不占页面高度、不打断动线。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  /** 是否打开（v-model:open） */
  open: { type: Boolean, default: false },
  /** 标题 */
  title: { type: String, default: '设置' },
  /** 宽度 */
  width: { type: String, default: '720px' }
})
const emit = defineEmits(['update:open'])

const root = ref(null)

function close() {
  emit('update:open', false)
}

function onKey(e) {
  if (e.key === 'Escape' && props.open) close()
}

// 打开时锁滚动：抽屉里多是长表单，背景跟着滚会错位
watch(
  () => props.open,
  (v) => {
    document.body.style.overflow = v ? 'hidden' : ''
  }
)

onMounted(() => document.addEventListener('keydown', onKey))
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKey)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="sd-mask" @click.self="close">
      <div ref="root" class="sd-panel" :style="{ width }">
        <div class="sd-head">
          <span class="sd-title">{{ title }}</span>
          <div class="spacer" style="flex: 1"></div>
          <button class="btn ghost sm" title="关闭（Esc）" @click="close">✕</button>
        </div>
        <div class="sd-body">
          <slot />
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.sd-mask {
  position: fixed;
  inset: 0;
  z-index: 200;
  background: rgba(0, 0, 0, 0.45);
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 40px 16px;
}
.sd-panel {
  max-width: 100%;
  max-height: calc(100vh - 80px);
  display: flex;
  flex-direction: column;
  border-radius: var(--radius);
  border: 1px solid var(--border-light);
  background: var(--bg-panel);
  box-shadow: var(--shadow);
  overflow: hidden;
}
.sd-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--line);
  background: var(--bg-elevated);
}
.sd-title {
  font-size: calc(13px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}
.sd-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
@media (max-width: 720px) {
  .sd-mask {
    padding: 10px;
  }
  .sd-panel {
    width: 100% !important;
    max-height: calc(100vh - 20px);
  }
}
</style>
