<script setup>
/**
 * 统一「阅读 / 编辑」内容块（v45）。
 *
 * 用户要求：「审阅区原文、加工区 AI 总结详情之间，个人手稿和原创区的编辑之间
 * 样式统一、增强模块微调后复用，且都默认阅读模式含行号且不可编辑，
 * 可切换编辑模式。」
 *
 * 实现思路：不是再造一个编辑器，而是把两个已有模块**组合**起来——
 *   · 阅读态：`RawTextBlock`（等宽 + 行号 + 卡内滚动，与审阅区原文完全同款）
 *     或 `renderMarkdown`（v70av：`renderImages` 打开时走这条，见下）
 *   · 编辑态：`MarkdownEditor`（Vditor：实时预览 / 源码 / 大纲 / 双链补全）
 *
 * 为什么要这样分：MarkdownEditor 的阅读模式（preview）不显示行号，
 * 而用户明确要「阅读模式含行号」——转写稿几百行，没有行号没法按行讨论。
 * 所以阅读态用带行号的原始文本，编辑态才交给富文本编辑器。
 *
 * 默认进入阅读态（`editing = false`）：打开页面先看清楚，再决定改不改。
 *
 * ## v70av：`renderImages`（原创区专用）
 *
 * 用户 2026-11-26 截图报「原创区里 `![[assets/xxx.png]]` 只显示成一行源码」。
 * 原因是阅读态走 `RawTextBlock`（逐行纯文本 + 行号），嵌入语法不会被解析。
 *
 * 用户明确选择：**原创稿的阅读态直接渲染图片**（接受失去行号）。
 * 因此加了 `renderImages` 开关，**只有原创区打开它** ——
 * 审阅区/加工区仍然是转写稿场景，需要「第 42 行」这种定位能力，不能跟着变。
 */
import { computed, nextTick, ref } from 'vue'
import RawTextBlock from './RawTextBlock.vue'
import MarkdownEditor from './MarkdownEditor.vue'
import FullTextModal from './FullTextModal.vue'
import { renderMarkdown } from '../utils/markdown'

const props = defineProps({
  modelValue: { type: String, default: '' },
  /** 头部标题（如「个人手稿」「原创稿」） */
  label: { type: String, default: '内容' },
  /** 阅读态空提示 */
  emptyText: { type: String, default: '（还没有内容）' },
  /** 编辑态高度 */
  minHeight: { type: String, default: '200px' },
  /** 编辑态是否用紧凑编辑器（无工具栏） */
  compact: { type: Boolean, default: false },
  /** 阅读态最大高度 */
  maxHeight: { type: String, default: '40vh' },
  /** 是否允许切换编辑（false = 纯阅读） */
  editable: { type: Boolean, default: true },
  /** 详情还在加载（v70w）：此时不要显示「0 字」—— 那会让用户以为内容丢了，
   *  而元信息行同时显示着真实字数，两者自相矛盾。 */
  loading: { type: Boolean, default: false },
  /**
   * 阅读态**渲染 Markdown**（含 `![[图片]]` 嵌入），而不是逐行纯文本。
   *
   * 只有原创区该开：那里是"写文章"，需要完整排版（粗体、列表、图片）。
   *
   * ## v71s（2026-11-30）：审阅区也需要看到图，但不能丢行号
   *
   * 用户截图报「阅读在插入文件入库前并不会完全加载图片」——
   * 审阅区正文第一行是 `![[assets/屏幕截图_342.png]]`，显示成源码。
   *
   * 但审阅区不能直接开这个开关：它是转写稿场景，用户要「阅读模式含行号」，
   * 走整篇 Markdown 渲染会丢掉行号（反而退步）。
   *
   * 所以拆成两级：
   *   · `renderImages`（原创区）：整篇 Markdown 渲染
   *   · `renderInlineImages`（审阅区/加工区）：只有图片那一行渲染成图，
   *     其余行照旧带行号
   */
  renderImages: { type: Boolean, default: false },
  /**
   * 阅读态把 `![[xxx.png]]` 单独渲染成缩略图，**但保留行号**（v71s）。
   *
   * 与 `renderImages` 的区别：不解析其他 Markdown 语法，只替换图片行。
   * 审阅区/加工区用这个 —— 既能看到插入的图，又不丢「第 42 行」的定位能力。
   */
  renderInlineImages: { type: Boolean, default: false }
})

const emit = defineEmits(['update:modelValue', 'save', 'error', 'editing-change'])

