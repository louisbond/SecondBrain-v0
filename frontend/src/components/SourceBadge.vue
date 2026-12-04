<script setup>
/**
 * 字幕来源徽标（四态 + 未知）。
 *
 * 设计意图：一条素材的文字从哪来，决定了它的可信度与等待时间——
 * 平台字幕秒级且可靠、AI 字幕可能有错、ASR 要等十几分钟。
 * 用户必须一眼分辨，否则会觉得"这软件时快时慢"。
 *
 * 纯展示组件：所有判断都在 useTranscript.deriveTranscript 里（有单测），
 * 这里只负责把结果画出来，避免两处逻辑各说各话。
 */
import { computed } from 'vue'
import { deriveTranscript } from '../composables/useTranscript'

const props = defineProps({
  item: { type: Object, default: null },
  /** 紧凑模式：只显示短标签，不显示提示 */
  compact: { type: Boolean, default: false }
})

const t = computed(() => deriveTranscript(props.item))
</script>

<template>
  <span class="sbadge" :class="[`tone-${t.tone}`, { compact }]" :title="t.hint">
    <span class="sbadge-dot" aria-hidden="true"></span>
    <span class="sbadge-text">{{ t.label }}</span>
    <span v-if="!compact && t.hasTimeline" class="sbadge-meta mono">{{ t.segmentCount }} 段</span>
  </span>
</template>

<style scoped>
.sbadge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: transparent;
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1.6;
  white-space: nowrap;
  flex: none;
}

/* 圆点承担颜色语义；文字始终保留 —— 不靠颜色单独传达信息 */
.sbadge-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}

.sbadge-text {
  color: var(--text);
}

.sbadge-meta {
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
}

.tone-ok {
  color: var(--ok);
  border-color: color-mix(in srgb, var(--ok) 35%, var(--border));
}
.tone-ai {
  color: var(--ai);
  border-color: color-mix(in srgb, var(--ai) 35%, var(--border));
}
.tone-warn {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 35%, var(--border));
}
.tone-dim {
  color: var(--text-dim);
}

.compact {
  padding: 0 5px;
  font-size: calc(10.5px * var(--fs-scale, 1));
}
.compact .sbadge-dot {
  width: 4px;
  height: 4px;
}
</style>
