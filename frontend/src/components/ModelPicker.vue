<script setup>
/**
 * 就地模型控件（v0.12）：一条 AI 链路 = provider + 模型 + 深度思考开关。
 *
 * **按链路独立**：
 *   · 提取链（采集区）→ 可单独选本机 ollama，免费、快，适合批量提取
 *   · 创作链（加工区）→ 可单独选 API，质量优先
 *   两条链各存各的 ai.provider_extract / ai.provider_create，互不影响。
 *
 * 控件里可以直接切「本地 / API」：切了之后模型列表跟着换成该 provider
 * 的型号（本地读 /api/tags，API 用预设 + 手输），存盘即生效、无需重启。
 *
 * v0.13（2026-11-18）：原生 `<select>` 与 `<datalist>` 全换成 **PopSelect**。
 * 原生下拉由操作系统渲染，深色主题下是一块突兀的白底黑字；
 * 用户要求「像创作模型这样的展开后样式要和任务栏的展开格式一致」。
 * PopSelect 的面板与 TaskGroupPop 同一套视觉语言（--bg-elevated /
 * --border-light / --shadow / 22px 行高 / --bg-hover）。
 *
 * 模型那一栏开了 allowCustom：AI 链的型号经常是用户自己从平台抄来的
 * 新名字（如 doubao-seed-2-1-pro-260915），下拉里没有，必须能手输。
 */
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'
import { askConfirm } from '../composables/useConfirm'
import { settingsApi } from '../api/client'
import PopSelect from './PopSelect.vue'
import AiProfilePanel from './AiProfilePanel.vue'

const toast = inject('toast', null)

const props = defineProps({
  /** extract = 素材提取链；create = AI 创作链 */
  kind: { type: String, required: true },
  /** 控件标题，如「提取模型」 */
  label: { type: String, default: '' }
})

const models = ref([])
const providers = ref({})
const currentModel = ref('')
const think = ref(false)
/** v46：思考强度（low/medium/high/xhigh/max，ollama 只有 off/low）。 */
const effort = ref('auto')
const efforts = ref([])
const provider = ref('')
const thinkSupported = ref(true)
const loaded = ref(false)
const saving = ref(false)
const savedAt = ref(0)
const err = ref('')

const isCreate = computed(() => props.kind === 'create')

/**
 * 链路类型选项（v46）。
 *
 * ## v71v（用户 2026-11-30）：「涉及本地大模型的模块全都异常，
 * 改不好就直接禁用」
 *
 * 提取链原来还能选「本地（ollama）」，但那条链路在本机从来没稳定过：
 * 模型装了不一定能加载、`backend` 静默降级成 `hash`、界面显示"已缓存"
 * 但实际没用上模型。
 *
 * 现在**两条链都只留 API** —— 少一个选项，少一类"配了不生效"的困惑。
 * 真要做回本地，得先把加载链路做扎实，而不是留个开关。
 */
const providerOptions = computed(() =>
  isCreate.value
    ? // 创作链只走 API：本地 9B 写摘要质量不可控（用户 2026-11-19 明确）
      [{ value: 'openai_compat', label: 'API' }]
    : [
        // v71x：提取链恢复「本地」选项 —— 沿用用户定的分工
        // 「创作走 API、其余走本地 ollama」。慢没关系，进度已补齐。
        { value: 'ollama', label: '本地' },
        { value: 'openai_compat', label: 'API' }
      ]
)

// ---- v57：接口设置面板（用户自建接口，替代内置模型预设）----
const profilePanel = ref(false)
/** 当前创作链用的接口档案（由后端 /ai-model 返回，未配置时为 null）。 */
const profile = ref(null)

function openProfiles() {
  profilePanel.value = true
}

/** 面板里改完接口后：重新载入型号列表，让下拉立刻反映新档案。 */
async function onProfileChanged() {
  await load()
}

