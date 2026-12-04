<script setup>
/**
 * 「管理归类与标签」弹窗（v68 从 SearchFilters 抽出）。
 *
 * 抽出的原因：用户要求把这个入口从**搜索筛选面板**移到**知识图谱**——
 * 它管的是"库里的分区与标签"，属于知识组织，和"这次搜索怎么筛"是两件事。
 * 抽成独立组件后，两处都能挂（图谱主要用，筛选面板保留兼容）。
 */
import ManageVocab from '../../views/manage/ManageVocab.vue'

defineProps({
  open: { type: Boolean, default: false }
})
const emit = defineEmits(['close'])
</script>

<template>
  <div v-if="open" class="vm-mask" @click.self="emit('close')">
    <div class="vm-modal">
      <div class="vm-head">
        <span class="vm-title">⚙ 管理归类与标签</span>
        <span class="dim vm-hint">改完立即生效，阅读页与搜索会跟着变</span>
        <div class="spacer" style="flex: 1"></div>
        <button class="btn ghost sm" @click="emit('close')">关闭</button>
      </div>
      <div class="vm-body">
        <ManageVocab />
      </div>
    </div>
  </div>
</template>

<style scoped>
.vm-mask {
  position: fixed;
  inset: 0;
  z-index: 88;
  background: rgb(0 0 0 / 55%);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px;
}
.vm-modal {
  width: min(920px, 92vw);
  height: min(84vh, 760px);
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-lg, 12px);
  border: 1px solid var(--border);
  background: var(--bg-panel, #1b1c22);
  padding: 14px 16px;
  box-shadow: 0 16px 50px rgb(0 0 0 / 55%);
}
.vm-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  flex: none;
}
.vm-title {
  font-weight: 600;
  font-size: calc(13px * var(--fs-scale, 1));
  white-space: nowrap;
}
.vm-hint {
  font-size: calc(11px * var(--fs-scale, 1));
}
.vm-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}
</style>
