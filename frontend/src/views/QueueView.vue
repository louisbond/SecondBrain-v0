<script setup>
/**
 * 队列页（2026-11-18 用户新增）。
 *
 * 入口：任务状态栏 hover 展开浮层 → 点「查看全部」或点某个文件。
 * 路由：/queue?stage=<分组 key>&item=<条目 id>
 *
 * 页面结构：
 *   · 顶部：该组的大标题 + 计数 + 「全部任务」出口
 *   · 中间：排队文件列表，每行**可点击展开详情**
 *
 * 与 /status（任务状态页）的分工：
 *   /status  = 全流水线视角（所有状态混在一起，按四态分组）
 *   /queue   = 单组视角（聚焦一个队列，详情可展开）
 */
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { workbenchApi, itemsApi } from '../api/client'
import { queueText, queueTitle } from '../utils/queueText'
import { pickBody } from '../composables/review/bodyText'

const route = useRoute()
const router = useRouter()

// v73：分组定义只能用 taskStages.js 那一份。本地曾有一份 7 组副本，
// 组名和组数都与任务条分家，同一条目两处显示不同名字，用户很困惑。
// 图标是纯展示属性，全局 STAGES 不带，留在这里的映射表。
import { STAGE_GROUPS as GROUPS } from '../composables/taskStages'
const ICONS = {
  idle: '◷',
  collecting: '⟳',
  todo: '✎',
  review: '✓',
  pending: '⊙',
  failed: '✕'
}

const items = ref([])
const expandedId = ref(null)
const detail = ref(null)
const loadingDetail = ref(false)
/** v71ab：body（md）可能是占位，text（raw_text）才是真正文；统一走有效性判断。 */
const pickedBody = computed(() => pickBody(detail.value))

/**
 * 详情读取失败的原因（v71）。
 *
 * 以前 catch 里只把 `detail` 置 null，于是"读失败"和"这条真的没有正文"
 * 在界面上**长得完全一样**：元信息照常显示「1734 字」（那是列表接口给的），
 * 正文却写「（没有正文）」。同一屏两个结论互相矛盾，用户只会觉得坏了。
 *
 * 现在分开表达：失败时元信息不显示字数，正文区说清是读取失败。
 */
const detailErr = ref('')

const stageKey = computed(() => String(route.query.stage || 'idle'))
const group = computed(() => GROUPS.find((g) => g.key === stageKey.value) || GROUPS[0])

const list = computed(() => {
  const key = group.value.key
  const set = new Set(group.value.states)
  // 批次 4：与任务栏**同一口径**。
  //
  // 以前按 `item.status` 分：排队等转写的条目状态是 `extracting`，
  // 于是它们全被算进「采集中」，「等待」那一组永远是空的 ——
  // 而任务栏的「等待」是按 `state=wait` 数的（2 条），
  // 用户从浮层点「查看全部」进来看到"这一组现在是空的"，直接对不上。
  let rows
  if (key === 'idle') {
    rows = items.value.filter((i) => i.state === 'wait')
  } else if (key === 'collecting') {
    rows = items.value.filter((i) => i.state === 'run' && set.has(i.status))
  } else {
    rows = items.value.filter((i) => set.has(i.status))
  }
  // 有排队位置的按位置升序（下一个在最上面），其余按 id 倒序。
  return rows.sort((a, b) => {
    const pa = Number(a.queue_position || 0) || 9999
    const pb = Number(b.queue_position || 0) || 9999
    return pa !== pb ? pa - pb : Number(b.id || 0) - Number(a.id || 0)
  })
})

async function load() {
  try {
    const d = await workbenchApi.status(200)
    items.value = d.items || []
  } catch {
    items.value = []
  }
}

/** 点一行 → 展开/收起详情。 */
async function toggle(it) {
  if (expandedId.value === it.id) {
    expandedId.value = null
    detail.value = null
    return
  }
  expandedId.value = it.id
  detailErr.value = ''
  loadingDetail.value = true
  try {
    detail.value = await itemsApi.content(it.id)
  } catch (e) {
    detail.value = null
    detailErr.value = String(e?.message || e || '读取失败').slice(0, 120)
  } finally {
    loadingDetail.value = false
  }
}

/** URL 带 item= → 进来就定位并展开那条。 */
function applyQueryItem() {
  const want = route.query.item ? Number(route.query.item) : null
  if (!want) return
  if (items.value.some((i) => i.id === want)) {
    expandedId.value = want
    loadDetail(want)
  }
}

async function loadDetail(id) {
  detailErr.value = ''
  loadingDetail.value = true
  try {
    detail.value = await itemsApi.content(id)
  } catch (e) {
    detail.value = null
    detailErr.value = String(e?.message || e || '读取失败').slice(0, 120)
  } finally {
    loadingDetail.value = false
  }
}

function pickStage(key) {
  router.push({ path: '/queue', query: { stage: key } })
}

onMounted(async () => {
  await load()
  applyQueryItem()
})

watch(stageKey, async () => {
  expandedId.value = null
  detail.value = null
  await load()
  applyQueryItem()
})
</script>