/** 删除一个模型：确认后从自定义列表移除（后端同时清空引用它的字段）。 */
async function forgetModel(opt) {
  const name = String(opt?.value || '').trim()
  if (!name) return
  if (
    !(await askConfirm({
      title: '删除模型',
      lines: String(`删除模型「${name}」？删除后不再出现在可选列表里。`).split('\n'),
      danger: true
    }))
  )
    return
  try {
    await settingsApi.forgetAiModel(name)
    toast?.(`已删除「${name}」`, 'success')
    await load()
  } catch (e) {
    toast?.('删除失败：' + (e.detail || e.message || e), 'error')
  }
}

async function load() {
  try {
    const d = await settingsApi.getAiModel()
    providers.value = d.providers || {}
    profile.value = d.profile || null
    const ch = (d.chains || {})[props.kind] || {}
    /*
      v73：默认两条链都走 API（后端 resolve_chain_provider 同口径）。
      原来 extract 回退到 'ollama'，改完默认链路后控件会显示本地、
      实际却走 API —— 又是一个"显示一套执行一套"。
    */
    provider.value = ch.provider || d.provider || 'openai_compat'
    models.value = ch.models || []
    currentModel.value = ch.model || ''
    think.value = !!ch.think
    effort.value = ch.effort || 'auto'
    efforts.value = ch.efforts || []
    thinkSupported.value = ch.think_supported !== false
    err.value = ch.error || (d.ok ? '' : d.error) || ''
    loaded.value = true
  } catch (e) {
    err.value = String(e.message || e).slice(0, 80)
  }
}

async function save() {
  saving.value = true
  try {
    await settingsApi.saveAiModel({
      kind: props.kind,
      provider: provider.value,
      model: currentModel.value,
      think: think.value,
      effort: effort.value
    })
    savedAt.value = Date.now()
    err.value = ''
  } catch (e) {
    err.value = String(e.message || e).slice(0, 80)
  } finally {
    saving.value = false
  }
}

/** 切 provider：模型列表换成对方的，模型名重置为该 provider 的主型号。 */
function switchProvider(target) {
  if (!target || target === provider.value) return
  provider.value = target
  const info = providers.value[target] || {}
  models.value = info.models || []
  currentModel.value = info.default_model || ''
  thinkSupported.value = target === 'ollama'
  // 强度档位随 provider 变：本地只有 关/低，API 有五档
  efforts.value = target === 'ollama' ? ['off', 'low'] : ['low', 'medium', 'high', 'xhigh', 'max']
  effort.value = target === 'ollama' ? (think.value ? 'low' : 'off') : 'medium'
  save()
}

function onModelChange(v) {
  currentModel.value = v
  save()
}
/** 思考强度：中文档位 + 简短说明。 */
const EFFORT_LABELS = {
  off: '关闭',
  auto: '自动',
  low: '低',
  medium: '中',
  high: '高',
  xhigh: '超高',
  max: '极致'
}

const effortOptions = computed(() => {
  const list = efforts.value.length
    ? [...efforts.value]
    : ['off', 'low', 'medium', 'high', 'xhigh', 'max']
  // 当前值若是 auto（「让模型自己决定」），后端给的可选档位里没有它 ——
  // 不补这一项的话，触发器上会直接显示原始英文 "auto"。
  if (effort.value && !list.includes(effort.value)) list.unshift(effort.value)
  return list.map((v) => ({ value: v, label: EFFORT_LABELS[v] || v }))
})

function onEffortChange(v) {
  effort.value = v
  // 兼容旧字段：ollama 的 think 布尔由强度推导
  think.value = v !== 'off'
  save()
}

/** 模型下拉选项：型号名 + 「本地/API」提示。 */
const modelOptions = computed(() =>
  models.value.map((m) => ({
    value: m,
    label: m,
    hint: provider.value === 'ollama' ? '本地' : 'API'
  }))
)

onMounted(() => {
  load()
  // v58：接口档案改动后刷新型号列表（另一处挂载/弹窗保存都会广播）
  window.addEventListener('sb:ai-config-changed', load)
})
onUnmounted(() => window.removeEventListener('sb:ai-config-changed', load))
</script>

