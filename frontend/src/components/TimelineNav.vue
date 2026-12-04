<script setup>
/**
 * 时间轴导航（借鉴 VideoToNo 的"带时间范围的目录"）。
 *
 * 转录稿的段落在长视频里是几十上百条，纯文本看不出结构。
 * 这里把每 N 段聚成一个"块"，用发丝刻度 + 等宽时间码排成一把尺，
 * 点击滚动到笔记里对应锚点（或在新标签打开源视频的 ?t= 时间点）。
 *
 * 视觉方向：工业实用 —— 刻度线是装饰也是信息，不做卡片瀑布。
 */
import { computed } from 'vue'
import { formatTime } from '../utils/subtitleParse.js'

const props = defineProps({
  /** [{start, end, text}] */
  segments: { type: Array, default: () => [] },
  /** 源视频地址（可选）：点击在 ?t=秒 处打开 */
  sourceUrl: { type: String, default: '' },
  /** 每块聚合多少段，默认按总段数自适应 */
  chunk: { type: Number, default: 0 },
  /** 当前高亮块（父组件滚动联动用） */
  activeIndex: { type: Number, default: -1 }
})
const emit = defineEmits(['seek'])

/** 自适应分块：目标 12–20 块，短视频就一段一块。 */
const chunks = computed(() => {
  const segs = Array.isArray(props.segments) ? props.segments : []
  if (!segs.length) return []
  const size = props.chunk > 0 ? props.chunk : Math.max(1, Math.ceil(segs.length / 16))
  const out = []
  for (let i = 0; i < segs.length; i += size) {
    const slice = segs.slice(i, i + size)
    const text = slice.map((s) => String(s.text || '')).join('')
    out.push({
      index: out.length,
      start: Number(slice[0]?.start) || 0,
      end: Number(slice[slice.length - 1]?.end) || 0,
      chars: text.length,
      preview: text.replace(/\s+/g, ' ').slice(0, 28)
    })
  }
  return out
})

const total = computed(() => {
  const last = chunks.value[chunks.value.length - 1]
  return last ? last.end : 0
})

function onClick(c) {
  emit('seek', c)
  if (props.sourceUrl) {
    const sep = props.sourceUrl.includes('?') ? '&' : '?'
    window.open(`${props.sourceUrl}${sep}t=${Math.floor(c.start)}`, '_blank', 'noopener')
  }
}
</script>

<template>
  <nav v-if="chunks.length >= 2" class="tnav" aria-label="时间轴导航">
    <div class="tnav-head">
      <span class="tnav-title">时间轴</span>
      <span class="tnav-total mono">{{ formatTime(total) }}</span>
      <span class="tnav-count mono">{{ chunks.length }} 块</span>
    </div>

    <ol class="tnav-list">
      <li
        v-for="c in chunks"
        :key="c.index"
        class="tnav-item"
        :class="{ on: activeIndex === c.index }"
      >
        <button class="tnav-btn" :title="c.preview || '跳到这一段'" @click="onClick(c)">
          <span class="tnav-tick"></span>
          <span class="tnav-time mono">{{ formatTime(c.start) }}</span>
          <span class="tnav-preview">{{ c.preview }}</span>
        </button>
      </li>
    </ol>
  </nav>
</template>

<style scoped>
.tnav {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-panel);
  padding: 8px 10px;
}

.tnav-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 6px;
}

.tnav-title {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}

.tnav-total,
.tnav-count {
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
}

.tnav-list {
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 320px;
  overflow-y: auto;
}

/* 每行一条刻度：发丝线贯穿，时间码等宽右对齐 —— 一把竖直的尺 */
.tnav-item {
  border-top: 1px solid color-mix(in srgb, var(--border) 55%, transparent);
}
.tnav-item:first-child {
  border-top: none;
}

.tnav-btn {
  display: flex;
  align-items: baseline;
  gap: 8px;
  width: 100%;
  padding: 3px 2px;
  border: none;
  background: transparent;
  text-align: left;
  cursor: pointer;
  min-width: 0;
}

.tnav-btn:hover {
  background: var(--bg-hover);
}

.tnav-tick {
  flex: 0 0 1px;
  height: 10px;
  background: var(--border-light);
  align-self: center;
}

.tnav-item.on .tnav-tick {
  width: 2px;
  background: var(--accent);
}

.tnav-item.on .tnav-time {
  color: var(--accent);
  font-weight: 650;
}

.tnav-time {
  flex: 0 0 40px;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
}

.tnav-preview {
  flex: 1;
  min-width: 0;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (prefers-reduced-motion: no-preference) {
  .tnav-btn {
    transition: background-color 0.15s ease;
  }
}
</style>