<template>
  <div class="queue-page">
    <div class="qp-head">
      <div class="qp-title">
        <span class="qp-icon">{{ ICONS[group.key] }}</span>
        <span>{{ group.label }}</span>
        <span class="badge">{{ list.length }} 条</span>
      </div>
      <div class="spacer" style="flex: 1"></div>
      <button class="btn ghost sm" @click="router.push('/status')">全部任务 →</button>
    </div>

    <!-- 七组切换：横向排，一眼看完所有队列 -->
    <div class="qp-groups">
      <button
        v-for="g in GROUPS"
        :key="g.key"
        class="qp-group"
        :class="{ on: g.key === stageKey }"
        @click="pickStage(g.key)"
      >
        {{ ICONS[g.key] }} {{ g.label }}
      </button>
    </div>

    <div class="qp-list">
      <div v-if="!list.length" class="dim" style="font-size: calc(12.5px * var(--fs-scale, 1)); padding: 20px 2px">
        「{{ group.label }}」这一组现在是空的
      </div>

      <div
        v-for="it in list"
        :key="it.id"
        class="qp-item"
        :class="{
          open: expandedId === it.id,
          failed: it.status === 'extract_failed' || it.status === 'ai_failed'
        }"
      >
        <button class="qp-row" @click="toggle(it)">
          <span class="qp-caret">{{ expandedId === it.id ? '▾' : '▸' }}</span>
          <span class="qp-name">{{ it.title || '（无标题）' }}</span>
          <span class="badge">{{ it.stage || it.status }}</span>
          <!-- 批次 4：排队位置 + 预计等待（谁先谁后一眼可见） -->
          <span
            v-if="queueText(it)"
            class="badge q"
            :class="{ head: Number(it.queue_position) === 1 }"
            :title="queueTitle(it)"
          >
            {{ queueText(it) }}
          </span>
          <span v-if="it.raw_length !== undefined && it.raw_length < 200" class="badge warn">
            薄
          </span>
          <div class="spacer" style="flex: 1"></div>
          <!-- 条目 id 加 `ID` 前缀：批次 4 的排队位置也用 `#N`，
               两个 `#2` 并排会被读成同一个东西。 -->
          <span class="dim mono" style="font-size: calc(10.5px * var(--fs-scale, 1))">ID {{ it.id }}</span>
        </button>

        <!-- 展开的详情 -->
        <div v-if="expandedId === it.id" class="qp-detail">
          <div v-if="loadingDetail" class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">加载中…</div>
          <template v-else>
            <div class="qp-meta">
              <span class="badge">{{ it.platform }}</span>
              <!--
                v71：正文没读到时**不给字数**。
                以前这里恒显示 `it.raw_length ?? 0 字`（来自列表接口），而正文区
                因为详情请求失败只显示「（没有正文）」—— 一屏两个矛盾结论。
                现在有正文才给字数；读取失败把原因说清楚。
              -->
              <span v-if="!detailErr && pickedBody" class="dim mono" style="font-size: calc(10.5px * var(--fs-scale, 1))">
                {{ pickedBody.length }} 字
              </span>
              <span v-if="detailErr" class="qp-error">正文读取失败：{{ detailErr }}</span>
              <span v-else-if="it.error_detail" class="qp-error">{{ it.error_detail }}</span>
            </div>
            <div v-if="it.source_url" class="qp-url" :title="it.source_url">
              {{ it.source_url }}
            </div>
            <pre v-if="!detailErr" class="qp-body">{{ pickedBody || '（没有正文）' }}</pre>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.queue-page {
  max-width: 1100px;
}
/* 排队位置徽标（批次 4）：比阶段徽标更淡，不跟「等待转写」抢注意力；
   队首用强调色 —— 用户最想知道「下一个是不是我」。 */
.badge.q {
  font-variant-numeric: tabular-nums;
  color: var(--text-muted);
}
.badge.q.head {
  color: var(--accent);
  border-color: var(--accent-border);
}
.qp-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.qp-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(15px * var(--fs-scale, 1));
  font-weight: 600;
}
.qp-icon {
  font-size: calc(14px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.qp-groups {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.qp-group {
  padding: 4px 11px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text-dim);
  font-size: calc(12px * var(--fs-scale, 1));
  cursor: pointer;
}
.qp-group:hover {
  color: var(--text);
}
.qp-group.on {
  color: var(--accent);
  border-color: var(--accent-border);
  background: var(--accent-soft);
  font-weight: 600;
}
.qp-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.qp-item {
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-panel);
  overflow: hidden;
}
.qp-item.failed {
  border-color: color-mix(in srgb, var(--danger) 40%, transparent);
}
.qp-item.open {
  border-color: var(--accent-border);
}
.qp-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 9px 12px;
  border: 0;
  background: transparent;
  color: var(--text);
  font-family: inherit;
  font-size: calc(12.5px * var(--fs-scale, 1));
  text-align: left;
  cursor: pointer;
}
.qp-row:hover {
  background: var(--bg-hover);
}
.qp-caret {
  color: var(--text-dim);
  font-size: calc(10px * var(--fs-scale, 1));
  flex: none;
}
.qp-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 420px;
}
.qp-item.failed .qp-name {
  color: var(--danger);
}
.qp-detail {
  padding: 0 12px 12px 30px;
  border-top: 1px dashed var(--line);
  padding-top: 10px;
}
.qp-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}
.qp-error {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--danger);
}
.qp-url {
  font-family: var(--mono);
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-bottom: 6px;
}
.qp-body {
  margin: 0;
  max-height: 300px;
  overflow: auto;
  padding: 9px 11px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--bg-input);
  color: var(--text);
  font-family: var(--mono);
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