<template>
  <div class="model-picker" :class="kind">
    <span class="mp-label">{{ label || (isCreate ? '创作模型' : '提取模型') }}</span>

    <!-- 链路类型：只有提取链需要选（本地/API）。
         创作链固定走 API（本地大模型不参与创作），下拉里只有一个选项，
         摆在那里纯属占位 —— v47 按用户要求去掉，位置让给「添加模型」。 -->
    <PopSelect
      v-if="!isCreate"
      :model-value="provider"
      :options="providerOptions"
      placeholder="本地"
      title="这条链走本地还是 API（两条链可各选各的）"
      @update:model-value="switchProvider"
    />

    <!-- 接口设置：创作链只走外接 API，地址/密钥/型号由用户自己配（v57） -->
    <button
      v-if="isCreate"
      class="btn ghost sm mp-add-btn"
      :title="
        profile
          ? `当前接口：${profile.name}（${profile.base_url}）`
          : '还没有接口：先添加接口地址、密钥和模型'
      "
      @click="openProfiles"
    >
      {{ profile ? '接口设置' : '＋ 添加接口' }}
    </button>

    <!-- 型号：可下拉选预设，也能手输任意型号（API 链的型号经常变） -->
    <PopSelect
      :model-value="currentModel"
      :options="modelOptions"
      allow-custom
      custom-placeholder="手输型号…"
      placeholder="模型（空=该端默认）"
      width="148px"
      title="选择或输入这条链路使用的模型；留空则用该端的主模型"
      :deletable="provider === 'openai_compat'"
      @update:model-value="onModelChange"
      @delete="forgetModel"
    />

    <!--
      v46：思考 → **思考强度**（用户要求）。
      原来只有「开/关」布尔；现在按模型能力给多档（低/中/高/超高/极致），
      可自由选择。ollama 只支持开/关，后端把 low 映射成 think=true。
    -->
    <span class="mp-effort-label">思考强度</span>
    <PopSelect
      :model-value="effort"
      :options="effortOptions"
      placeholder="自动"
      width="88px"
      :title="isCreate ? '越高越慢但更深入；选「关闭」求快' : '批量提取建议关闭或低'"
      @update:model-value="onEffortChange"
    />

    <transition name="mp-fade">
      <span v-if="savedAt && Date.now() - savedAt < 4000" class="mp-saved">✓ 已生效</span>
    </transition>
    <!-- v58：原来只有一个 ⚠，靠 hover 看原因 —— 用户分不清是
         "本地没启动"、"接口没配" 还是"后端刚好在重启"，看起来像到处都是 bug。
         接口临时失败（fetch 异常）不该显示成配置问题，只在 hover 里留痕。 -->
    <span
      v-if="err"
      class="mp-err"
      :class="{ 'mp-err-transient': /fetch|network|timeout|failed to fetch/i.test(err) }"
      :title="err"
    >
      {{ /fetch|network|timeout|failed to fetch/i.test(err)
           ? ''
           : (err.includes('ollama') || err.includes('连接') || err.includes('refused')
                ? '本地未启动' : '需配置接口') }}
    </span>
    <AiProfilePanel
      :open="profilePanel"
      @close="profilePanel = false"
      @changed="onProfileChanged"
    />
  </div>
</template>

