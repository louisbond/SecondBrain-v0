<script setup>
/**
 * 内容框（RawTextBlock）—— 展示/编辑一段正文的**唯一实现**。
 *
 * 用户要求（2026-11-18）：
 *   「审阅区原文、加工区 AI 总结详情之间，个人手稿和原创区的编辑之间
 *     样式统一、增强模块微调后复用，且都默认阅读模式含行号且不可编辑，
 *     可切换编辑模式。」
 *
 * 因此本组件的默认形态是**阅读模式**：
 *   · 带行号的等宽框，不可编辑（行号很重要 —— 转写稿几百行，
 *     用户会说「第 42 行那句不对」，没有行号只能靠眼睛数）；
 *   · 内容可编辑时（`editable`），头部出现「✎ 编辑」按钮，
 *     点一下才切到编辑态；编辑完点「✓ 完成」回到阅读态。
 * 不再默认展开/收起 —— 用户明确要求取消展开收起（v45）。
 */
import { computed, ref, watch } from 'vue'
import FullTextModal from './FullTextModal.vue'
import { splitWikiImageLine } from '../utils/markdown'

const props = defineProps({
  /** 只读内容 */
  text: { type: String, default: '' },
  /** 可编辑内容（配合 v-model 使用） */
  modelValue: { type: String, default: '' },
  /** 是否允许切换到编辑模式 */
  editable: { type: Boolean, default: false },
  /** 头部标题（如「原文」「AI 总结详情」） */
  label: { type: String, default: '原文' },
  /** 来源标签（如「语音转写」），空则不显示 */
  source: { type: String, default: '' },
  /** 字数徽标文字；留空则按内容长度自动算 */
  countText: { type: String, default: '' },
  /** 空内容时的提示 */
  emptyText: { type: String, default: '（没有原文内容）' },
  /** 框的最大高度（CSS 值），长文靠卡内滚动不撑高页面 */
  maxHeight: { type: String, default: '32vh' },
  /** 进入编辑态时的 textarea 行数下限 */
  editRows: { type: Number, default: 12 },
  /** 不渲染头部（label/字数/编辑按钮）—— 由外层组件自己画工具条时用 */
  headless: { type: Boolean, default: false },
  /**
   * 阅读态只显示前 N 行（v46 用户要求）。
   *
   * 用户原话：「审阅的内容格子还是要有的，只显示部分内容，点击详情后再看全部」。
   * 格子有意义（一眼看出有没有内容、大概多长），但整篇铺开会把页面顶长；
   * 所以截断 + 「详情」开全屏弹窗。0 = 不截断（弹窗内部用）。
   */
  previewLines: { type: Number, default: 8 },
  /** 是否显示「详情」按钮（弹窗打开全文） */
  detailable: { type: Boolean, default: true },
  /**
   * 阅读态是否把 `![[xxx.png]]` 单独渲染成图片（v71s，2026-11-30）。
   *
   * ## 为什么需要（用户截图：审阅区看不到插入的图）
   *
   * 用户：「阅读在插入文件入库前并不会完全加载图片」。
   * 截图里正文第一行是 `![[assets/屏幕截图_342.png]]`，下面是正常文本。
   *
   * 根因：审阅区走本组件（逐行纯文本），嵌入语法不会被解析，
   * 于是永远显示成一行源码。图片其实一直躺在 vault 里、接口也能读
   * （`/api/upload/file`），只是**从来没被渲染过**。
   *
   * ## 为什么不做成整个 Markdown 渲染
   *
   * 审阅区/加工区是转写稿场景，用户明确要「阅读模式含行号」——
   * 改走 `renderMarkdown` 会丢掉行号，反而退步。
   *
   * 所以只做**最小增强**：图片那一行渲染成缩略图，其余行照旧带行号。
   * 行号仍然连续（图片行也占一个号），不影响"第 42 行"这种讨论。
   */
  renderImages: { type: Boolean, default: false }
})

const emit = defineEmits(['update:modelValue', 'save'])

/** 是否处于编辑态。默认 false = 阅读模式（含行号、不可编辑）。 */
const editing = ref(false)

/** 当前内容：编辑态取 modelValue，阅读态取 text */
const content = computed(() => (props.editable && editing.value ? props.modelValue : props.text))

