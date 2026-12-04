<script setup>
/**
 * 生成报表弹窗（v68）。
 *
 * 用户原话：「【生成本周周报】按钮改为【生成报表】列表，列表中还可选
 * 【生成日报】、【生成周报】、【生成月报】，加一个[生成]按钮，逻辑改为
 * 列表选择报表种类，点击【生成】，调用本地大模型工作，进度在任务栏也要能看到；
 * 在弹出的窗口中有【保存报表】的按钮，点击会将报表存在 d 层的某一文件夹中」。
 *
 * 三块：
 *   ① 选类型（日报/周报/月报）→ 点【生成】
 *   ② 生成中：本地模型 20–60 秒，这里给阶段文案（真实的进度在顶栏任务栏）
 *   ③ 出结果：【保存报表】写 D 层 `_reports/reports/`
 *
 * 为什么不再复用 v67 的 WeeklyRecapModal：那个是"本周回顾 + 抽样卡片"的
 * 只读视图，和"选类型 → 生成 → 保存"是两条不同的流程，硬合会互相牵制。
 */
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue'
import { recapApi } from '../api/client'
import { useGlobalTasks } from '../composables/useGlobalTasks'
import { useReportMarkdown } from '../composables/useReportMarkdown'

const props = defineProps({
  open: { type: Boolean, default: false }
})
const emit = defineEmits(['close'])

const toast = inject('toast', () => {})
const { render: renderReportMd } = useReportMarkdown()

const KINDS = [
  { key: 'daily', label: '生成日报', desc: '今天 · 采集与入库', icon: '☀' },
  { key: 'weekly', label: '生成周报', desc: '本周 · 一到周日', icon: '▥' },
  { key: 'monthly', label: '生成月报', desc: '本月 · 整月汇总', icon: '▦' }
]

const kind = ref('weekly')
const viewMode = ref('read')
const bodyHtml = ref('')
const busy = ref(false)
const result = ref(null)
const err = ref('')
const saving = ref(false)
const savedPath = ref('')

/**
 * 生成中的阶段提示。
 *
 * ## v71y（用户 2026-12-01）：「把报表的进度也一起补上」
 *
 * 原来这里是**纯定时器猜**：每 6 秒切一句固定文案
 * （汇总数据 → 读取入库内容 → 本地模型正在写 → 排版）。
 * 它和后端实际进度毫无关系 —— 后端卡在模型推理，
 * 界面却在 12 秒后说"正在排版"，属于谎报。
 *
 * 后端 `recap_service` 一直在上报真实阶段（`ai_activity.update("排版")` 等），
 * 现在直接读它；只有拿不到真实阶段时才回退到本地轮播（避免一句话不显示）。
 */
const { ai } = useGlobalTasks()
const stageIdx = ref(0)
const STAGES = ['汇总数据…', '读取入库内容…', '本地模型正在写…', '排版…']
let stageTimer = null

/** 真实阶段优先；后端还没上报时用本地轮播兜底。 */
const stageText = computed(() => {
  const real = ai.value?.active ? String(ai.value.stage || '').trim() : ''
  return real || STAGES[stageIdx.value]
})

function startStageTicker() {
  stageIdx.value = 0
  clearInterval(stageTimer)
  stageTimer = setInterval(() => {
    if (stageIdx.value < STAGES.length - 1) stageIdx.value += 1
  }, 6000)
}

function stopStageTicker() {
  clearInterval(stageTimer)
  stageTimer = null
}

/** 关掉弹窗时重置（下次打开是干净的）。 */
function reset() {
  result.value = null
  err.value = ''
  savedPath.value = ''
  viewMode.value = 'read'
  bodyHtml.value = ''
  busy.value = false
  saving.value = false
  stopStageTicker()
}

async function generate() {
  if (busy.value) return
  busy.value = true
  err.value = ''
  result.value = null
  savedPath.value = ''
  startStageTicker()
  try {
    result.value = await recapApi.buildReport(kind.value)
    if (!result.value?.ok) {
      err.value = '生成失败'
    } else if (result.value.narrative_error) {
      // v58：数字统计有效，但"小结"没写出来 —— 必须让用户知道，
      // 否则看起来像这段时间没有值得总结的内容。
      err.value = '小结生成失败（统计仍可用）：' + result.value.narrative_error
    }
  } catch (e) {
    err.value = e.message || String(e)
  } finally {
    busy.value = false
    stopStageTicker()
  }
}

async function save() {
  if (!result.value || saving.value) return
  saving.value = true
  try {
    const r = await recapApi.saveReport(result.value.kind, result.value.label, result.value.body)
    savedPath.value = r.relative || r.path || ''
    toast(`已保存到 ${savedPath.value}`, 'success')
  } catch (e) {
    toast('保存失败：' + (e.message || e), 'error')
  } finally {
    saving.value = false
  }
}

function close() {
  emit('close')
}

/** 源码视图按行切段；阅读视图走 markdown-it + mermaid + 代码高亮。 */
const bodyLines = computed(() => String(result.value?.body || '').split('\n'))
watch(
  [() => result.value?.body, viewMode],
  async ([body, mode]) => {
    if (mode !== 'read' || !body) {
      bodyHtml.value = ''
      return
    }
    bodyHtml.value = await renderReportMd(body)
  },
  { immediate: true }
)

function onKey(e) {
  if (e.key === 'Escape' && props.open) close()
}

watch(
  () => props.open,
  (v) => {
    if (v) reset()
  }
)

window.addEventListener('keydown', onKey)
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  stopStageTicker()
})
</script>

