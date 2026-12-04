<script setup>
/**
 * 组件多版本面板（v69j）。
 *
 * 用户要求：「同一组件的多个版本共存切换，即对于某版本按钮，在点击时
 * 未安装则触发下载（可停止）；已安装则直接切换到该版本（需要重启则提示）」。
 *
 * 所以这一格只有三种状态，点一下做一件事：
 *   · 已装 + 非当前 → 切换（立刻生效，不重启）
 *   · 已装 + 当前   → 无操作（按钮标「当前」）
 *   · 未装          → 下载（下载中显示进度条 + 停止）
 *
 * 为什么不用 `model-chip` 那种纯按钮：下载要显示百分比、速度、剩余时间，
 * 一个 chip 塞不下。所以下载中那条会展开成一行进度条。
 */
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'

import { componentsApi } from '../../api/components'

const props = defineProps({
  /** 组件名：'yt-dlp' | 'ffmpeg' */
  compKey: { type: String, required: true }
})
const emit = defineEmits(['changed'])
const toast = inject('toast', null)

const versions = ref([])
const active = ref('')
const root = ref('')
const note = ref('')
const loading = ref(false)
const err = ref('')

/** 正在下的版本 id（空 = 没在下） */
const downloading = ref('')
/** 后端返回的进度快照 */
const dl = ref(null)
/** 正在切换的版本（按钮防重复点） */
const switching = ref('')
let timer = null

async function load() {
  loading.value = true
  err.value = ''
  try {
    const d = await componentsApi.versions(props.compKey)
    versions.value = d.versions || []
    active.value = String(d.active || '')
    root.value = String(d.root || '')
    note.value = String(d.note || '')
  } catch (e) {
    err.value = String(e.message || e).slice(0, 120)
  } finally {
    loading.value = false
  }
}

/** 判断某版本是否就是当前生效的那个。
 *
 * 后端返回的 `active` 是**可执行文件全路径**（Windows 上是反斜杠），
 * 所以不能直接 `includes('/' + id + '/')` —— 那样在 Windows 上永远不匹配，
 * 表现是"装好了、切过去了，但界面没有任何一个版本标『当前』"。
 * 统一把分隔符归一成 `/` 再比。
 */
function isActive(v) {
  if (!v.installed || !active.value) return false
  const norm = String(active.value).replace(/\\/g, '/')
  return norm.includes(`/${v.id}/`)
}

function fmtSpeed(bps) {
  const n = Number(bps) || 0
  if (n >= 1 << 20) return `${(n / (1 << 20)).toFixed(1)}MB/s`
  if (n >= 1 << 10) return `${Math.round(n / 1024)}KB/s`
  return `${n}B/s`
}

function fmtEta(s) {
  const n = Number(s) || 0
  if (n <= 0) return ''
  if (n < 60) return `剩 ${n}s`
  return `剩 ${Math.ceil(n / 60)}min`
}

/** 点版本按钮：已装则切换，未装则下载 */
async function pick(v) {
  if (downloading.value || switching.value) return

  if (v.installed) {
    if (isActive(v)) return
    switching.value = v.id
    try {
      const r = await componentsApi.activateVersion(props.compKey, v.id)
      // 后端明确说了要重启才提示；正常情况 ytdlp.find_bin 现读配置，不用重启
      if (r?.restart_required) {
        toast?.(`已切到 ${v.label}，需要重启软件后生效`, 'warn', 6000)
      } else {
        toast?.(`已切换到 ${v.label}`, 'success')
      }
      await load()
      emit('changed')
    } catch (e) {
      toast?.('切换失败：' + (e.detail || e.message || e), 'error')
    } finally {
      switching.value = ''
    }
    return
  }

  // 未装 → 下载。
  // 先放一个占位快照：后端要等 HTTP 响应头回来才知道 total，
  // 这之前 `dl` 若是 null，进度行会只显示版本名 + 停止按钮，
  // 看起来像"没反应"（UI 实测就是这个现象）。
  downloading.value = v.id
  dl.value = { percent: 0, size_text: '连接中…', state: 'running', speed_bps: 0, eta_s: 0 }
  try {
    const r = await componentsApi.installVersion(props.compKey, v.id)
    if (r?.ok === false && r?.busy) {
      toast?.(r.error || '已有下载在进行', 'warn')
      downloading.value = ''
      dl.value = null
      return
    }
    poll()
  } catch (e) {
    toast?.('下载启动失败：' + (e.detail || e.message || e), 'error')
    downloading.value = ''
    dl.value = null
  }
}

/** 轮询进度。下完/失败/取消就停，不无限轮。
 *
 * **终态必须立刻收尾**：后端会保留 done/failed/cancelled 快照 20 秒
 * （让最后几次轮询能读到结果），如果前端只看"有没有 download"，
 * 点了停止之后进度行会挂着不动 20 秒 —— 用户以为没停掉。
 */
function poll() {
  stopPoll()
  timer = setInterval(async () => {
    try {
      const d = await componentsApi.downloadProgress(props.compKey)
      const cur = d?.download
      if (!cur) {
        finish()
        return
      }
      dl.value = cur
      if (cur.state === 'done') {
        toast?.(`${cur.version} 下载完成，已切换`, 'success', 4000)
        finish()
      } else if (cur.state === 'failed') {
        toast?.('下载失败：' + (cur.error || ''), 'error', 8000)
        finish()
      } else if (cur.state === 'cancelled') {
        toast?.('已停止下载', 'warn')
        finish()
      }
    } catch {
      // 轮询失败不弹错（服务重启时会有几次 502，不打扰用户）
    }
  }, 500)
}