/**
 * 编辑态的 v-model 代理。
 *
 * 不能直接 `v-model="modelValue"`：props 是只读的，Vditor 输入时
 * 会写回 prop → ESLint 报 vue/no-mutating-props，运行时也会告警。
 */
const localValue = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v)
})

const editing = ref(false)
const editorRef = ref(null)
const modal = ref(null)

/** 阅读态显示前几行（用户要求「只显示部分内容，点详情看全部」）。 */
const lines = computed(() => {
  const t = String(props.modelValue || '')
  if (!t.trim()) return []
  return t.replace(/\r\n/g, '\n').split('\n')
})

function openFull() {
  modal.value?.open()
}

const count = computed(() => String(props.modelValue || '').trim().length)

/**
 * 阅读态渲染出的 HTML（只在 `renderImages` 时用）。
 *
 * **`v-html` 在这里是安全的**，理由在 `utils/markdown.js` 里已经写成约定：
 * `renderMarkdown` 先 `escapeHtml` 再套标签，任何标签都不来自原文；
 * 链接只放行 http(s)/mailto/站内相对路径，`javascript:` 降级成纯文本。
 * 也就是说它输出的 HTML 结构完全由该函数的字符串字面量决定，
 * 用户内容只以**转义后的文本**出现在里面。
 *
 * 唯一需要留意的：`![[图片]]` 会被拼成 `<img src>` —— src 走
 * `/api/upload/file?path=` 且经 `encodeURIComponent`，不会逃出引号。
 */
const renderedHtml = computed(() =>
  props.renderImages ? renderMarkdown(String(props.modelValue || '')) : ''
)

function startEdit() {
  editing.value = true
  // v70r：把编辑态告诉父组件 —— 配图工具栏等"只在编辑时才有意义"的控件
  // 要据此显示/隐藏（用户 2026-11-24：「底部配图模块去掉，
  // 编辑模式中有这功能」）。
  emit('editing-change', true)
}

function finish() {
  editing.value = false
  emit('editing-change', false)
  emit('save')
}

function onError(msg) {
  emit('error', msg)
}

/**
 * 供父组件调用（原创区「套模板」「插入链接」要往编辑器里塞文本）。
 *
 * 阅读态没有编辑器实例：直接更新 modelValue 即可（v-model 会带进去），
 * 等用户点「编辑」时编辑器用当前 modelValue 初始化。
 */
function setValue(v) {
  emit('update:modelValue', v)
  if (editing.value) editorRef.value?.setValue?.(v)
}

/** 切到编辑态并聚焦（插入链接后要能继续打字）。 */
async function focus() {
  if (!editing.value) editing.value = true
  await nextTick()
  editorRef.value?.focus?.()
}

defineExpose({ startEdit, finish, setValue, focus, editorRef })
</script>

<template>
  <div class="ce">
    <div class="ce-head">
      <span class="ce-label">{{ label }}</span>
      <!--
        v71v（用户 2026-11-30 截图）：原来这里无条件写 `{{ count }} 字`。

        列表为空 / 条目还没选中时 `count` 是 0，于是标题行出现
        「📄 原文 **0 字** 阅读模式」—— 看起来像"正文丢了"，
        实际只是没选中任何条目，下面还有一句"还没有待审阅的素材"。

        现在空内容不显示字数（和"加载中不显示"同理）：
        **没有内容时说"0 字"是误导，不该假装精确。**
      -->
      <span v-if="loading" class="badge dim">加载中…</span>
      <span v-else-if="count > 0" class="badge">{{ count }} 字</span>
      <span v-if="!editing" class="ce-mode dim">
        {{ renderImages ? '阅读模式 · 渲染图片 · 不可编辑' : '阅读模式 · 带行号 · 不可编辑' }}
      </span>
      <span v-else class="ce-mode dim">编辑模式</span>
      <div class="spacer" style="flex: 1"></div>
      <button
        v-if="!editing && lines.length && !renderImages"
        class="btn ghost sm"
        title="打开全文（Esc 关闭）"
        @click="openFull"
      >
        详情
      </button>
      <!--
        v70k（用户 2026-11-23）：「在原创稿一行【编辑】的左边加一个
        【稿件入库】的按钮」。给父组件一个插入自有动作的位置，
        避免每处都改这个组件的 props（它被四处复用，加一堆布尔开关会失控）。
      -->
      <slot name="actions" />
      <button v-if="editable && !editing" class="btn ghost sm" @click="startEdit">✎ 编辑</button>
      <!--
        v71s（用户 2026-11-30）：「完成不如保存有用，可以去掉」。

        原来这里有个「✓ 完成」，功能与编辑区工具条里的「保存」完全重合
        （两者都走 `finish()`：保存 + 退出编辑态）。两个按钮做同一件事，
        用户还要猜该点哪个。

        现在只留「保存」——它在编辑器工具条右侧，紧挨着字数统计，
        位置更符合"编辑完就保存"的心智。编辑态退出由它一并完成。
      -->
    </div>

    <!-- 阅读态 A：渲染 Markdown（含 ![[图片]] 嵌入）—— 仅原创区（renderImages） -->
    <div v-if="!editing && renderImages" class="ce-md" :style="{ maxHeight }">
      <div v-if="!renderedHtml" class="dim ce-empty">{{ emptyText }}</div>
      <!-- eslint-disable-next-line vue/no-v-html -->
      <div v-else class="ce-md-body" v-html="renderedHtml"></div>
    </div>

    <!-- 阅读态 B：带行号的只读框（与审阅区原文同一个组件） -->
    <RawTextBlock
      v-else-if="!editing"
      :text="modelValue"
      :empty-text="emptyText"
      :max-height="maxHeight"
      :preview-lines="8"
      :render-images="renderImages || renderInlineImages"
      headless
    />

    <!-- 编辑态：富文本编辑器（实时预览 / 源码 / 双链） -->
    <MarkdownEditor
      v-else
      ref="editorRef"
      v-model="localValue"
      :compact="compact"
      :min-height="minHeight"
      @save="finish"
      @error="onError"
    />

    <!-- 弹窗放最后：夹在 v-if / v-else 之间会打断指令配对 -->
    <FullTextModal ref="modal" :title="label" :lines="lines" />
  </div>
