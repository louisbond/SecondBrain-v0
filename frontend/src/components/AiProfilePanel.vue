<script setup>
/**
 * AI 接口设置（v57）：用户自建「接口地址 + 密钥 + 模型」。
 *
 * 背景（用户 2026-11-19 原话）：
 *   「把创作模型的内置模型 api 都去掉，让用户自己添加配置」
 *   「采集区不涉及外接的 api 大模型，外接的 api 大模型只在 ai 总结起作用，
 *     ai 总结不用本地大模型，因为太笨了，影响输出质量」
 *
 * 所以这个面板只管**外接 API**（创作链 / AI 总结用）：
 *   · 地址、密钥、模型都由用户填，程序不内置任何平台和型号；
 *   · 可以存多套（公司网关 / 个人订阅各一条），同一时间启用一套；
 *   · 密钥走后端 secrets.json，保存后不再回传明文（只显示末 4 位）。
 *
 * 采集区（提取链）不在这里配：那条链固定用本机 ollama，不烧 API 额度。
 */
import { inject, onMounted, ref, watch } from 'vue'
import { askConfirm } from '../composables/useConfirm'
import { settingsApi } from '../api/client'

const toast = inject('toast', null)

const props = defineProps({
  open: { type: Boolean, default: false }
})
const emit = defineEmits(['close', 'changed'])

const profiles = ref([])
const activeId = ref('')
const loading = ref(false)
const saving = ref(false)
const testing = ref('')
const msg = ref('')
const msgOk = ref(false)
/** 正在编辑的档案；null = 没在编辑 */
const draft = ref(null)
/** 上次读到列表的时间：刚读过就别在打开时再刷一遍，减少无谓重绘 */
let lastLoadedAt = 0

/** v58：同一面板在设置页/加工区各挂一份，改完要广播让另一处刷新 */
function broadcastChanged() {
  emit('changed')
  window.dispatchEvent(new CustomEvent('sb:ai-config-changed'))
}

function resetMsg() {
  msg.value = ''
  msgOk.value = false
}

/**
 * v71aj：silent=true 表示"后台刷新，不动 loading 状态"。
 * 打开面板时数据早在挂载时读好了，再显示一次「读取中…」会让面板
 * 内容先塌成一行再弹回列表 —— 用户看到的就是「浮层弹出来会闪」。
 */
async function load(silent = false) {
  if (!silent) loading.value = true
  try {
    const d = await settingsApi.getAiProfiles()
    profiles.value = d.profiles || []
    activeId.value = d.active || ''
  } catch (e) {
    msg.value = '读取接口失败：' + String(e.detail || e.message || e)
    msgOk.value = false
  } finally {
    loading.value = false
    lastLoadedAt = Date.now()
  }
}

function startNew() {
  resetMsg()
  draft.value = { id: '', name: '', base_url: '', api_key: '', models: '', default_model: '' }
}

function startEdit(p) {
  resetMsg()
  draft.value = {
    id: p.id,
    name: p.name || '',
    base_url: p.base_url || '',
    api_key: '',
    models: (p.models || []).join('\n'),
    default_model: p.default_model || ''
  }
}