const count = computed(() => {
  if (props.countText) return props.countText
  return `${String(content.value || '').trim().length} 字`
})

/** 按行切分；空内容时给空数组（由模板显示空提示）。 */
const lines = computed(() => {
  const t = String(content.value || '')
  if (!t.trim()) return []
  return t.replace(/\r\n/g, '\n').split('\n')
})

const empty = computed(() => lines.value.length === 0)

/** 实际渲染的行（阅读态按 previewLines 截断）。 */
const shownLines = computed(() => {
  const n = Number(props.previewLines) || 0
  if (!n || n <= 0) return lines.value
  return lines.value.slice(0, n)
})

/** 是否被截断（还有没显示的行）。 */
const truncated = computed(() => shownLines.value.length < lines.value.length)
const restCount = computed(() => Math.max(0, lines.value.length - shownLines.value.length))

// v73（遗留项 #17）：图片分段逻辑与 FullTextModal 共用同一份，
// 避免两处正则漂移（原来这里要求整行只有一张图，行内有文字就显示源码）。
const splitLine = splitWikiImageLine

/**
 * 图片行豁免 previewLines 截断：正文里图片常在第 9 行以后，
 * 预览截到 8 行时图片永远不渲染，「查看全部」弹窗又是纯文本 —— 用户
 * 从头到尾都看不到图。这里把含图片的后续行补进来（只补图片行，不破坏预览长度）。
 */
const renderRows = computed(() => {
  if (!props.renderImages) {
    return shownLines.value.map((ln, i) => ({
      kind: 'text',
      text: ln,
      lineNo: i + 1,
      segs: [{ kind: 'text', text: ln }]
    }))
  }
  const rows = shownLines.value.map((ln, i) => ({ text: ln, segs: splitLine(ln), lineNo: i + 1 }))
  const shownCount = rows.length
  for (let i = shownCount; i < lines.value.length; i += 1) {
    const ln = lines.value[i]
    const segs = splitLine(ln)
    if (segs.some((s) => s.kind === 'image')) {
      rows.push({ text: ln, segs, lineNo: i + 1 }) // 真实行号，不能跳号
    }
  }
  return rows.map((r) => ({
    kind: r.segs.length === 1 && r.segs[0].kind === 'text' ? 'text' : 'mixed',
    text: r.text,
    segs: r.segs,
    lineNo: r.lineNo
  }))
})

const modal = ref(null)

function openFull() {
  modal.value?.open()
}

/** 内容被外部清空（切换条目）时退出编辑态，避免把上一篇的编辑态带过去。 */
watch(
  () => props.modelValue,
  (v) => {
    if (props.editable && editing.value && !String(v || '').trim()) editing.value = false
  }
)

function onInput(e) {
  emit('update:modelValue', e.target.value)
}

function startEdit() {
  if (!props.editable) return
  editing.value = true
}

function finishEdit() {
  editing.value = false
  emit('save', props.modelValue)
}
</script>