</template>

<style scoped>
.ce-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.ce-label {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 550;
  color: var(--text-muted);
}
.ce-mode {
  font-size: calc(10.5px * var(--fs-scale, 1));
}
@media (max-width: 720px) {
  .ce-mode {
    display: none; /* 窄屏让位给标题与按钮 */
  }
}

/* 阅读态 A：渲染 Markdown（原创区）。观感对齐 RawTextBlock —— 
   同样的内边距、同样的卡内滚动、同样的圆角与背景，切换时不跳一下。 */
.ce-md {
  overflow: auto;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm, 6px);
  background: var(--bg-input);
}
.ce-empty {
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 4px 2px;
}
.ce-md-body {
  font-size: calc(13px * var(--fs-scale, 1));
  line-height: 1.75;
  color: var(--text);
  word-break: break-word;
}
.ce-md-body :deep(h1),
.ce-md-body :deep(h2),
.ce-md-body :deep(h3),
.ce-md-body :deep(h4) {
  margin: 14px 0 6px;
  line-height: 1.4;
}
.ce-md-body :deep(h1) {
  font-size: 1.4em;
}
.ce-md-body :deep(h2) {
  font-size: 1.22em;
}
.ce-md-body :deep(h3) {
  font-size: 1.08em;
}
.ce-md-body :deep(p) {
  margin: 6px 0;
}
.ce-md-body :deep(ul),
.ce-md-body :deep(ol) {
  margin: 6px 0;
  padding-left: 1.6em;
}
.ce-md-body :deep(li) {
  margin: 2px 0;
}
.ce-md-body :deep(blockquote) {
  margin: 8px 0;
  padding: 2px 0 2px 10px;
  border-left: 3px solid var(--border);
  color: var(--text-dim);
}
.ce-md-body :deep(code) {
  font-family: var(--font-mono, monospace);
  font-size: 0.92em;
  padding: 1px 4px;
  border-radius: 3px;
  background: var(--bg-hover, rgba(127, 127, 127, 0.12));
}
.ce-md-body :deep(pre) {
  margin: 8px 0;
  padding: 8px 10px;
  overflow: auto;
  border-radius: var(--radius-sm, 6px);
  background: var(--bg-hover, rgba(127, 127, 127, 0.1));
}
.ce-md-body :deep(pre code) {
  padding: 0;
  background: transparent;
}
/* 图片：**这是本次改动的目的**。限宽不限高，窄图不放大（避免糊）。 */
.ce-md-body :deep(img) {
  max-width: 100%;
  height: auto;
  border-radius: var(--radius-sm, 6px);
  margin: 8px 0;
  display: block;
}
.ce-md-body :deep(hr) {
  border: 0;
  border-top: 1px solid var(--border);
  margin: 12px 0;
}
.ce-md-body :deep(a) {
  color: var(--accent);
  text-decoration: none;
}
.ce-md-body :deep(a:hover) {
  text-decoration: underline;
}
</style>
