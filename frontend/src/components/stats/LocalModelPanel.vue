<script setup>
/**
 * 看板 · 本地模型设置（v46）。
 *
 * 用户要求：「ai 链路与模型配置改为本地模型设置，只用来管理和设置本地模型，
 * 要包含本地模型的各类情况。」
 *
 * 所以这块**只管本机 ollama**，不再混 API 密钥与链路切换（那些在加工区的
 * 创作模型里）。要回答的是「本地模型现在什么状态、装了哪些、怎么加」：
 *   · 服务：是否在跑 / 版本 / 地址 / 开机自启
 *   · 已装模型：名字、参数量、量化、体积、更新时间；可设为默认
 *   · 拉取新模型：带进度（后台任务 + 轮询）
 *   · 存储：模型目录、占用合计
 *
 * 本地大模型的职责边界：只做文件整理与系统管理，不参与创作（创作走 API）。
 */
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'
import { settingsApi } from '../../api/client'
import { ollamaApi } from '../../api/components'

const toast = inject('toast', null)

const loading = ref(true)
const status = ref(null)
const err = ref('')
const pulling = ref(null)
const pullName = ref('')
let pollTimer = null

const models = computed(() => status.value?.models || [])
const totalSize = computed(() => models.value.reduce((s, m) => s + (m.size || 0), 0))
const totalText = computed(() => {
  const gb = totalSize.value / 1024 ** 3
  return gb >= 1 ? `${gb.toFixed(1)} GB` : `${(totalSize.value / 1024 ** 2).toFixed(0)} MB`
})

/** 常用小模型：给个起点，省得用户不知道填什么 */
const SUGGEST = ['qwen2.5:3b', 'qwen2.5:7b', 'llama3.2:3b', 'gemma2:2b']

async function load() {
  loading.value = true
  err.value = ''
  try {
    status.value = await ollamaApi.status()
  } catch (e) {
    err.value = String(e.message || e).slice(0, 120)
  } finally {
    loading.value = false
  }
}

/** 设为默认：写 ollama.model（本地链没单独配 model_create 时用它）。 */
async function setDefault(m) {
  try {
    await settingsApi.saveOllamaSettings({ model: m.name })
    toast?.(`本地默认模型已设为「${m.name}」`, 'success')
    await load()
  } catch (e) {
    toast?.('设置失败：' + (e.message || e), 'error')
  }
}

async function toggleAutoStart() {
  const next = !status.value?.auto_start
  try {
    await ollamaApi.setAutoStart(next)
    toast?.(next ? '已开启：缺少本地模型时自动拉起' : '已关闭自动拉起', 'success')
    await load()
  } catch (e) {
    toast?.('设置失败：' + (e.message || e), 'error')
  }
}

/** 拉取：后台任务 + 每 1.2 秒轮询进度。 */
async function startPull(name) {
  const target = String(name || pullName.value).trim()
  if (!target) {
    toast?.('先填模型名，如 qwen2.5:3b', 'warn')
    return
  }
  try {
    const r = await ollamaApi.pull(target)
    pulling.value = r.task
    pullName.value = ''
    pollTimer = setInterval(async () => {
      try {
        const t = await ollamaApi.pullStatus(pulling.value.id)
        pulling.value = t
        if (t.done) {
          clearInterval(pollTimer)
          pollTimer = null
          if (t.status === 'done') {
            toast?.(`「${t.name}」下载完成`, 'success')
            await load()
          } else {
            toast?.('下载失败：' + (t.error || '未知原因'), 'error')
          }
        }
      } catch {
        clearInterval(pollTimer)
        pollTimer = null
      }
    }, 1200)
  } catch (e) {
    toast?.('启动下载失败：' + (e.message || e), 'error')
  }
}

onMounted(load)
onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>

