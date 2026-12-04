<script setup>
/**
 * 统一 Markdown 编辑器（原创区 / 加工区手稿 / 阅读页手稿三处共用）。
 *
 * 参考 Obsidian：实时预览（IR）/ 源码（SV）/ 阅读三模式、`[[` 双链补全、
 * Ctrl+K 插入链接、大纲、字数与阅读时间、粘贴/拖拽图片直接入库。
 * 参考思源笔记：`/` 斜杠命令插入块、Ctrl+S 保存。
 *
 * 为什么自己封一层：三处需求不同（全功能 / 紧凑），但 Vditor 的三个坑
 * （cache.id 必填、cdn 必须本地、构造是异步的）只该修一次；
 * 双链与图片入库要走本站接口，Vditor 自带 upload/hint 不认 `[[...]]`。
 */
import { ref, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { uploadApi } from '../api/client'
import EditorToolbar from './editor/EditorToolbar.vue'
import { useEditorMode, applyPreviewOnly } from '../composables/useEditorMode'
import { useImageDrop } from '../composables/useImageDrop'
import { useFileInsert } from '../composables/useFileInsert'
import { useLinkPicker } from '../composables/useLinkPicker'
import { TOOLBAR_MOBILE, TOOLBAR_FULL, toggleMark } from '../composables/useEditorTools'
import LinkPicker from './editor/LinkPicker.vue'
import 'vditor/dist/index.css'
import { applyEditorTheme, currentTheme, observeTheme } from './editor/vditorSetup'
import { buildVditorOptions } from './editor/vditorOptions'

const props = defineProps({
  modelValue: { type: String, default: '' },
  placeholder: {
    type: String,
    default: '开始写… 输入 / 插入块，输入 [[ 引用一篇笔记'
  },
  minHeight: { type: String, default: '340px' },
  /** 紧凑模式：不要工具栏与模式切换，只留输入区（加工区手稿用） */
  compact: { type: Boolean, default: false },
  readonly: { type: Boolean, default: false },
  autofocus: { type: Boolean, default: false }
})

const emit = defineEmits(['update:modelValue', 'ready', 'save', 'error'])

const host = ref(null)
const mountEl = ref(null)
const editor = ref(null)
const loading = ref(true)
const failed = ref('')
const outlineOn = ref(false)
const stats = ref({ chars: 0, minutes: 1 })
/** v71ad：工具栏档位（完整 20 项 / 精简移动端 8 项） */
const toolbarVariant = ref('full')

// ---------------- 初始化 ----------------
function waitReady(ed, timeout = 9000) {
  return new Promise((resolve, reject) => {
    const started = Date.now()
    const tick = () => {
      if (ed && ed.vditor) return resolve(ed)
      if (Date.now() - started > timeout) return reject(new Error('编辑器初始化超时'))
      setTimeout(tick, 60)
    }
    tick()
  })
}

async function ensureEditor() {
  // 模式切换会先把 editor.value 置空再来这里 → 走重建分支
  if (editor.value) return editor.value
  const { default: Vditor } = await import('vditor')
  const theme = currentTheme()
  // 选项集中在 editor/vditorOptions.js（v67 抽出，本文件守 500 行棘轮）
  const ed = new Vditor(
    mountEl.value,
    buildVditorOptions({
      compact: props.compact,
      readonly: props.readonly,
      mode: mode.value,
      minHeight: props.minHeight,
      placeholder: props.placeholder,
      theme,
      toolbar: toolbarVariant.value === 'mobile' ? TOOLBAR_MOBILE : TOOLBAR_FULL,
      handlers: {
        // v71ad：自定义按钮的点击实现全在 composables/useEditorTools.js
        tools: {
          wikilink: () => openPickerByShortcut('note'),
          attach: () => pickFile(),
          tag: () => openPickerByShortcut('tag'),
          embed: () => openPickerByShortcut('embed'),
          highlight: () => {
            toggleMark(editor.value)
            queueEmit()
            syncStats()
          },
          mobileTools: () => toggleMobileTools()
        },
        onInput: () => {
          // Vditor 的 input 先于 DOM 稳定，延一帧再读光标
          nextTick(() => {
            syncStats()
            maybeOpenLinkPicker()
          })
          queueEmit()
        },
        onAfter: () => {
          loading.value = false
          if (props.modelValue) {
            try {
              ed.setValue(props.modelValue)
            } catch {
              /* init 竞态：watch 会补 */
            }
          }
          syncStats()
          if (props.readonly || mode.value === 'preview') applyPreviewOnly(ed)
          if (props.autofocus) ed.focus()
          emit('ready', ed)
        }
      }
    })
  )
  editor.value = ed
  await waitReady(ed)
  return ed
}

// ---------------- 模式 ----------------
// v71ad：重建逻辑抽出来给「工具栏档位切换」复用 —— Vditor 的 toolbar
// 只在构造时生成，切换档位必须走和模式切换一样的 destroy → 等待 → 重建。
const rebuildEditor = async (next, val) => {
  const ed = editor.value
  try {
    ed?.destroy?.()
  } catch {
    /* 已卸载 */
  }
  // Vditor 的 destroy 是异步的（内部有 setTimeout 清理 CodeMirror 定时器），
  // 而且旧实例的 DOM 会留在挂载点里。不清空就重建，新旧两套 DOM 混在一起 ——
  // 表现是切了模式但界面还是旧的，控制台还会报 undoStack/lastText 未定义。
  if (mountEl.value) mountEl.value.innerHTML = ''
  await new Promise((r) => setTimeout(r, 600))
  editor.value = null
  const fresh = await ensureEditor()
  fresh.setValue?.(val)
  // 纯阅读：Vditor 没有 preview 模式，手动纠正
  if (next === 'preview') {
    applyPreviewOnly(fresh)
  }
  /*
   * v71j（用户 2026-11-29）：「实时模式下左边不显示内容」。
   *
   * ## 这里原来有一句 `fresh.setPreviewMode?.('editor')`
   *
   * 本意是「源码模式不该挂预览分栏」，但它**恰恰是实时模式左栏空白的
   * 元凶**。看 Vditor `ts/ui/setPreviewMode.ts` 的实现：
   *
   *     case "editor":
   *       vditor.sv.element.style.display = "block";   // ← 无条件打开 sv
   *       vditor.preview.element.style.display = "none";
   *
   * 它的语义是「**源码模式**下不要预览分栏」，不是"隐藏 sv"。
   * 在 ir 模式下调它 = 把一栏空的 `.vditor-sv` 塞进来，与 `.vditor-ir`
   * 左右并排。实测（CDP）：
   *
   *     .vditor-sv  display=block  w=518  textLen=0
   *     .vditor-ir  display=block  w=499  textLen=21
   *
   * 用户看到的"左半边空的"就是那栏空 sv；真内容一直在 ir 里，被挤到右边。
   * 而 `setEditMode` 的 ir 分支本来已经 `sv.style.display='none'` ——
   * 我们自己又把它打开了。
   *
   * ## 现在
   *
   * 不用这个 API。`preview.mode='editor'` 已在 `vditorOptions.js` 的
   * 构造选项里定死（见那里的注释），`setEditMode` 初始化时会据它处理，
   * 不需要运行时再纠。删掉这一段，ir 模式就只剩 ir 一栏。
   */
  syncStats()
}

const {
  mode,
  switching,
  setMode,
  modes: MODES
} = useEditorMode({
  getEditor: () => editor.value,
  getValue: () => editor.value?.getValue?.() ?? props.modelValue ?? '',
  rebuild: rebuildEditor
})

// ---------------- 值同步 ----------------
let emitTimer = null
function queueEmit() {
  clearTimeout(emitTimer)
  emitTimer = setTimeout(() => {
    const v = editor.value?.getValue?.() ?? ''
    if (v !== props.modelValue) emit('update:modelValue', v)
  }, 120)
}

watch(
  () => props.modelValue,
  (v) => {
    const ed = editor.value
    if (!ed || !ed.vditor) return
    if ((ed.getValue?.() ?? '') === (v ?? '')) return
    try {
      ed.setValue(v ?? '')
    } catch {
      /* 正在重渲染，忽略 */
    }
  }
)

// ---------------- 统计 ----------------
function syncStats() {
  const raw = editor.value?.getValue?.() ?? ''
  const cjk = (raw.match(/[\u3400-\u9fff]/g) || []).length
  const latin = (raw.replace(/[\u3400-\u9fff]/g, ' ').match(/[A-Za-z0-9_]+/g) || []).length
  const chars = cjk + latin
  stats.value = { chars, minutes: Math.max(1, Math.round(chars / 300)) }
}

function toggleOutline() {
  outlineOn.value = !outlineOn.value
  try {
    editor.value?.vditor?.outline?.toggle(editor.value, outlineOn.value)
  } catch {
    /* 老版本无该 API：不影响正文 */
  }
}

// ---------------- 双链补全 ----------------
// v67：逻辑抽到 useLinkPicker（本文件守 500 行棘轮）。
const {
  picker,
  mode: pickerMode,
  maybeOpen: maybeOpenLinkPicker,
  openByShortcut: openPickerByShortcut,
  insert: insertFromPicker,
  step: stepPick,
  confirm: confirmPick
} = useLinkPicker({
  host,
  editor: () => editor.value,
  disabled: () => props.compact || props.readonly,
  onChanged: queueEmit,
  onStats: syncStats
})

/**
 * v71ad：切换工具栏档位。
 * 先保住正文再重建 —— 与模式切换共用 rebuildEditor（含 destroy 的 600ms 等待），
 * 否则工具栏按钮点了只换 state，界面还是旧的一套。
 */
async function toggleMobileTools() {
  if (props.compact || props.readonly || switching.value) return
  const val = editor.value?.getValue?.() ?? props.modelValue ?? ''
  toolbarVariant.value = toolbarVariant.value === 'full' ? 'mobile' : 'full'
  switching.value = true
  try {
    await rebuildEditor(mode.value, val)
  } catch (err) {
    console.warn('[MarkdownEditor] 工具栏切换失败：', err)
  } finally {
    switching.value = false
  }
}

// ---------------- 图片：粘贴 / 拖拽 ----------------
const { onPaste, onDrop } = useImageDrop({
  upload: async (file) => {
    const res = await uploadApi.screenshot(file)
    const embed = res.embed || `![[${res.relative}]]`
    editor.value?.insertValue(`\n${embed}\n`)
    queueEmit()
  },
  onError: (msg) => emit('error', msg)
})

// ---------------- 快捷键 ----------------
function onKeydown(e) {
  const mod = e.ctrlKey || e.metaKey

  if (picker.value.open) {
    if (e.key === 'ArrowDown') return (e.preventDefault(), stepPick(1))
    if (e.key === 'ArrowUp') return (e.preventDefault(), stepPick(-1))
    if (e.key === 'Enter') return (e.preventDefault(), confirmPick())
    if (e.key === 'Escape') {
      picker.value.open = false
      return e.preventDefault()
    }
  }

  if (mod && e.key.toLowerCase() === 's') return (e.preventDefault(), emit('save'))
  if (mod && e.key.toLowerCase() === 'k') return (e.preventDefault(), openPickerByShortcut())
  if (mod && e.shiftKey && e.key.toLowerCase() === 'o') {
    return (e.preventDefault(), toggleOutline())
  }
  if (mod && e.key.toLowerCase() === 'e') {
    e.preventDefault()
    const order = MODES.map((m) => m.key)
    setMode(order[(order.indexOf(mode.value) + 1) % order.length])
  }
}

// ---------------- 主题跟随 ----------------
/** 把当前主题应用到已建好的编辑器（含预览区内容样式）。 */
function applyTheme() {
  if (!editor.value?.vditor) return
  applyEditorTheme(editor.value, host.value)
}

let themeObserver = null

// ---------------- 生命周期 ----------------
onMounted(async () => {
  try {
    await ensureEditor()
    applyTheme()
  } catch (err) {
    loading.value = false
    failed.value = String(err?.message || err)
    emit('error', failed.value)
  }
  host.value?.addEventListener('keydown', onKeydown, true)
  themeObserver = observeTheme(applyTheme)
})

onBeforeUnmount(() => {
  host.value?.removeEventListener('keydown', onKeydown, true)
  themeObserver?.disconnect()
  themeObserver = null
  clearTimeout(emitTimer)
  try {
    editor.value?.destroy?.()
  } catch {
    /* 已卸载 */
  }
})

// ---------------- 插入文件（v67）----------------
// 用户要求「所有的编辑模式里都要有插入文件」。逻辑抽到 useFileInsert
// （MarkdownEditor 已在 500 行棘轮边缘）。图片嵌入、其它文件给链接，
// 分流规则在后端 /api/upload，前端只看返回的 embed。
const {
  fileEl,
  uploading: uploadingFile,
  pick: pickFile,
  onChosen: onFileChosen
} = useFileInsert({
  editor: () => editor.value,
  onChanged: queueEmit,
  onError: (msg) => emit('error', msg)
})

defineExpose({
  getValue: () => editor.value?.getValue?.() ?? '',
  setValue: (v) => editor.value?.setValue?.(v ?? ''),
  focus: () => editor.value?.focus?.(),
  setMode,
  editor
})
</script>

<template>
  <div ref="host" class="sb-editor" :class="{ compact }" @paste="onPaste" @drop="onDrop">
    <EditorToolbar
      v-if="!compact"
      :mode="mode"
      :modes="MODES"
      :outline="outlineOn"
      :chars="stats.chars"
      :minutes="stats.minutes"
      :readonly="readonly"
      :uploading="uploadingFile"
      :mobile-tools="toolbarVariant === 'mobile'"
      @set-mode="setMode"
      @toggle-outline="toggleOutline"
      @insert-link="openPickerByShortcut('note')"
      @insert-file="pickFile"
      @toggle-tools="toggleMobileTools"
      @save="emit('save')"
    />
    <!-- v67：插入文件的真控件（隐藏，靠工具栏按钮触发） -->
    <input
      ref="fileEl"
      type="file"
      style="display: none"
      accept="image/*,video/*,audio/*,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.md,.csv,.zip,.7z,.rar"
      @change="onFileChosen"
    />

    <div ref="mountEl" class="sb-editor-mount" :style="{ minHeight }"></div>

    <!--
      v67：紧凑模式（加工区个人手稿）没有工具栏，但用户要求
      「**所有**的编辑模式里都要有插入文件」，所以在这里补一个小按钮。
      浮在编辑器右上角，不占布局高度，也不抢手稿区的视觉重心。
    -->
    <button
      v-if="compact && !readonly"
      class="sb-mini-upload"
      :disabled="uploadingFile"
      :title="uploadingFile ? '上传中…' : '插入文件（图片会嵌入，其它文件给链接）'"
      @click="pickFile"
    >
      {{ uploadingFile ? '◷' : '⊞' }}
    </button>

    <div v-if="loading && !switching" class="sb-loading">编辑器加载中…</div>
    <div v-if="failed" class="sb-failed">编辑器不可用：{{ failed }}（文本仍可复制保存）</div>

    <LinkPicker
      :mode="pickerMode"
      :open="picker.open"
      :left="picker.left"
      :top="picker.top"
      :items="picker.items"
      :active="picker.active"
      @choose="(item) => insertFromPicker(item.title)"
      @hover="(i) => (picker.active = i)"
    />
  </div>
</template>

<style scoped>
.sb-editor {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-panel);
  overflow: hidden;
}