<template>
  <div class="rtb">
    <div v-if="!headless" class="rtb-head">
      <span class="rtb-label">{{ label }}</span>
      <span class="badge">{{ count }}</span>
      <span v-if="source" class="dim rtb-source">{{ source }}</span>
      <div class="spacer" style="flex: 1"></div>
      <!-- 阅读模式：内容非空且允许编辑时才给「编辑」入口 -->
      <button
        v-if="editable && !editing"
        class="btn ghost sm"
        :disabled="empty"
        :title="empty ? '还没有内容可编辑' : '切换到编辑模式'"
        @click="startEdit"
      >
        ✎ 编辑
      </button>
      <button v-else-if="editable && editing" class="btn sm" @click="finishEdit">✓ 完成</button>
      <!-- 详情：与「编辑」并列；截断时用户得有个地方看全文 -->
      <button
        v-if="detailable && !editing && !empty"
        class="btn ghost sm"
        title="打开全文（Esc 关闭）"
        @click="openFull"
      >
        详情
      </button>
    </div>

    <!-- 编辑态：与阅读态同一套外观，换成 textarea（编辑时行号会漂，故不给行号） -->
    <textarea
      v-if="editing"
      class="rtb-box rtb-box--edit"
      :value="modelValue"
      :rows="editRows"
      :style="{ maxHeight }"
      :placeholder="emptyText"
      spellcheck="false"
      @input="onInput"
    ></textarea>

    <!-- 阅读态：带行号，不可编辑。
         v71s：renderImages 打开时，图片行渲染成缩略图（行号仍保留）。 -->
    <div v-else class="rtb-box" :style="{ maxHeight }">
      <div v-if="empty" class="dim rtb-empty">{{ emptyText }}</div>
      <div v-for="(row, i) in renderRows" v-else :key="i" class="rtb-line">
        <span class="rtb-ln">{{ row.lineNo }}</span>
        <!-- v73：一行内文本/图片混排，图片前后文字都保留 -->
        <span class="rtb-lt" :class="{ 'rtb-img-line': row.kind === 'mixed' }">
          <template v-for="(seg, j) in row.segs" :key="j">
            <template v-if="seg.kind === 'image'">
              <a :href="seg.src" target="_blank" rel="noopener" :title="seg.rel">
                <img
                  class="rtb-img"
                  :src="seg.src"
                  :alt="seg.alt"
                  loading="lazy"
                  @error="$event.target.classList.add('rtb-img-bad')"
                />
              </a>
              <span class="dim rtb-img-name">{{ seg.rel }}</span>
            </template>
            <template v-else>{{ seg.text }}</template>
          </template>
        </span>
      </div>
      <!-- 截断提示：明确写出「还有几行」，并给一键看全文 -->
      <div v-if="truncated" class="rtb-more">
        <span class="dim">…… 还有 {{ restCount }} 行</span>
        <button class="btn ghost sm" @click="openFull">查看全部（{{ lines.length }} 行）</button>
      </div>
    </div>
    <FullTextModal ref="modal" :title="label" :lines="lines" />
  </div>
</template>

<style scoped>
.rtb-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.rtb-label {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 550;
  color: var(--text-muted);
}

.rtb-source {
  font-size: calc(11.5px * var(--fs-scale, 1));
}

/* 正文框：等宽 + 卡内滚动（长转写稿不该把页面撑长） */
.rtb-box {
  border: 1px solid var(--line, #33353d);
  border-radius: var(--radius-md);
  background: var(--bg-soft, rgba(255, 255, 255, 0.02));
  min-height: 90px;
  overflow: auto;
  padding: 6px 0;
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.7;
}

/* 编辑态：跟只读框同一套外观，只是换成 textarea（无行号） */
.rtb-box--edit {
  display: block;
  width: 100%;
  padding: 8px 10px;
  color: var(--text);
  resize: vertical;
  /* textarea 有自己的默认字体，必须显式继承框里的等宽字体，
     否则编辑态和只读态看起来像两种东西。 */
  font-family: inherit;
  font-size: inherit;
  line-height: inherit;
}
.rtb-box--edit:focus {
  outline: none;
  border-color: var(--accent);
}

.rtb-line {
  display: flex;
  gap: 10px;
  padding: 0 10px;
  white-space: pre-wrap;
  word-break: break-word;
}

.rtb-ln {
  flex: none;
  width: 30px;
  text-align: right;
  color: var(--text-dim);
  opacity: 0.6;
  user-select: none;
}

.rtb-lt {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--text);
}

/* 图片行（v71s）：缩略图 + 文件名，行号仍占位保持对齐 */
.rtb-img-line {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 2px 0;
}
.rtb-img {
  display: block;
  /* 缩略图不铺满 —— 转写稿里图片是"有这张图"的提示，
     真要看清得点开（锚点指向原图，新标签打开） */
  max-width: min(320px, 100%);
  max-height: 180px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--bg-elevated);
  object-fit: contain;
}
/* 图片 404 时显示成一个可见的坏块，而不是"什么都没有" */
.rtb-img-bad {
  min-width: 120px;
  min-height: 40px;
  outline: 1px dashed var(--warn);
}
.rtb-img-name {
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1.6;
  word-break: break-all;
}

.rtb-more {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px 2px;
  font-size: calc(11px * var(--fs-scale, 1));
  border-top: 1px dashed var(--line);
  margin-top: 4px;
}

.rtb-empty {
  padding: 6px 10px;
  font-size: calc(12px * var(--fs-scale, 1));
}
</style>