<style scoped>
.model-picker {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 10px; /* v47：与「创作要求」块内部间距一致 */
  flex-wrap: wrap;
  /* v52：固定 height 32px（不是 min-height —— 后者会被内部 26px 下拉
     + 纵向 padding 顶到 34px）。border-box 下 26px 下拉 + 2px 边框正好居中，
     纵向 padding 归零，真正与同排按钮/输入框齐平。 */
  height: var(--ctrl-h, 32px);
  padding: 0 10px;
  border: 1px solid var(--border, #33353d);
  border-radius: var(--radius-md);
  background: var(--bg-elevated, #22242b);
  font-size: calc(12px * var(--fs-scale, 1));
  /* **不换行**（用户 2026-11-09：模型控件不要双行）。
     原来是 flex-wrap: wrap，容器一窄就折成两行，视觉上很乱。
     现在整条永远单行。 */
  flex-wrap: nowrap;
  white-space: nowrap;
  /* 整条**不可收缩**：内部元素一旦被压窄，内容就会溢出盒子、
     盖到后面的控件上（曾把「采集音频」勾选框压在下面）。
     宁可让外层整行折行，也不要控件自身溢出。 */
  flex: 0 0 auto;
}

.mp-label {
  color: var(--text-dim, #9a9daa);
  white-space: nowrap;
}

/*
 * v52：内部下拉统一 26px（紧凑控件档）。
 * 以前压到 24px，而旁边的创作要求块里下拉是默认 32px —— 两个外框
 * 名义上都是 32px，内部却一高一低，看起来「高度差挺多」。
 * 现在两块都用 32px 外框 + 26px 内下拉，视觉高度真正一致。
 */
.model-picker :deep(.ps-trigger) {
  height: var(--ctrl-h-sm, 26px);
}

.mp-add-btn {
  white-space: nowrap;
  flex: none;
}

/* v52：与 .mp-label / 下拉文字统一为 12px（原来 11px 显得矮一截） */
.mp-effort-label {
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim);
  flex: none;
  white-space: nowrap;
}

.mp-think {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  cursor: pointer;
  white-space: nowrap;
  color: var(--text, #e6e7ea);
}

.mp-think input {
  accent-color: var(--ai, #7c6cf0);
}

.mp-disabled {
  cursor: help;
  color: var(--text-dim, #9a9daa);
}

.mp-saved {
  color: var(--ok, #52c41a);
  white-space: nowrap;
}

.mp-err {
  color: var(--danger);
  cursor: help;
  font-size: calc(10.5px * var(--fs-scale, 1));
  white-space: nowrap;
  flex: 0 0 auto;
}
/* 后端重启瞬间的 fetch 失败：只保留 hover 提示，不渲染成配置错误 */
.mp-err-transient {
  display: none;
}

.mp-fade-enter-active,
.mp-fade-leave-active {
  transition: opacity 0.3s ease;
}
.mp-fade-enter-from,
.mp-fade-leave-to {
  opacity: 0;
}

/* 手机端（v69k）：390px 宽下「创作模型 + 接口设置 + 型号 + 思考强度」
   一行放不下。基础样式里 v52 明确要求**永远单行、不可收缩、固定 32px 高**
   （用户 2026-11-09：「模型控件不要双行」）—— 那是桌面约束，
   在这里必须打破，否则内容被压到只剩 "qw…" 一两个字符。

   破的方式：允许换行 + 解除固定高度 + 让内部下拉占满一行。
   实测依据（修前）：mpFlexWrap=nowrap、ps 宽 62px，
   型号名只露出 2 个字符。 */
@media (max-width: 720px) {
  .model-picker {
    /* 解除 v52 的单行锁定 */
    flex-wrap: wrap;
    height: auto;
    min-height: var(--ctrl-h, 36px);
    /* 允许自身收缩（v52 的 flex: 0 0 auto 在窄屏会把父容器撑破） */
    flex: 1 1 100%;
    max-width: 100%;
    gap: 6px;
    padding: 6px 10px;
    align-items: center;
  }
  /* 内部下拉占满整行：型号名才有空间显示。
     用 :deep 是因为 .ps 在 PopSelect 内部；
     !important 是因为 PopSelect 把 width 写在**内联 style** 上（优先级最高）。 */
  .model-picker :deep(.ps) {
    width: 100% !important;
    flex: 1 1 100%;
    min-width: 0;
  }
  .model-picker :deep(.ps-trigger) {
    width: 100%;
    max-width: 100%;
    min-width: 0;
  }
  /* 标签自适应，不要固定 48px 之后还 nowrap */
  .mp-label,
  .mp-effort-label {
    flex: 0 0 auto;
  }
}
</style>
