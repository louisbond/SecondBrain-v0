<script setup>
/**
 * 转录卡：把「转录稿」当作独立产物呈现（借鉴 VideoToNo 的"仅转录"一等公民）。
 *
 * 为什么需要它：现在一条素材只有"原文"和"AI 摘要"两个概念，
 * 用户看不出「字数 3 千」是怎么来的、能不能先拿去用。转录卡把
 * 来源、规模、质量、出口四件事集中在一张卡上。
 *
 * 出口全部走**现有** API，不新增后端接口：
 *   · 送原创区 → notesApi.create（写一篇 C 层笔记）
 *   · 生成笔记 → workbenchApi.parse（现有模板化解析）
 *
 * ## v70i（用户 2026-11-23）：从「转写卡」降级为「转写工具条」
 *
 * 原话：「【asr转写】与【语音转写】重复了，去掉【asr转写】，把内容放到
 * 功能更多的【语音转写】里」。
 *
 * 原因：审阅区里这张卡在正文框**上方**又显示了一遍同样的正文（三行预览），
 * 而下面的「语音转写」框因为 `bodyLines` 取不到内容反而是空的 ——
 * 同一个东西显示两遍，且第二遍是空的，用户看到的就是"重复 + 空白"。
 *
 * 现在这张卡**不再显示任何正文**，只保留「来源 / 字数 / 段数 / 出口」这排
 * 元信息，正文统一交给下方那个可编辑、可套模板、能插配图的 ContentEditor。
 */
import { computed, inject } from 'vue'
import { useTranscript } from '../composables/useTranscript'
import { notesApi } from '../api/client'
import SourceBadge from './SourceBadge.vue'

const props = defineProps({
  item: { type: Object, default: null },
  /** 是否允许"生成笔记"（加工区可用，阅读页不需要） */
  canGenerate: { type: Boolean, default: false }
})
const emit = defineEmits(['generated'])

const toast = inject('toast', null)
const { transcript: t } = useTranscript(computed(() => props.item))

/** 转录正文：优先用带时间轴的段落，退化为原始文本。 */
const body = computed(() => {
  const segs = t.value.segments || []
  if (segs.length) return segs.map((s) => String(s.text || '')).join('\n')
  // 纯文本兜底：剔除 frontmatter 分隔线、标题行与加粗结构行，
  // 否则 A 层 md 的 "## 字幕/正文全文"、** 原文内容：xxx ** 会全挤进预览。
  //
  // v70e：还要剔掉**附件嵌入** `![[xxx.mp3]]` —— 它排在正文第一行，
  // 预览就变成「![[3de65a1abd...mp3]] 85后全球AI新手…」，
  // 用户看到一串哈希以为没有内容（用户第三次反馈）。
  return String(props.item?.raw_text || '')
    .split('\n')
    .map((l) => l.trim())
    .filter(
      (l) =>
        l &&
        l !== '---' &&
        !l.startsWith('#') &&
        !/^\*\*.*\*\*$/.test(l) &&
        !/^!\[\[.*\]\]$/.test(l)
    )
    .join('\n')
})

const busy = computed(() => false)

async function sendToOriginal() {
  const text = body.value.trim()
  if (!text) {
    toast?.('还没有转录内容', 'warn')
    return
  }
  try {
    const title = String(props.item?.title || '').trim() || '视频转录'
    await notesApi.create({ title: `${title}（转录）`, body: text, form: 'fragment' })
    toast?.('已送到原创区', 'success')
  } catch (e) {
    toast?.('送去原创区失败：' + (e?.message || e), 'error')
  }
}

function generateNote() {
  emit('generated')
}
</script>

<template>
  <!--
    v70i：只渲染「元信息条」，不再渲染正文预览 —— 正文统一在下方
    ContentEditor（语音转写 / 原文）里显示，避免同一段话出现两遍。
  -->
  <div v-if="t.hasBody || t.source !== 'unknown'" class="tcard tcard--bar">
    <div class="tcard-rail" :class="`tone-${t.tone}`"></div>

    <div class="tcard-main">
      <div class="tcard-head">
        <SourceBadge :item="item" />
        <span class="tcard-stat mono">{{ t.charCount }} 字</span>
        <span v-if="t.hasTimeline" class="tcard-stat mono">{{ t.segmentCount }} 段</span>
        <span v-if="t.quality" class="tcard-stat warn mono">质量存疑</span>
        <div class="spacer"></div>
        <button class="btn ghost sm" :disabled="busy" @click="sendToOriginal">送原创区</button>
        <button v-if="canGenerate" class="btn sm" @click="generateNote">生成笔记</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 左侧竖线是"来源"的可视锚点，与徽标同色 */
.tcard {
  display: flex;
  gap: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-panel);
  overflow: hidden;
  margin-top: 8px;
}

.tcard-rail {
  flex: 0 0 3px;
  background: var(--text-dim);
}
.tcard-rail.tone-ok {
  background: var(--ok);
}
.tcard-rail.tone-ai {
  background: var(--ai);
}
.tcard-rail.tone-warn {
  background: var(--warn);
}

.tcard-main {
  flex: 1;
  min-width: 0;
  padding: 8px 10px 9px;
}

.tcard-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.tcard-stat {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
}
.tcard-stat.warn {
  color: var(--warn);
}

.spacer {
  flex: 1;
}

/* 预览是刻度尺排版：时间码等宽右对齐，形成一条竖直的时间轴 */
.tcard-peek {
  margin: 7px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.tcard-line {
  display: flex;
  gap: 9px;
  align-items: baseline;
  min-width: 0;
}

.tcard-time {
  flex: 0 0 auto;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.02em;
}

.tcard-text {
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.tcard-peek-plain {
  margin: 7px 0 0;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-muted);
  line-height: 1.6;
}

.dim {
  color: var(--text-dim);
}
</style>
