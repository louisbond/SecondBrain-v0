<script setup>
/**
 * 失败说明块（批次 8.2）。
 *
 * 只做展示：数据来自后端 `item.failure`（`core/failure_reason.py` 翻译好的
 * title / detail / advice / actions），组件本身不判断原因、不编文案 ——
 * 判断逻辑必须只有一份，否则前端和后端会各说一套。
 *
 * 用户点按钮 → `emit('action', key)`，由父组件决定怎么执行：
 * 只有它知道当前上下文（有没有音频、能不能上传、要不要跳设置）。
 */
const props = defineProps({
  /** 后端给的 failure 对象；null 时不渲染 */
  failure: { type: Object, default: null },
  /** 紧凑模式：只用一行标题 + 展开（任务栏浮层、状态条里用） */
  compact: { type: Boolean, default: false }
})

const emit = defineEmits(['action'])

/** 哪些动作需要"更重"的按钮样式（retry 是主操作） */
const PRIMARY = new Set(['retry', 'upload_media'])

function label(key) {
  return props.failure?.action_labels?.[key] || key
}
</script>

<template>
  <div v-if="failure" class="fn" :class="{ compact }">
    <div class="fn-head">
      <span class="fn-icon">✕</span>
      <span class="fn-title">{{ failure.title }}</span>
    </div>

    <div v-if="failure.detail && !compact" class="fn-detail mono">{{ failure.detail }}</div>
    <div v-if="failure.advice && !compact" class="fn-advice">{{ failure.advice }}</div>

    <div v-if="!compact && failure.actions && failure.actions.length" class="fn-actions">
      <button
        v-for="a in failure.actions"
        :key="a"
        class="btn ghost sm"
        :class="{ primary: PRIMARY.has(a) }"
        @click="emit('action', a)"
      >
        {{ label(a) }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.fn {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border-radius: var(--radius-sm, 6px);
  border: 1px solid color-mix(in srgb, var(--danger) 34%, transparent);
  background: color-mix(in srgb, var(--danger) 7%, transparent);
}
/* 紧凑版去掉底色与边框：它嵌在浮层/状态条里，加框会显得很吵 */
.fn.compact {
  padding: 0;
  border: none;
  background: transparent;
}
.fn-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
}
.fn-icon {
  flex: none;
  color: var(--danger);
  font-size: calc(11px * var(--fs-scale, 1));
  font-weight: 700;
}
.fn-title {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--danger);
}
.fn-detail {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  word-break: break-all;
  line-height: 1.5;
}
.fn-advice {
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text);
  line-height: 1.6;
}
.fn-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}
.fn-actions .primary {
  border-color: color-mix(in srgb, var(--danger) 40%, transparent);
}
</style>
