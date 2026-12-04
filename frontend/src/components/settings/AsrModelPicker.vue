<script setup>
/**
 * 转写模型选择面板（v69i 从 SettingsComponents 抽出，守 500 行棘轮）。
 *
 * 含两块：
 *   · 识别策略（字幕优先 / 强制转写）—— 决定"怎么拿到文本"；
 *   · 可选模型网格（9 档，带体积 + 是否已缓存）。
 *
 * 与 EmbeddingPicker 同构：点档位即切换，不需要手填。
 */
import { computed, inject, onMounted, ref } from 'vue'

import { settingsApi } from '../../api/client'
import AsrPolicyPicker from './AsrPolicyPicker.vue'

const toast = inject('toast', null)

const models = ref([])
const current = ref('')
const loading = ref(false)
const saving = ref('')

/**
 * 并发配置的实际生效情况（v71o，2026-11-30）。
 *
 * 后端会把它夹到本机能承受的值：CPU-only 上 `gpu=false` 时最多 1 个
 * 转写 worker（并行 2 条实测只有 1.08x 加速，内存却从 1.1GB 涨到 2.2GB）。
 *
 * 夹值是对的，但用户看不到 —— 只知道"我配了 2 好像没生效"。
 * 这里把 `requested / effective / clamped / reason` 显示出来，
 * 比让他去翻一天 102 条的启动日志直观得多。
 */
const concurrency = ref(null)

async function load() {
  loading.value = true
  try {
    const d = await settingsApi.getAsrModels()
    models.value = d.models || d.catalog || []
    current.value = d.current || ''
    concurrency.value = d.concurrency || null
  } catch {
    models.value = []
    concurrency.value = null
  } finally {
    loading.value = false
  }
}

const list = computed(() =>
  (models.value || []).map((m) => ({
    id: String(m.id || m.key || m.name || ''),
    label: String(m.label || m.name || m.id || ''),
    size: String(m.size || m.size_mb || ''),
    cached: !!m.cached,
    recommended: !!m.recommended
  }))
)

async function pick(m) {
  const id = String(m?.id || m?.key || '')
  if (!id || id === current.value || saving.value) return
  saving.value = id
  try {
    await settingsApi.saveAsrModel({ model_size: id })
    current.value = id
    toast?.(`转写模型已切换为「${m.label || id}」`, 'success')
  } catch (e) {
    toast?.('切换失败：' + (e.message || e), 'error')
  } finally {
    saving.value = ''
  }
}

onMounted(load)

defineExpose({ load })
</script>

<template>
  <!-- 识别策略：决定「怎么拿到文本」 -->
  <div class="pick-head">
    识别策略
    <span class="dim">字幕优先最快；强制转写更稳，但慢</span>
  </div>
  <AsrPolicyPicker />

  <div class="pick-head">
    可选模型
    <span v-if="loading" class="dim">加载中…</span>
    <span v-else class="dim">{{ list.length }} 档</span>
  </div>
  <div class="model-grid">
    <button
      v-for="m in list"
      :key="m.id"
      class="model-chip"
      :class="{ on: m.id === current, busy: saving === m.id }"
      :title="m.recommended ? '推荐档位' : ''"
      @click="pick(m)"
    >
      <span class="model-name">{{ m.label }}</span>
      <span class="model-meta">
        {{ m.size }}
        <span v-if="m.cached" class="badge ok" style="margin-left: 4px">已缓存</span>
      </span>
    </button>
  </div>
  <div v-if="!list.length && !loading" class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); padding: 4px 0 8px">
    没有可用档位（后端目录未加载）
  </div>

  <!-- 并发实际生效值（v71o）。
       只在"被夹过"时提示 —— 值前后一致时多一行字只会添噪音。
       措辞必须带上「你填了几个」，否则用户仍然不知道自己的配置去哪了。 -->
  <div v-if="concurrency && concurrency.clamped" class="conc-tip">
    <span class="conc-tip-main">
      并发固定为 {{ concurrency.effective }}（你配置的是 {{ concurrency.requested }}，本机未采纳）
    </span>
    <span v-if="concurrency.reason" class="conc-tip-reason">{{ concurrency.reason }}</span>
  </div>
</template>

<style scoped>
/* 并发提示条：比正文小一号，用中性色 —— 这不是错误，是说明 */
.conc-tip {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 6px;
  padding: 6px 10px;
  border-radius: var(--radius, 6px);
  border: 1px solid var(--line, #33353d);
  background: var(--bg-elevated, #22242b);
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.5;
  color: var(--text-dim, #9aa0ac);
}
.conc-tip-main {
  color: var(--text, #d0d4dc);
}
.conc-tip-reason {
  color: var(--text-dim, #9aa0ac);
}
</style>
