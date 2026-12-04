<script setup>
/**
 * 全文详情弹窗（v45 从 ParseSection 抽出；v46 提升为通用组件）。
 *
 * 采集区审阅、加工区 AI 总结详情、个人手稿、原创稿的「查看全部」都开它 ——
 * 四处用同一个弹窗，行号 / 复制 / 删除的行为才不会各写一套。
 *
 * Teleport 到 body，不受卡片 overflow 裁剪；Esc 关闭。
 *
 * v45 两处扩展：
 *   · 正文改为**带行号**（与 RawTextBlock 的阅读态同一套观感）——
 *     用户要求「审阅区原文默认阅读模式含行号」；
 *   · 头部可选「✕ 删除」按钮：审阅素材要能在看正文时就地删掉
 *     （删除会连 A 层源文件一起删，条目随即从待加工队列消失）。
 */
import { ref, computed, onMounted, onUnmounted, inject } from 'vue'
// v73（遗留项 #17）：详情弹窗也要能看图 —— 与 RawTextBlock 共用分段逻辑
import { splitWikiImageLine } from '../utils/markdown'

const props = defineProps({
  title: { type: String, default: '原文' },
  /** 原文行数组（内部拼全文） */
  lines: { type: Array, default: () => [] },
  /** 是否显示删除按钮 */
  deletable: { type: Boolean, default: false },
  /** 删除按钮是否禁用（删除中） */
  deleting: { type: Boolean, default: false }
})
const emit = defineEmits(['delete'])

const toast = inject('toast')
const show = ref(false)

const fullText = computed(() => props.lines.join('\n'))
/** v73：每行拆成文本/图片段，带行号看全文时也能看到图 */
const segLines = computed(() => props.lines.map((ln) => splitWikiImageLine(ln)))

function open() {
  show.value = true
}

function close() {
  show.value = false
}

async function copyFull() {
  try {
    await navigator.clipboard.writeText(fullText.value)
    toast?.('已复制全文', 'success')
  } catch (e) {
    toast?.('复制失败：' + e.message, 'error')
  }
}

function askDelete() {
  emit('delete')
}

function onKey(e) {
  if (e.key === 'Escape') show.value = false
}
onMounted(() => window.addEventListener('keydown', onKey))
onUnmounted(() => window.removeEventListener('keydown', onKey))

defineExpose({ open, close })
</script>

<template>
  <Teleport to="body">
    <div v-if="show" class="full-mask" @click.self="show = false">
      <div class="full-panel">
        <div class="full-head">
          <b>{{ title }}</b>
          <span class="dim">{{ lines.length }} 行</span>
          <div style="flex: 1"></div>
          <button class="btn ghost sm" @click="copyFull">复制全文</button>
          <!-- 原文旁的删除入口：看正文时就地决定这条素材要不要 -->
          <button
            v-if="deletable"
            class="btn ghost sm full-del"
            :disabled="deleting"
            @click="askDelete"
          >
            {{ deleting ? '删除中…' : '✕ 删除' }}
          </button>
          <button class="btn ghost sm" @click="show = false">关闭 (Esc)</button>
        </div>
        <!-- 带行号：与内容框阅读态同款，方便按行讨论 -->
        <div class="full-body">
          <div v-for="(ln, i) in segLines" :key="i" class="full-line">
            <span class="full-ln">{{ i + 1 }}</span>
            <span class="full-lt">
              <template v-for="(seg, j) in ln" :key="j">
                <template v-if="seg.kind === 'image'">
                  <a :href="seg.src" target="_blank" rel="noopener" :title="seg.rel">
                    <img
                      class="full-img"
                      :src="seg.src"
                      :alt="seg.alt"
                      loading="lazy"
                      @error="$event.target.classList.add('full-img-bad')"
                    />
                  </a>
                  <span class="dim">{{ seg.rel }}</span>
                </template>
                <template v-else>{{ seg.text }}</template>
              </template>
            </span>
          </div>
          <div v-if="!lines.length" class="dim" style="padding: 4px 10px">（这条素材没有正文）</div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
/* 全文放大：Teleport 到 body，不受卡片 overflow 裁剪 */
.full-mask {
  position: fixed;
  inset: 0;
  z-index: 9000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(0, 0, 0, 0.55);
}
.full-panel {
  width: min(1000px, 94vw);
  height: min(86vh, 900px);
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-lg);
  background: var(--bg-panel, #1b1d21);
  border: 1px solid var(--border);
  box-shadow: 0 18px 60px rgba(0, 0, 0, 0.45);
  overflow: hidden;
}
.full-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--border);
  font-size: calc(12.5px * var(--fs-scale, 1));
}
.full-del {
  color: var(--danger);
  border-color: color-mix(in srgb, var(--danger) 45%, transparent);
}
.full-del:hover:not(:disabled) {
  border-color: var(--danger);
}

/* 正文：等宽 + 行号，与 RawTextBlock 阅读态同一观感 */
.full-body {
  flex: 1;
  margin: 0;
  padding: 12px 0;
  overflow: auto;
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: calc(13px * var(--fs-scale, 1));
  line-height: 1.8;
}
.full-line {
  display: flex;
  gap: 12px;
  padding: 0 16px;
  white-space: pre-wrap;
  word-break: break-word;
}
.full-ln {
  flex: none;
  width: 34px;
  text-align: right;
  color: var(--text-dim);
  opacity: 0.6;
  user-select: none;
}
.full-lt {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--text);
}
/* v73：全文弹窗也内联显示 wiki 图片（点击看原图） */
.full-img {
  display: inline-block;
  max-width: min(480px, 100%);
  max-height: 320px;
  border-radius: 6px;
  vertical-align: middle;
  margin: 2px 4px 2px 0;
}
.full-img-bad {
  min-width: 120px;
  min-height: 40px;
  outline: 1px dashed var(--warn);
}
</style>