/** 收尾：停轮询、清下载态、重新拉版本列表（让「已装」标记刷新）。 */
function finish() {
  stopPoll()
  downloading.value = ''
  dl.value = null
  load()
  emit('changed')
}

function stopPoll() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

async function cancel() {
  try {
    await componentsApi.cancelVersion(props.compKey)
  } catch (e) {
    toast?.('停止失败：' + (e.message || e), 'error')
  }
}

const downloadingLabel = computed(() => {
  const v = versions.value.find((x) => x.id === downloading.value)
  return v ? v.label : downloading.value
})

onMounted(load)
onUnmounted(stopPoll)

defineExpose({ load })
</script>

<template>
  <div class="pick-head">
    可选版本
    <span v-if="loading" class="dim">加载中…</span>
    <span v-else class="dim">{{ versions.length }} 档 · 可共存</span>
    <span v-if="note" class="dim" style="color: var(--warn)">{{ note }}</span>
  </div>

  <div v-if="err" class="alert warn" style="margin-bottom: 6px">{{ err }}</div>

  <div class="model-grid">
    <button
      v-for="v in versions"
      :key="v.id"
      class="model-chip ver-chip"
      :class="{
        on: isActive(v),
        installed: v.installed,
        busy: switching === v.id || downloading === v.id,
        disabled: !!downloading && downloading !== v.id
      }"
      :title="
        v.installed
          ? isActive(v)
            ? '当前生效版本'
            : '已安装 · 点击切换'
          : v.downloadable
            ? '未安装 · 点击下载'
            : v.hint || '需手动安装'
      "
      @click="pick(v)"
    >
      <span class="model-name">
        {{ v.label }}
        <span v-if="isActive(v)" class="badge ok" style="margin-left: 4px">当前</span>
        <span v-else-if="v.installed" class="badge" style="margin-left: 4px">已装</span>
      </span>
      <span class="model-meta">
        <template v-if="downloading === v.id"> 下载中 {{ dl?.percent ?? 0 }}% </template>
        <template v-else-if="switching === v.id">切换中…</template>
        <template v-else-if="v.installed">{{ v.size_text }}</template>
        <template v-else-if="v.downloadable">↓ {{ v.size_text }}</template>
        <template v-else>{{ v.hint || '需手动安装' }}</template>
      </span>
      <!-- 进度条：只在下这个版本时出现 -->
      <span v-if="downloading === v.id && dl" class="ver-bar">
        <i :style="{ width: (dl.percent || 0) + '%' }"></i>
      </span>
    </button>
  </div>

  <!-- 下载中：单独一条，给足空间显示速度/剩余 + 停止按钮 -->
  <div v-if="downloading && dl" class="dl-row">
    <span class="dl-title mono">{{ downloadingLabel }}</span>
    <div class="dl-bar"><i :style="{ width: (dl.percent || 0) + '%' }"></i></div>
    <span class="dim dl-meta">
      <!-- 百分比一定显示：用户最关心"还要多久"，大小/速度是辅助 -->
      <b class="dl-pct">{{ Math.round(dl.percent || 0) }}%</b>
      <template v-if="dl.size_text"> · {{ dl.size_text }}</template>
      <template v-if="dl.speed_bps"> · {{ fmtSpeed(dl.speed_bps) }}</template>
      <template v-if="dl.eta_s"> · {{ fmtEta(dl.eta_s) }}</template>
    </span>
    <button class="btn ghost sm" @click="cancel">停止</button>
  </div>

  <div v-if="root" class="dim ver-root">
    版本目录：<span class="mono">{{ root }}</span>
  </div>
</template>

<style scoped>
/* 版本 chip 比模型 chip 稍高：要能塞下第二行说明和细进度条 */
.ver-chip {
  min-height: 46px;
  position: relative;
  overflow: hidden;
}
.ver-chip.installed:not(.on) {
  border-color: var(--border-light);
}
.ver-chip.disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.ver-chip .model-meta {
  color: var(--text-dim);
}
/* chip 内的细进度条（下载这个版本时才画） */
.ver-bar {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2px;
  background: var(--bg-input);
  display: block;
}
.ver-bar i {
  display: block;
  height: 100%;
  background: var(--accent, #4c8dff);
  transition: width 0.3s ease;
}

/* 下载中那一条 */
.dl-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  margin: 6px 0 2px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
}
.dl-title {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text);
  flex: none;
  max-width: 90px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dl-bar {
  flex: 1;
  height: 4px;
  border-radius: 2px;
  background: var(--bg-input);
  overflow: hidden;
  min-width: 60px;
}
.dl-bar i {
  display: block;
  height: 100%;
  background: var(--accent, #4c8dff);
  transition: width 0.3s ease;
}
.dl-meta {
  font-size: calc(10.5px * var(--fs-scale, 1));
  flex: none;
  white-space: nowrap;
}
/* 百分比加重：一眼能看出进度，不用去读数字串 */
.dl-pct {
  color: var(--text);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.ver-root {
  font-size: calc(10.5px * var(--fs-scale, 1));
  padding: 4px 0 6px;
  word-break: break-all;
}
</style>
