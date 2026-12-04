<script setup>
/**
 * 自检卡（v64）。
 *
 * 用户 2026-11-20：「怎么每次查都这么多错误，这些 bug 日志都侦察到了吗，
 * 没有则优化该模块」。这里把 `/api/diagnostics` 的四类信息摊开：
 *   · 组件就绪（yt-dlp / ffmpeg / 识别模型 / AI 接口）
 *   · 失败素材（带原因 + 怎么办）
 *   · 失败任务
 *   · 最近日志里的 ERROR / WARNING
 *
 * 只读，不修数据；「刷新」随时重查，「复制」把整段贴给客服/开发者。
 */
import { computed, inject, onMounted, ref } from 'vue'
import { api } from '../../api/client'

const toast = inject('toast', null)

const loading = ref(false)
const data = ref(null)
const showErrors = ref(false)
/**
 * 上次真正请求接口的时间（毫秒）。
 *
 * v71j（用户 2026-11-29：「自检卡片和摆设差不多」）。
 *
 * 这张卡只在 `onMounted` 拉一次 —— 用户开着设置页时后台又失败了 20 条，
 * 界面上还是"没有发现失败任务"。加时间戳让"多旧"可见，用户自己知道
 * 该不该点「⟳ 重新检查」。
 */
const checkedAt = ref(0)

async function load() {
  loading.value = true
  try {
    data.value = await api.get('/api/diagnostics')
    checkedAt.value = Date.now()
  } catch (e) {
    toast?.(`自检失败：${e.message || e}`, 'error')
  } finally {
    loading.value = false
  }
}

/** 「3 分钟前检查」这类文案。 */
const checkedText = computed(() => {
  const t = Number(checkedAt.value || 0)
  if (!t) return ''
  const mins = Math.floor((Date.now() - t) / 60000)
  if (mins < 1) return '刚刚检查'
  if (mins < 60) return `${mins} 分钟前检查`
  const h = Math.floor(mins / 60)
  return h < 24 ? `${h} 小时前检查` : `${Math.floor(h / 24)} 天前检查`
})

/**
 * 日志告警那一段默认**收起**（原来就是），但收起时用户看不到任何内容，
 * 容易以为"点了没用"。这里给出真正的原因：它收着，不是空的。
 */
const foldedHint = computed(() => {
  const n = data.value?.errors?.length || 0
  if (!n || showErrors.value) return ''
  return `已折叠 ${n} 条，点「展开」查看`
})

async function copyAll() {
  if (!data.value) return
  const d = data.value
  const lines = [`## 自检结论：${d.summary}`, '', '### 组件']
  for (const c of d.checks || []) {
    lines.push(`- ${c.ok ? '✓' : '✕'} ${c.label}：${c.detail}`)
  }
  if (d.items?.length) {
    lines.push('', '### 失败素材')
    for (const it of d.items) {
      lines.push(`- #${it.id} ${it.title || '（无标题）'} · ${it.reason} · ${it.detail}`)
    }
  }
  if (d.jobs?.length) {
    lines.push('', '### 失败任务')
    for (const j of d.jobs) {
      lines.push(`- #${j.id} item ${j.item_id} · ${j.kind} · ${j.message}`)
    }
  }
  if (d.errors?.length) {
    lines.push('', '### 日志告警')
    lines.push(...d.errors.map((e) => `- [${e.level}] ${e.line}`))
  }
  try {
    await navigator.clipboard.writeText(lines.join('\n'))
    toast?.('已复制自检结果', 'success')
  } catch {
    toast?.('复制失败，可以手动选中文本', 'warn')
  }
}

/* v67：加工区复用（只关心"这一条为什么失败"） */
const props = defineProps({
  /**
   * 紧凑模式：只显示「失败素材 / 失败任务 / 日志告警」，
   * 藏掉「组件就绪」那排徽标。
   *
   * 为什么加工区要这个：用户在加工区看到 `ai_failed`，需要立刻知道
   * 是模型没配、还是内容太长、还是接口超时 —— 以前只能去设置页翻自检卡，
   * 或者干脆不知道去哪儿看。诊断数据和设置页是同一份（同一个接口），
   * 不重复实现，只换展示密度。
   */
  compact: { type: Boolean, default: false }
})

onMounted(load)
</script>