<template>
  <div v-if="open" class="rp-mask" @click.self="close">
    <div class="rp-modal">
      <div class="rp-head">
        <span class="rp-title">▥ 生成报表</span>
        <span class="spacer" style="flex: 1"></span>
        <button class="rp-x" title="关闭（Esc）" @click="close">✕</button>
      </div>

      <!-- ① 选类型 -->
      <div class="rp-kinds">
        <button
          v-for="k in KINDS"
          :key="k.key"
          class="rp-kind"
          :class="{ active: kind === k.key }"
          :disabled="busy"
          @click="kind = k.key"
        >
          <span class="rp-kind-icon">{{ k.icon }}</span>
          <span class="rp-kind-label">{{ k.label }}</span>
          <span class="dim rp-kind-desc">{{ k.desc }}</span>
        </button>
      </div>

      <div class="rp-actions">
        <button class="btn primary" :disabled="busy" @click="generate">
          {{ busy ? '生成中…' : '生成' }}
        </button>
        <span v-if="busy" class="dim rp-stage">{{ stageText }}</span>
        <span v-else class="dim rp-stage">由本机模型生成 —— 预计 1–3 分钟，进度见顶部任务条</span>
      </div>

      <!-- ② 结果 -->
      <div v-if="err" class="rp-err">{{ err }}</div>

      <div v-if="result" class="rp-result">
        <div class="rp-result-h">
          <span class="rp-label">{{ result.label }}</span>
          <span class="dim rp-period">{{ result.period?.[0] }} ~ {{ result.period?.[1] }}</span>
          <span class="spacer" style="flex: 1"></span>
          <span class="dim rp-counts">
            B {{ result.counts?.b ?? 0 }} · C {{ result.counts?.c ?? 0 }}
          </span>
          <button
            class="btn ghost sm"
            :class="{ primary: viewMode === 'read' }"
            @click="viewMode = 'read'"
          >
            阅读
          </button>
          <button
            class="btn ghost sm"
            :class="{ primary: viewMode === 'source' }"
            @click="viewMode = 'source'"
          >
            源码
          </button>
        </div>
        <div v-if="viewMode === 'read'" class="rp-scroll md-body" v-html="bodyHtml"></div>
        <pre v-else class="rp-body">{{ bodyLines.join('\n') }}</pre>
      </div>

      <div class="rp-foot">
        <span v-if="savedPath" class="dim rp-saved">已保存：{{ savedPath }}</span>
        <span class="spacer" style="flex: 1"></span>
        <button class="btn ghost sm" @click="close">关闭</button>
        <button class="btn primary sm" :disabled="!result || saving" @click="save">
          {{ saving ? '保存中…' : '保存报表' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.rp-mask {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.55);
  display: grid;
  place-items: center;
  z-index: 920;
  padding: 24px;
}
.rp-modal {
  width: min(980px, 100%);
  height: min(88vh, 900px);
  display: flex;
  flex-direction: column;
  background: var(--bg-elevated);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg, 12px);
  overflow: hidden;
}
.rp-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  flex: none;
}
.rp-title {
  font-weight: 600;
  font-size: calc(14px * var(--fs-scale, 1));
  white-space: nowrap;
}
.rp-x {
  border: 0;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(14px * var(--fs-scale, 1));
  padding: 2px 6px;
}
.rp-x:hover {
  color: var(--danger);
}

/* 类型选择 */
.rp-kinds {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  padding: 12px 16px 0;
  flex: none;
}
.rp-kind {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 9px 11px;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: var(--radius-md, 8px);
  color: inherit;
  font: inherit;
  cursor: pointer;
  text-align: left;
}
.rp-kind:hover:not(:disabled) {
  border-color: var(--accent);
}
.rp-kind.active {
  border-color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent);
}
.rp-kind:disabled {
  opacity: 0.5;
  cursor: default;
}
.rp-kind-icon {
  font-size: calc(14px * var(--fs-scale, 1));
  color: var(--accent);
}
.rp-kind-label {
  font-size: calc(12.5px * var(--fs-scale, 1));
  font-weight: 600;
}
.rp-kind-desc {
  font-size: calc(10.5px * var(--fs-scale, 1));
}

.rp-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 16px 12px;
  flex: none;
}
.rp-stage {
  font-size: calc(11.5px * var(--fs-scale, 1));
}

.rp-err {
  margin: 0 16px 10px;
  padding: 8px 10px;
  border-radius: 6px;
  background: rgba(224, 85, 85, 0.12);
  color: var(--danger);
  font-size: calc(12px * var(--fs-scale, 1));
}

/* 结果正文 */
.rp-result {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  margin: 0 16px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md, 8px);
  overflow: hidden;
}
.rp-result-h {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  background: var(--bg-input);
  border-bottom: 1px solid var(--border);
  font-size: calc(11.5px * var(--fs-scale, 1));
  flex: none;
}
.rp-label {
  font-weight: 600;
}
.rp-period,
.rp-counts {
  font-size: calc(10.5px * var(--fs-scale, 1));
}
.rp-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin: 0;
  padding: 10px 12px;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.75;
  white-space: pre-wrap;
  word-break: break-word;
}

/* v71ar：阅读视图由全局 .md-body 接管排版，这里只管滚动与图表 */
.rp-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin: 0;
  padding: 14px 18px;
}
.rp-scroll table {
  border-collapse: collapse;
  margin: 10px 0;
}
.rp-scroll th,
.rp-scroll td {
  border: 1px solid var(--border-light);
  padding: 5px 10px;
}
.rp-mermaid {
  margin: 12px 0;
  overflow-x: auto;
}
.rp-mermaid-failed {
  white-space: pre-wrap;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.rp-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 16px;
  border-top: 1px solid var(--border);
  flex: none;
}
.rp-saved {
  font-size: calc(11px * var(--fs-scale, 1));
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 640px) {
  .rp-kinds {
    grid-template-columns: 1fr;
  }
}
</style>