.sb-editor.compact {
  background: var(--bg-input);
}

.sb-editor-mount {
  flex: 1;
  min-height: 0;
}

/* v67：紧凑模式的插入文件按钮（浮在右上角，不占布局高度） */
.sb-mini-upload {
  position: absolute;
  top: 4px;
  right: 6px;
  z-index: 3;
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-dim);
  border-radius: var(--radius-sm, 6px);
  cursor: pointer;
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1;
  padding: 3px 5px;
  opacity: 0.75;
}

.sb-mini-upload:hover:not(:disabled) {
  opacity: 1;
  color: var(--accent);
  border-color: var(--accent);
}

.sb-mini-upload:disabled {
  cursor: default;
  opacity: 0.5;
}

.sb-loading,
.sb-failed {
  position: absolute;
  inset: 40px 0 0;
  display: grid;
  place-items: center;
  font-size: calc(12.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  pointer-events: none;
}

.sb-failed {
  color: var(--danger);
  pointer-events: auto;
}

:deep(.vditor) {
  border: 0;
  background: transparent;
}

:deep(.vditor-toolbar) {
  border-bottom: 1px solid var(--border);
  background: transparent;
}

:deep(.sb-slash) {
  font-size: calc(12.5px * var(--fs-scale, 1));
}

/*
 * v68（用户要求）：「编辑页面的字体颜色在深色模式下要改为白色」。
 *
 * 真正的根因不是缺 CSS 覆盖，而是**静态资源缺了一整个目录**：
 * `frontend/public/vditor/dist/css/` 只有 `js/` 和 `images/`，没有 `css/`，
 * 于是 Vditor 想加载 `content-theme/dark.css` 时 404 —— 正文退回内置默认，
 * 深色底配近黑字（实测 rgb(36,41,46)），几乎看不见。
 *
 * 修法：把 `node_modules/vditor/dist/css/content-theme/*.css` 补进
 * `public/vditor/dist/css/content-theme/`（构建时会整目录拷进产物）。
 * 下面这段只是**兜底**：万一主题文件仍没加载成功（比如用户删了 public），
 * 至少正文在深色下是可读的浅色，不会变成黑底黑字。
 */
:deep(.vditor-reset) {
  color: var(--text);
}
:deep(.vditor-ir pre.vditor-reset),
:deep(.vditor-sv .vditor-reset),
:deep(.vditor-wysiwyg pre.vditor-reset) {
  color: var(--text);
}
</style>
