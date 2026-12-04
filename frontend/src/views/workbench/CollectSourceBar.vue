<script setup>
/**
 * 采集来源条：来源徽标 + 剪贴板一键读取 + 批量导入面板。
 *
 * 为什么要单独成组件：CollectSection.vue 已经 469 行，棘轮上限 500 行。
 * 把"来源"这套东西（3 种来源 + 面板 + 状态）整块切出来，主壳只挂一行。
 *
 * 交互约束：深链与剪贴板都**只预填**，提交仍由用户点原有按钮完成——
 * 采集是写文件操作，不能因为打开了某个链接就自动落库。
 */
import { ref, computed } from 'vue'
import ImportPanel from './ImportPanel.vue'
import { useClipboardCapture } from '../../composables/useClipboardCapture.js'

const props = defineProps({
  origin: { type: String, default: 'manual' },
  entries: { type: Array, default: () => [] },
  skipped: { type: Array, default: () => [] },
  supported: { type: Boolean, default: true }
})
/** fill: 把原始文本回填到采集框；captured: 解析出的条目；confirm: 用户确认导入 */
const emit = defineEmits(['fill', 'captured', 'confirm', 'dismiss'])

const clipboard = useClipboardCapture()

const ORIGIN = {
  manual: { label: '手动输入', hint: '自己粘贴或输入链接' },
  paste: { label: '剪贴板', hint: '从系统剪贴板读取到链接' },
  extension: { label: '浏览器扩展', hint: '由浏览器扩展推送过来' }
}

const open = ref(false)
const pulling = ref(false)

const meta = computed(() => ORIGIN[props.origin] || ORIGIN.manual)
const hasEntries = computed(() => props.entries.length > 0)

async function onPull() {
  pulling.value = true
  try {
    const r = await clipboard.pullOnce()
    if (r?.entries?.length) {
      emit('captured', r)
      open.value = true
    }
  } finally {
    pulling.value = false
  }
}

function toggle() {
  open.value = !open.value
  if (!open.value) emit('dismiss')
}
</script>

<template>
  <div class="csb">
    <span class="csb-origin" :class="`is-${origin}`" :title="meta.hint">
      <span class="csb-dot"></span>{{ meta.label }}
    </span>

    <button
      class="btn ghost sm"
      :disabled="!supported || pulling"
      :title="supported ? '读取剪贴板里的链接（只读，不保存历史）' : '当前环境不支持读取剪贴板'"
      @click="onPull"
    >
      {{ pulling ? '读取中…' : '从剪贴板读取' }}
    </button>

    <button
      v-if="hasEntries"
      class="btn ghost sm csb-toggle"
      :title="open ? '收起批量列表' : '展开批量列表'"
      @click="toggle"
    >
      {{ open ? '收起' : `查看 ${entries.length} 条` }}
    </button>

    <span class="spacer"></span>
    <span class="csb-hint">整段粘贴也行，自动识别链接与平台</span>
  </div>

  <ImportPanel
    v-if="open && hasEntries"
    :entries="entries"
    :skipped="skipped"
    :origin="origin"
    @confirm="(rows) => emit('confirm', rows)"
    @dismiss="open = false"
  />
</template>

<style scoped>
.csb {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 6px;
}

/* 来源徽标：靠左侧圆点区分，文字始终在（不只靠颜色） */
.csb-origin {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-muted);
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--border);
  flex: none;
}

.csb-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--text-dim);
  flex: none;
}

.csb-origin.is-paste {
  border-color: color-mix(in srgb, var(--warn) 40%, var(--border));
}
.csb-origin.is-paste .csb-dot {
  background: var(--warn);
}
.csb-origin.is-extension {
  border-color: color-mix(in srgb, var(--ai) 40%, var(--border));
}
.csb-origin.is-extension .csb-dot {
  background: var(--ai);
}

.spacer {
  flex: 1;
}

.csb-hint {
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}

@media (max-width: 860px) {
  .csb-hint {
    display: none;
  }
}
</style>
