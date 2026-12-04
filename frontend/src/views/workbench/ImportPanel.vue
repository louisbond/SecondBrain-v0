<script setup>
/**
 * 批量导入面板（借鉴 SnapAny 的一键粘贴 + 播放列表批量）。
 *
 * 只做三件事：列出来、说清哪些会被跳过、确认后交给父组件。
 * 不做抓取、不做提交 —— 父组件（采集区）已有那套流程与去重。
 */
import { computed } from 'vue'
import { detectPlatformHint } from '../../utils/urlExtract.js'

const props = defineProps({
  /** [{url, title?, platform?}] */
  entries: { type: Array, default: () => [] },
  /** [{value, reason}] */
  skipped: { type: Array, default: () => [] },
  /** 来源：manual | paste | extension */
  origin: { type: String, default: 'manual' }
})
const emit = defineEmits(['confirm', 'dismiss'])

const ORIGIN_LABEL = {
  manual: '手动输入',
  paste: '剪贴板',
  extension: '浏览器扩展'
}

const rows = computed(() =>
  (props.entries || []).map((e) => ({
    url: e.url,
    title: String(e.title || '').trim(),
    platform: e.platform || detectPlatformHint(e.url)
  }))
)

const count = computed(() => rows.value.length)
</script>

<template>
  <div class="ipanel">
    <div class="ipanel-head">
      <span class="ipanel-title">批量导入</span>
      <span class="ipanel-badge mono">{{ count }} 条</span>
      <span class="ipanel-origin">{{ ORIGIN_LABEL[origin] || origin }}</span>
      <div class="spacer"></div>
      <button class="btn ghost sm" @click="emit('dismiss')">收起</button>
      <button class="btn primary sm" :disabled="!count" @click="emit('confirm', rows)">
        加入采集
      </button>
    </div>

    <ol v-if="count" class="ipanel-list">
      <li v-for="(r, i) in rows" :key="r.url + i" class="ipanel-row">
        <span class="ipanel-idx mono">{{ String(i + 1).padStart(2, '0') }}</span>
        <span class="ipanel-plat" :class="`plat-${r.platform}`">{{ r.platform }}</span>
        <span class="ipanel-url" :title="r.url">{{ r.url }}</span>
        <span v-if="r.title" class="ipanel-name">{{ r.title }}</span>
      </li>
    </ol>
    <p v-else class="ipanel-empty">没有识别到链接。整段粘贴文本也可以，会用同一套识别规则。</p>

    <div v-if="skipped.length" class="ipanel-skip">
      <span class="ipanel-skip-label">跳过 {{ skipped.length }} 条</span>
      <span v-for="(s, i) in skipped.slice(0, 5)" :key="i" class="ipanel-skip-item">
        {{ s.reason }}<span v-if="s.value" class="mono"> · {{ s.value }}</span>
      </span>
      <span v-if="skipped.length > 5" class="ipanel-skip-item">…</span>
    </div>
  </div>
</template>

<style scoped>
.ipanel {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-panel);
  padding: 8px 10px 9px;
  margin-top: 8px;
}

.ipanel-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ipanel-title {
  font-size: calc(12.5px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}

.ipanel-badge {
  font-size: calc(11px * var(--fs-scale, 1));
  padding: 0 6px;
  border-radius: 999px;
  border: 1px solid var(--border);
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

.ipanel-origin {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
}

.spacer {
  flex: 1;
}

/* 列表：编号 + 平台 + 链接，等宽数字形成左对齐的刻度感 */
.ipanel-list {
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
  max-height: 168px;
  overflow-y: auto;
}

.ipanel-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 3px 0;
  border-top: 1px solid color-mix(in srgb, var(--border) 60%, transparent);
  min-width: 0;
}
.ipanel-row:first-child {
  border-top: none;
}

.ipanel-idx {
  flex: 0 0 20px;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
}

.ipanel-plat {
  flex: 0 0 auto;
  font-size: calc(10.5px * var(--fs-scale, 1));
  padding: 0 5px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border);
  color: var(--text-dim);
  text-transform: lowercase;
}
.plat-bilibili {
  color: var(--bilibili);
  border-color: color-mix(in srgb, var(--bilibili) 40%, var(--border));
}
.plat-douyin {
  color: var(--douyin);
  border-color: color-mix(in srgb, var(--douyin) 40%, var(--border));
}
.plat-kuaishou {
  color: var(--kuaishou);
  border-color: color-mix(in srgb, var(--kuaishou) 40%, var(--border));
}
.plat-xiaohongshu {
  color: var(--xiaohongshu);
  border-color: color-mix(in srgb, var(--xiaohongshu) 40%, var(--border));
}

.ipanel-url {
  flex: 1 1 240px;
  min-width: 0;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ipanel-name {
  flex: 0 1 180px;
  min-width: 0;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ipanel-empty {
  margin: 8px 0 0;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}

.ipanel-skip {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin-top: 7px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--warn);
}

.ipanel-skip-label {
  font-weight: 600;
}

.ipanel-skip-item {
  color: var(--text-dim);
}
</style>
