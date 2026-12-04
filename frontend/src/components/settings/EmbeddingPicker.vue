<script setup>
/**
 * 嵌入模型选择面板（v69i 从 SettingsComponents 抽出，守 500 行棘轮）。
 *
 * 为什么单独成组件：它是"智能检索相关性的来源"，切换成本比其他组件高
 * （必须清空旧向量并重建），逻辑上自洽，适合独立。
 *
 * **切换模型为什么要清空向量**：不同 bge 模型的维度不同
 * （512 / 768 / 1024）。维度不同的向量算余弦**不会报错**，
 * 只会给出无意义的分数 —— 表现为"检索结果莫名其妙但不报错"，
 * 极难自查。所以切换时必须清空，并提示用户重建。
 */
import { computed, inject, onMounted, ref } from 'vue'
import { askConfirm } from '../../composables/useConfirm'

import { api } from '../../api/client'
import { componentsApi } from '../../api/components'

const toast = inject('toast', null)

const models = ref([])
const current = ref('')
const dim = ref(0)
const loading = ref(false)
const busy = ref('')

async function load() {
  loading.value = true
  try {
    const d = await api.get('/api/settings/embedding-models')
    models.value = d.models || []
    current.value = d.current || ''
    dim.value = Number(d.dim || 0)
  } catch {
    models.value = []
  } finally {
    loading.value = false
  }
}

const list = computed(() =>
  (models.value || []).map((m) => ({
    id: String(m.id || ''),
    label: String(m.label || m.id || ''),
    dim: Number(m.dim || 0),
    size: String(m.size_text || ''),
    cached: !!m.cached,
    recommended: !!m.recommended,
    hint: String(m.hint || '')
  }))
)

async function pick(m) {
  const id = String(m?.id || '')
  if (!id || id === current.value || busy.value) return
  const okGo = askConfirm({
    lines: String(
      `切换到「${m.label || id}」？\n\n` +
        '注意：不同模型的向量维度不同，切换会清空现有向量库，' +
        '之后需要重建索引（重建完成前智能检索的召回会变少）。'
    ).split('\n'),
    danger: true
  })
  if (!okGo) return
  busy.value = id
  try {
    const r = await componentsApi.setEmbeddingModel(id)
    current.value = id
    dim.value = Number(r?.dim || 0)
    const cleared = Number(r?.vectors_cleared || 0)
    toast?.(
      `嵌入模型已切换为「${m.label || id}」` +
        (cleared > 0 ? `，已清空 ${cleared} 条旧向量（需重建）` : ''),
      'success'
    )
  } catch (e) {
    toast?.('切换失败：' + (e.message || e), 'error')
  } finally {
    busy.value = ''
  }
}

async function rebuild() {
  if (busy.value) return
  busy.value = 'rebuild'
  try {
    await api.post('/api/settings/embeddings/rebuild', {})
    toast?.('已开始重建向量库，进度见任务栏', 'success')
  } catch (e) {
    toast?.('重建失败：' + (e.message || e), 'error')
  } finally {
    busy.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="pick-head">
    可选模型
    <span v-if="loading" class="dim">加载中…</span>
    <span v-else class="dim">{{ list.length }} 档</span>
    <span v-if="dim" class="dim">· 当前 {{ dim }} 维</span>
  </div>
  <div class="model-grid">
    <button
      v-for="m in list"
      :key="m.id"
      class="model-chip"
      :class="{ on: m.id === current, busy: busy === m.id }"
      :title="m.hint"
      @click="pick(m)"
    >
      <span class="model-name">{{ m.label }}</span>
      <span class="model-meta">
        {{ m.size }} · {{ m.dim }}维
        <span v-if="m.cached" class="badge ok" style="margin-left: 4px">已缓存</span>
      </span>
    </button>
  </div>
  <div v-if="!list.length && !loading" class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); padding: 4px 0 8px">
    没有可用档位（后端目录未加载）
  </div>

  <!-- 切换模型会清空向量，必须给一个重建入口，否则用户只能干等 -->
  <div class="pick-head" style="margin-top: 6px">
    向量库
    <span class="dim">切换模型后需要重建，否则智能检索召回会变少</span>
    <div class="spacer" style="flex: 1"></div>
    <button class="btn ghost sm" :disabled="!!busy" @click="rebuild">
      {{ busy === 'rebuild' ? '重建中…' : '重建向量库' }}
    </button>
  </div>
</template>
