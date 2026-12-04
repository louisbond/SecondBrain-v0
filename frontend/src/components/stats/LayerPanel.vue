<script setup>
/**
 * 看板 · A/B/C/D 四层（v45 新增）。
 *
 * 用户要求：「看板新增采集、加工、原创、系统日志四个模块及 A/B/C/D 四层，
 * A/B/C 展示入库 MD 内容情况并以 MD 存储，D 不以 MD 存储，但可选择导出 MD。」
 *
 * 口径（后端 `GET /api/stats/layers`）：
 *   A 采集 = 01_Inbox      B 加工 = 02_Processed    C 原创 = 03_Notes
 *   D 系统日志 = jobs 表 + data/logs/app.log，**不落 MD**
 *
 * D 层的「导出 MD」是**按需**动作：点一次才写一份报表到 `_reports/`，
 * 不会因为打开看板就往 vault 里塞文件。
 */
import { computed, inject, onMounted, ref } from 'vue'
import { statsApi } from '../../api/stats'

const toast = inject('toast', null)

const loading = ref(true)
const err = ref('')
const layers = ref([])
const modules = ref({})
const exporting = ref(false)

const mdLayers = computed(() => layers.value.filter((x) => x.md))
const dLayer = computed(() => layers.value.find((x) => x.key === 'D') || null)

/** 每层的说明：让用户知道这个数字统计的是哪个目录。 */
const DESC = {
  A: '01_Inbox · 采集到的原文',
  B: '02_Processed · AI 总结 + 手稿',
  C: '03_Notes · 自己写的笔记',
  D: 'jobs 表 + app.log · 不落 MD'
}

function fmtBytes(n) {
  const v = Number(n || 0)
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / 1024 / 1024).toFixed(1)} MB`
}

function fmtTime(s) {
  if (!s) return '—'
  return String(s).replace('T', ' ').slice(0, 16)
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const d = await statsApi.layers()
    layers.value = d.layers || []
    modules.value = d.modules || {}
  } catch (e) {
    err.value = String(e.message || e).slice(0, 100)
  } finally {
    loading.value = false
  }
}

async function exportD() {
  if (exporting.value) return
  exporting.value = true
  try {
    const r = await statsApi.exportDLayer()
    toast?.(`已导出：${r.path?.split(/[\\/]/).pop() || '系统日志.md'}`, 'success')
    await load()
  } catch (e) {
    toast?.('导出失败：' + (e.message || e), 'error')
  } finally {
    exporting.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="card layer-card">
    <div class="card-title">
      <span>▦</span> A / B / C / D 四层
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); font-weight: 400; text-transform: none">
        前三层数磁盘上的 MD 文件，下面四个模块数数据库里的条目 —— 两者口径不同
      </span>
      <div class="spacer" style="flex: 1"></div>
      <button class="btn ghost sm" :disabled="loading" @click="load">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>

    <div v-if="err" class="alert warn" style="margin-bottom: 8px">{{ err }}</div>

    <div class="layer-grid">
      <div v-for="l in mdLayers" :key="l.key" class="layer-item">
        <div class="layer-head">
          <span class="layer-key" :class="`k-${l.key}`">{{ l.key }}</span>
          <span class="layer-label">{{ l.label }}</span>
          <div class="spacer" style="flex: 1"></div>
          <span class="badge">{{ l.files }} 篇</span>
        </div>
        <div class="layer-desc dim">{{ DESC[l.key] }}</div>
        <div class="layer-nums">
          <span>{{ (l.chars || 0).toLocaleString() }} 字</span>
          <span class="dim">{{ fmtBytes(l.bytes) }}</span>
        </div>
        <div class="layer-time dim">
          最近更新：{{ fmtTime(l.updated) }}
          <span v-if="l.missing" class="badge warn">目录不存在</span>
        </div>
      </div>

      <!-- D 层：不落 MD，可导出 -->
      <div v-if="dLayer" class="layer-item d-layer">
        <div class="layer-head">
          <span class="layer-key k-D">D</span>
          <span class="layer-label">{{ dLayer.label }}</span>
          <div class="spacer" style="flex: 1"></div>
          <span class="badge">{{ dLayer.files }} 条任务</span>
        </div>
        <div class="layer-desc dim">{{ DESC.D }}</div>
        <div class="layer-nums">
          <span>{{ dLayer.failed || 0 }} 条失败</span>
          <span class="dim">不以 MD 存储</span>
        </div>
        <div class="layer-time dim">最近更新：{{ fmtTime(dLayer.updated) }}</div>
        <button class="btn ghost sm export-btn" :disabled="exporting" @click="exportD">
          {{ exporting ? '导出中…' : '⤓ 导出 MD' }}
        </button>
      </div>
    </div>

    <!-- 四模块当前状态 -->
    <div class="mod-row">
      <div v-for="(m, k) in modules" :key="k" class="mod-item">
        <span class="mod-label">{{ m.label }}</span>
        <span class="mod-nums">
          <template v-if="k === 'collect'">
            <b>{{ m.items }}</b> 条素材 · 待审阅 {{ m.to_ingest }} · 失败 {{ m.failed }}
          </template>
          <template v-else-if="k === 'process'">
            待加工 <b>{{ m.to_parse }}</b> · 待手核 {{ m.to_review }} · 已入 B 层
            {{ m.reviewed }}
          </template>
          <template v-else-if="k === 'original'">
            <b>{{ m.notes }}</b> 篇笔记（已入 C 层）
          </template>
          <template v-else>
            <b>{{ m.jobs }}</b> 条任务 · 失败 {{ m.failed }}
          </template>
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.layer-card {
  padding: 14px 16px 16px;
}
.layer-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 10px;
}
.layer-item {
  position: relative;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--bg-elevated);
}
.layer-item.d-layer {
  border-style: dashed;
}
.layer-head {
  display: flex;
  align-items: center;
  gap: 7px;
}
.layer-key {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: var(--radius-xs);
  font-size: calc(11.5px * var(--fs-scale, 1));
  font-weight: 700;
  color: #fff;
  background: var(--accent, #4f9cf9);
}
.layer-key.k-A {
  background: #4f9cf9;
}
.layer-key.k-B {
  background: #35c48e;
}
.layer-key.k-C {
  background: #f5a524;
}
.layer-key.k-D {
  background: #7c8798;
}
.layer-label {
  font-size: calc(12.5px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}
.layer-desc {
  margin-top: 5px;
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1.5;
}
.layer-nums {
  display: flex;
  gap: 10px;
  margin-top: 6px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text);
}
.layer-time {
  margin-top: 4px;
  font-size: calc(10.5px * var(--fs-scale, 1));
}
.export-btn {
  margin-top: 8px;
}

.mod-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}
.mod-item {
  display: flex;
  align-items: baseline;
  gap: 7px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.mod-label {
  font-weight: 600;
  color: var(--text-muted);
}
.mod-nums b {
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
</style>