<template>
  <div class="card lm-card">
    <div class="card-title">
      <span>▣</span> 本地模型设置
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); font-weight: 400; text-transform: none">
        本地模型只负责文件整理与系统管理，不参与创作
      </span>
      <div class="spacer" style="flex: 1"></div>
      <button class="btn ghost sm" :disabled="loading" @click="load">
        {{ loading ? '检测中…' : '重新检测' }}
      </button>
    </div>

    <div v-if="err" class="alert warn">{{ err }}</div>

    <!-- 服务状态 -->
    <div v-if="status" class="lm-state">
      <span class="lm-dot" :class="status.running ? 'on' : 'off'"></span>
      <b>{{ status.running ? '服务运行中' : '服务未运行' }}</b>
      <span v-if="status.version" class="dim mono">v{{ status.version }}</span>
      <span class="dim mono">{{ status.base_url }}</span>
      <div class="spacer" style="flex: 1"></div>
      <label class="lm-switch" title="缺少本地模型时是否自动拉起 ollama 进程">
        <input type="checkbox" :checked="status.auto_start" @change="toggleAutoStart" />
        自动拉起
      </label>
    </div>

    <!-- 未运行时的处置说明 -->
    <div v-if="status && !status.running" class="lm-hint">
      没检测到 ollama。本地模型用于文件整理与系统管理（如批量改名、归档、
      生成索引），不参与创作。装好后这里会列出已下载的模型。
      <div class="dim" style="margin-top: 4px">
        官方安装包：<span class="mono">https://ollama.com/download</span>；装完运行
        <span class="mono">ollama serve</span>。
      </div>
    </div>

    <!-- 已装模型 -->
    <div v-if="models.length" class="lm-list">
      <div v-for="m in models" :key="m.name" class="lm-row">
        <div class="lm-main">
          <span class="lm-name mono">{{ m.name }}</span>
          <span v-if="m.params" class="badge">{{ m.params }}</span>
          <span v-if="m.quant" class="badge">{{ m.quant }}</span>
        </div>
        <span class="lm-size dim mono">{{ m.size_text }}</span>
        <button class="btn ghost sm" @click="setDefault(m)">设为默认</button>
      </div>
      <div class="lm-total dim">
        共 {{ models.length }} 个模型 · 合计 {{ totalText }}
        <span v-if="status?.model_dir" class="mono"> · {{ status.model_dir }}</span>
      </div>
    </div>
    <div v-else-if="status && status.running" class="lm-hint">
      服务在跑，但还没有下载任何模型。下面拉取一个即可。
    </div>

    <!-- 拉取新模型 -->
    <div class="lm-pull">
      <input
        v-model="pullName"
        class="lm-input"
        placeholder="拉取模型，如 qwen2.5:3b"
        @keydown.enter="startPull()"
      />
      <!-- ollama 没跑时下载必然失败，直接禁用并说明原因，避免点了才报错 -->
      <button
        class="btn sm"
        :disabled="(!!pulling && !pulling.done) || !status?.running"
        :title="status?.running ? '' : '本地模型服务未运行，先启动 ollama 再下载'"
        @click="startPull()"
      >
        下载
      </button>
      <button
        v-for="s in SUGGEST"
        :key="s"
        class="btn ghost sm"
        :disabled="!status?.running"
        :title="status?.running ? `下载 ${s}` : '本地模型服务未运行'"
        @click="startPull(s)"
      >
        {{ s }}
      </button>
    </div>

    <!-- 下载进度 -->
    <div v-if="pulling" class="lm-progress">
      <div class="lm-prog-head">
        <span class="mono">{{ pulling.name }}</span>
        <span class="dim">{{ pulling.detail }}</span>
        <div class="spacer" style="flex: 1"></div>
        <span class="mono">{{ pulling.percent }}%</span>
      </div>
      <div class="lm-bar"><span :style="{ width: pulling.percent + '%' }" /></div>
      <div v-if="pulling.error" class="lm-err">{{ pulling.error }}</div>
    </div>
  </div>
</template>

<style scoped>
.lm-card {
  padding: 14px 16px 16px;
}
.lm-state {
  display: flex;
  align-items: center;
  gap: 9px;
  flex-wrap: wrap;
  font-size: calc(12px * var(--fs-scale, 1));
  margin-bottom: 10px;
}
.lm-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}
.lm-dot.on {
  background: var(--ok, #35c48e);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok, #35c48e) 22%, transparent);
}
.lm-dot.off {
  background: var(--danger);
}
.lm-switch {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  cursor: pointer;
}
.lm-hint {
  padding: 9px 11px;
  border-radius: var(--radius-sm);
  border: 1px dashed var(--line);
  background: var(--bg-elevated);
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.7;
  color: var(--text-muted);
}
.lm-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.lm-row {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-elevated);
}
.lm-main {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1;
  min-width: 0;
}
.lm-name {
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-size {
  font-size: calc(11px * var(--fs-scale, 1));
  flex: none;
}
.lm-total {
  padding: 5px 2px;
  font-size: calc(10.5px * var(--fs-scale, 1));
}
.lm-pull {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}
.lm-input {
  flex: 1 1 200px;
  min-width: 0;
  height: 28px;
  padding: 0 9px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.lm-progress {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
}
.lm-prog-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-muted);
  margin-bottom: 5px;
}
.lm-bar {
  height: 5px;
  border-radius: var(--radius-xs);
  background: var(--bg-input);
  overflow: hidden;
}
.lm-bar span {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.3s ease;
}
.lm-err {
  margin-top: 5px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--danger);
}
</style>