<template>
  <div class="card diag-card" :class="{ compact: props.compact }">
    <div class="card-title">
      <span>✚</span> {{ props.compact ? '异常日志' : '自检' }}
      <div class="spacer" style="flex: 1"></div>
      <button v-if="!props.compact" class="btn ghost sm" :disabled="!data" @click="copyAll">
        复制
      </button>
      <button class="btn ghost sm" :disabled="loading" @click="load">
        {{ loading ? '检查中…' : '⟳ 重新检查' }}
      </button>
    </div>

    <div v-if="!data" class="dim" style="font-size: calc(12px * var(--fs-scale, 1))">
      {{ loading ? '正在收集失败素材、任务和日志…' : '还没检查' }}
    </div>

    <template v-else>
      <div class="diag-summary">
        <span class="badge" :class="data.items.length || data.jobs.length ? 'danger' : 'ok'">
          {{ data.summary }}
        </span>
        <!-- v71j：这张卡只在挂载时拉一次，不显示时间的话"没有失败任务"
             可能是半小时前的结论 -->
        <span v-if="checkedText" class="dim diag-when">{{ checkedText }}</span>
      </div>

      <!-- 组件就绪：设置页要看，加工区不需要（那是"环境好不好"，不是"这条为什么失败"） -->
      <div v-if="!props.compact" class="diag-checks">
        <span
          v-for="c in data.checks"
          :key="c.key"
          class="check-item"
          :class="{ bad: !c.ok }"
          :title="c.detail"
        >
          {{ c.ok ? '✓' : '✕' }} {{ c.label }}
        </span>
      </div>

      <div v-if="data.items.length" class="diag-block">
        <div class="diag-h">失败素材 · {{ data.items.length }}</div>
        <div v-for="it in data.items" :key="it.id" class="list-row">
          <span class="grow">
            <span class="title">#{{ it.id }} {{ it.title || '（无标题）' }}</span>
            <span class="sub">{{ it.reason }} · {{ it.detail }}</span>
          </span>
          <span class="dim hint">{{ it.hint }}</span>
        </div>
      </div>

      <div v-if="data.jobs.length" class="diag-block">
        <div class="diag-h">失败任务 · {{ data.jobs.length }}</div>
        <div v-for="j in data.jobs" :key="j.id" class="list-row">
          <span class="grow">
            <span class="title">#{{ j.id }} · {{ j.kind }} · 素材 {{ j.item_id }}</span>
            <span class="sub">{{ j.message }}</span>
          </span>
          <span class="dim">重试 {{ j.attempts }} 次</span>
        </div>
      </div>

      <div v-if="data.errors.length" class="diag-block">
        <div class="diag-h">
          日志告警 · {{ data.errors.length }}
          <button class="btn ghost xs" @click="showErrors = !showErrors">
            {{ showErrors ? '收起' : '展开' }}
          </button>
          <!-- v71j：收起时说明"它收着，不是空的" —— 否则用户以为点了没反应 -->
          <span v-if="foldedHint" class="dim log-fold-hint">{{ foldedHint }}</span>
        </div>
        <div v-if="showErrors" class="diag-log">
          <div
            v-for="(e, i) in data.errors"
            :key="i"
            class="log-line"
            :class="e.level.toLowerCase()"
          >
            <span class="mono lv">{{ e.level }}</span>
            <span class="mono msg">{{ e.line }}</span>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.diag-card {
  padding: 10px 14px 12px;
}
/* v67：紧凑模式（加工区）—— 去掉多余留白，只留可操作的信息 */
.diag-card.compact {
  padding: 8px 12px 10px;
}
.diag-card.compact :deep(.diag-block) {
  margin-top: 6px;
}

.diag-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 4px 0 8px;
}
.diag-when {
  font-size: calc(10.5px * var(--fs-scale, 1));
  font-variant-numeric: tabular-nums;
}
.log-fold-hint {
  font-size: calc(10.5px * var(--fs-scale, 1));
  margin-left: auto;
}
.diag-checks {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  font-size: calc(11.5px * var(--fs-scale, 1));
  margin-bottom: 8px;
}
.check-item {
  color: var(--text-dim);
}
.check-item.bad {
  color: var(--danger);
}
.diag-block {
  margin-top: 8px;
}
.diag-h {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  margin-bottom: 4px;
}
.diag-block .list-row {
  font-size: calc(12px * var(--fs-scale, 1));
}
.hint {
  font-size: calc(11px * var(--fs-scale, 1));
  max-width: 220px;
  text-align: right;
}
.diag-log {
  max-height: 260px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  padding: 6px 8px;
}
.log-line {
  display: flex;
  gap: 8px;
  font-size: calc(11px * var(--fs-scale, 1));
  padding: 2px 0;
}
.log-line .lv {
  flex: none;
  color: var(--warn);
}
.log-line.error .lv,
.log-line.critical .lv {
  color: var(--danger);
}
.log-line .msg {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