function parseModels(text) {
  return String(text || '')
    .split(/[\n,，;；]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

async function save() {
  const d = draft.value
  if (!d) return
  const base = d.base_url.trim()
  if (!/^https?:\/\//i.test(base)) {
    msg.value = '接口地址要以 http:// 或 https:// 开头'
    msgOk.value = false
    return
  }
  const models = parseModels(d.models)
  if (!models.length) {
    msg.value = '至少填一个模型名（可以是接口支持的任意型号）'
    msgOk.value = false
    return
  }
  saving.value = true
  resetMsg()
  try {
    const r = await settingsApi.saveAiProfile({
      id: d.id,
      name: d.name.trim(),
      base_url: base,
      models,
      default_model: d.default_model || models[0],
      api_key: d.api_key.trim(),
      activate: true
    })
    msg.value = r.warning || '已保存，创作链现在用这套接口'
    msgOk.value = !r.warning
    draft.value = null
    await load()
    broadcastChanged()
    toast?.('接口已保存', 'success')
  } catch (e) {
    msg.value = '保存失败：' + String(e.detail || e.message || e)
    msgOk.value = false
  } finally {
    saving.value = false
  }
}

async function activate(p) {
  try {
    await settingsApi.activateAiProfile(p.id)
    await load()
    broadcastChanged()
    toast?.(`已切换到「${p.name}」`, 'success')
  } catch (e) {
    msg.value = '切换失败：' + String(e.detail || e.message || e)
    msgOk.value = false
  }
}

async function test(p) {
  testing.value = p.id
  resetMsg()
  try {
    const r = await settingsApi.testAiProfile({
      profile_id: p.id,
      base_url: p.base_url,
      api_key: '',
      model: p.default_model || (p.models || [])[0] || ''
    })
    msg.value = r.ok
      ? `✓ 接口可用（${r.latency_ms ?? '—'} ms，型号 ${r.model || '—'}）`
      : '✗ ' + (r.error || '接口没有通过检验')
    msgOk.value = !!r.ok
  } catch (e) {
    msg.value = '✗ 检验失败：' + String(e.detail || e.message || e)
    msgOk.value = false
  } finally {
    testing.value = ''
  }
}

async function remove(p) {
  if (
    !(await askConfirm({
      title: '删除 AI 接口',
      lines: String(`删除接口「${p.name}」？密钥也会一起删掉。`).split('\n'),
      danger: true
    }))
  )
    return
  try {
    await settingsApi.deleteAiProfile(p.id)
    await load()
    broadcastChanged()
    toast?.('接口已删除', 'success')
  } catch (e) {
    msg.value = '删除失败：' + String(e.detail || e.message || e)
    msgOk.value = false
  }
}

// 挂载时先读一次：用户点「接口设置」时列表已经就位，不再有加载态闪烁
onMounted(() => load())

watch(
  () => props.open,
  (v) => {
    if (v) {
      draft.value = null
      resetMsg()
      // 挂载时刚读过就直接用现成列表：列表重新赋值会让整个浮层重绘一次，
      // 在无独立显卡的 WebView2 上表现为文字残影/闪一下。
      if (Date.now() - lastLoadedAt > 3000) load(true)
    }
  }
)
</script>

<template>
  <div v-if="open" class="ap-mask" @click.self="emit('close')">
    <div class="ap-panel">
      <header class="ap-head">
        <div>
          <div class="ap-title">AI 接口设置</div>
          <div class="ap-sub">
            AI 总结（创作模型）只走外接 API；采集区仍用本机模型，不消耗这里的额度。
          </div>
        </div>
        <button class="btn ghost sm" @click="emit('close')">关闭</button>
      </header>

      <div v-if="loading && !profiles.length" class="ap-empty">读取中…</div>
      <div v-else-if="!profiles.length && !draft" class="ap-empty">
        还没有接口。点下面「＋ 添加接口」，填地址、密钥和模型即可。
      </div>

      <ul v-if="profiles.length" class="ap-list">
        <li
          v-for="p in profiles"
          :key="p.id"
          class="ap-item"
          :class="{ active: p.id === activeId }"
        >
          <div class="ap-item-main">
            <span class="ap-name">{{ p.name }}</span>
            <span v-if="p.id === activeId" class="ap-badge">使用中</span>
            <span class="ap-meta">{{ p.base_url }}</span>
            <span class="ap-meta">
              模型 {{ (p.models || []).length }} 个 · 默认 {{ p.default_model || '—' }} ·
              {{ p.has_key ? '密钥已存 ' + p.masked_key : '未存密钥' }}
            </span>
          </div>
          <div class="ap-item-acts">
            <button v-if="p.id !== activeId" class="btn sm" @click="activate(p)">启用</button>
            <button class="btn ghost sm" :disabled="testing === p.id" @click="test(p)">
              {{ testing === p.id ? '检验中…' : '检验' }}
            </button>
            <button class="btn ghost sm" @click="startEdit(p)">编辑</button>
            <button class="btn ghost sm danger" @click="remove(p)">删除</button>
          </div>
        </li>
      </ul>

      <form v-if="draft" class="ap-form" @submit.prevent="save">
        <div class="ap-form-title">{{ draft.id ? '编辑接口' : '添加接口' }}</div>
        <label class="ap-field">
          <span>名称</span>
          <input
            v-model="draft.name"
            class="ap-input"
            placeholder="如 通义 / 公司网关（留空用域名）"
          />
        </label>
        <label class="ap-field">
          <span>接口地址</span>
          <input
            v-model="draft.base_url"
            class="ap-input"
            placeholder="https://…/compatible-mode/v1"
          />
        </label>
        <label class="ap-field">
          <span>API Key</span>
          <input
            v-model="draft.api_key"
            class="ap-input"
            type="password"
            :placeholder="draft.id ? '留空 = 沿用已保存的密钥' : '粘贴密钥'"
          />
        </label>
        <label class="ap-field">
          <span>模型</span>
          <textarea
            v-model="draft.models"
            class="ap-input ap-area"
            rows="3"
            placeholder="一行一个，或用逗号分隔，如 qwen3.8-flash"
          />
        </label>
        <label class="ap-field">
          <span>默认模型</span>
          <input v-model="draft.default_model" class="ap-input" placeholder="留空 = 用第一个" />
        </label>
        <div class="ap-form-acts">
          <button class="btn sm" type="submit" :disabled="saving">
            {{ saving ? '保存中…' : '保存并启用' }}
          </button>
          <button class="btn ghost sm" type="button" @click="draft = null">取消</button>
        </div>
      </form>

      <button v-if="!draft" class="btn ghost sm ap-new" @click="startNew">＋ 添加接口</button>
      <div v-if="msg" class="ap-msg" :class="{ ok: msgOk }">{{ msg }}</div>
    </div>
  </div>
</template>

<style scoped>
.ap-mask {
  position: fixed;
  inset: 0;
  z-index: 200;
  /* v71ak：独立合成层，避免无独显的 WebView2 在浮层开关时留下文字残影 */
  transform: translateZ(0);
  backface-visibility: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgb(0 0 0 / 0.45);
}
.ap-panel {
  width: min(620px, 92vw);
  max-height: 86vh;
  overflow: auto;
  isolation: isolate;
  will-change: transform;
  transform: translateZ(0);
  backface-visibility: hidden;
  padding: 16px;
  border-radius: var(--radius);
  border: 1px solid var(--border-light);
  background: var(--bg-elevated);
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ap-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.ap-title {
  font-size: calc(14px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}
.ap-sub {
  margin-top: 3px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  line-height: 1.5;
}
.ap-empty {
  padding: 14px 4px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.ap-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ap-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
}
.ap-item.active {
  border-color: var(--accent-border);
}
.ap-item-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.ap-name {
  font-size: calc(12.5px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}
.ap-badge {
  align-self: flex-start;
  font-size: calc(10.5px * var(--fs-scale, 1));
  padding: 0 6px;
  border-radius: 8px;
  color: var(--accent);
  background: var(--accent-soft, rgb(124 108 240 / 0.16));
}
.ap-meta {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ap-item-acts {
  display: flex;
  gap: 4px;
  flex: none;
}
.ap-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
}
.ap-form-title {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text-muted);
}
.ap-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.ap-input {
  height: 28px;
  padding: 0 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--text);
  font-size: calc(12px * var(--fs-scale, 1));
}
.ap-area {
  height: auto;
  padding: 6px 8px;
  resize: vertical;
  font-family: inherit;
  line-height: 1.5;
}
.ap-form-acts {
  display: flex;
  gap: 6px;
}
.ap-new {
  align-self: flex-start;
}
.ap-msg {
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.5;
  color: var(--danger);
}
.ap-msg.ok {
  color: var(--ok, #35c48e);
}
.ap-item-acts .danger {
  color: var(--danger);
}
</style>
