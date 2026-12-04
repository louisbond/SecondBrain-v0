<script setup>
/**
 * 知识图谱的三层树（v71w，2026-11-30）。
 *
 * ## 用户原话
 *
 * 「b层文件分区不了，知识图谱中的节点要能点击进行操作删改移动操作。
 *  a/b/c 层要分成三棵树状图，三棵树上的节点可以各自有自己的关系，
 *  就像【全知识】app 中人物/事件关系图一样」。
 *
 * ## 为什么单独成组件
 *
 * `HomeView.vue` 已经 505 行（仓库 500 行棘轮），塞不下这套逻辑。
 * 而且这块有自己完整的状态（三棵树、选中节点、操作弹层），
 * 独立出来比挂在首页更清楚。
 *
 * ## 与 Graph3D 的关系
 *
 * 复用现有的 `Graph3D`（自研 canvas 力导向渲染），本组件只负责：
 *   · A/B/C 层切换（本地切，不发请求 —— 三棵树一次拿全）
 *   · 节点选中后弹出操作面板（改名 / 移动 / 连关系 / 删除）
 *
 * 渲染与布局仍归 Graph3D，避免再造一套画布。
 */
import { computed, ref, watch } from 'vue'
import Graph3D from './Graph3D.vue'
import { workbenchApi } from '../api/client'

const props = defineProps({
  /** 图层可见性等渲染参数，原样透传给 Graph3D */
  view: { type: Object, default: () => ({}) }
})

const emit = defineEmits(['open-note'])

const TREE_TABS = [
  { key: 'inbox', label: 'A 层', hint: '原素材（01_Inbox）' },
  { key: 'processed', label: 'B 层', hint: '提炼稿（02_Processed）' },
  { key: 'note', label: 'C 层', hint: '原创（03_Notes）' }
]

const active = ref('inbox')
const trees = ref({})
const loading = ref(false)
const err = ref('')
/** 选中的节点（点击图上的点） */
const picked = ref(null)
/** 操作面板是否展开 */
const panel = ref(false)
const busy = ref(false)

const current = computed(() => trees.value[active.value] || { nodes: [], edges: [] })
const nodes = computed(() => current.value.nodes || [])
const edges = computed(() => current.value.edges || [])
const counts = computed(() =>
  Object.fromEntries(TREE_TABS.map((t) => [t.key, (trees.value[t.key]?.nodes || []).length]))
)

async function load() {
  loading.value = true
  err.value = ''
  try {
    const d = await workbenchApi.graphThreeTrees(400)
    trees.value = d.trees || {}
  } catch (e) {
    err.value = String(e.message || e).slice(0, 100)
    trees.value = {}
  } finally {
    loading.value = false
  }
}

/** 点图上的节点：选中并展开操作面板 */
function onSelect(n) {
  if (!n) {
    picked.value = null
    panel.value = false
    return
  }
  picked.value = n
  panel.value = true
}

/** 点节点名 → 打开笔记（沿用首页原来的行为） */
function openNote(n) {
  if (n?.path) emit('open-note', n.path)
}

/** 双击图上的节点 → 打开笔记（v71z，用户要求"双击能操作")。 */
function onOpen(n) {
  if (n?.kind === 'note') openNote(n)
}

// ---- 改名 ----
const renameOpen = ref(false)
const renameValue = ref('')
function startRename() {
  if (!picked.value?.path) return
  renameValue.value = picked.value.label || ''
  renameOpen.value = true
}
async function doRename() {
  const v = renameValue.value.trim()
  if (!v || !picked.value?.path) return
  busy.value = true
  try {
    await workbenchApi.graphRename(picked.value.path, v)
    renameOpen.value = false
    await load()
    picked.value = null
    panel.value = false
  } catch (e) {
    err.value = '改名失败：' + String(e.message || e).slice(0, 80)
  } finally {
    busy.value = false
  }
}

// ---- 移动（换层）----
const MOVE_TARGETS = [
  { dir: '01_Inbox', label: 'A 层 · 原素材' },
  { dir: '02_Processed', label: 'B 层 · 提炼稿' },
  { dir: '03_Notes', label: 'C 层 · 原创' }
]
async function doMove(dir) {
  if (!picked.value?.path) return
  busy.value = true
  try {
    await workbenchApi.graphMove(picked.value.path, dir)
    await load()
    picked.value = null
    panel.value = false
  } catch (e) {
    err.value = '移动失败：' + String(e.message || e).slice(0, 80)
  } finally {
    busy.value = false
  }
}

// ---- 连关系 ----
const linkTarget = ref('')
const linkLabel = ref('')
const linkable = computed(() =>
  nodes.value.filter((n) => n.kind === 'note' && n.path !== picked.value?.path)
)
async function doLink() {
  if (!picked.value?.path || !linkTarget.value) return
  busy.value = true
  try {
    await workbenchApi.graphAddEdge(picked.value.path, linkTarget.value, linkLabel.value)
    linkTarget.value = ''
    linkLabel.value = ''
    await load()
  } catch (e) {
    err.value = '连关系失败：' + String(e.message || e).slice(0, 80)
  } finally {
    busy.value = false
  }
}

/** 该节点已连出的手动关系（用于删除） */
const myManualEdges = computed(() => {
  const p = picked.value?.path
  if (!p) return []
  return edges.value.filter(
    (e) => e.manual && (edgePath(e.source) === p || edgePath(e.target) === p)
  )
})
function edgePath(id) {
  const n = nodes.value.find((x) => x.id === id)
  return n?.path || ''
}
async function dropEdge(e) {
  busy.value = true
  try {
    await workbenchApi.graphRemoveEdge(edgePath(e.source), edgePath(e.target))
    await load()
  } catch (err2) {
    err.value = '删除关系失败：' + String(err2.message || err2).slice(0, 80)
  } finally {
    busy.value = false
  }
}

watch(active, () => {
  picked.value = null
  panel.value = false
})

defineExpose({ load })
</script>

<template>
  <div class="gt">
    <!-- 层切换：三个 tab，带各自的节点数 -->
    <div class="gt-tabs">
      <button
        v-for="t in TREE_TABS"
        :key="t.key"
        class="gt-tab"
        :class="{ on: active === t.key }"
        :title="t.hint"
        @click="active = t.key"
      >
        {{ t.label }}
        <span class="gt-count">{{ counts[t.key] ?? 0 }}</span>
      </button>
      <div class="spacer"></div>
      <span v-if="loading" class="dim" style="font-size: calc(11px * var(--fs-scale, 1))">加载中…</span>
      <button v-else class="btn ghost sm" @click="load">刷新</button>
    </div>

    <div v-if="err" class="gt-err">⚠ {{ err }}</div>

    <!-- 图本体 -->
    <div class="gt-canvas">
      <Graph3D
        :nodes="nodes"
        :edges="edges"
        :view="props.view"
        :height="0"
        @select="onSelect"
        @open="onOpen"
      />
      <div v-if="!loading && !nodes.length" class="gt-empty">
        这棵树还是空的 —— {{ TREE_TABS.find((t) => t.key === active)?.hint }}
      </div>

      <!--
        节点操作面板（v71z 改成浮层）。

        用户 2026-12-01：「知识图谱中的节点无法双击进行操作」。
        上一版把面板写成画布下面的**普通流式元素**，而画布本身已经吃满
        卡片高度 → 面板被挤到卡片外，父级 overflow 一裁就看不见。
        表现为"点节点毫无反应"，其实面板渲染了、只是不在可视区里。

        现在浮在画布右侧，不参与布局：点谁弹谁，永远可见，也不会
        因为展开/收起把画布高度挤变。
      -->
      <div v-if="panel && picked" class="gt-panel">
        <div class="gt-panel-head">
          <span class="gt-panel-title" :title="picked.label">{{ picked.label }}</span>
          <button class="gt-x" @click="panel = false">✕</button>
        </div>

        <div class="gt-actions">
          <button v-if="picked.kind === 'note'" class="btn ghost sm" @click="openNote(picked)">
            打开笔记
          </button>
          <button v-if="picked.kind === 'note'" class="btn ghost sm" @click="startRename">
            改名
          </button>
        </div>

        <div v-if="picked.kind === 'note'" class="gt-block">
          <div class="gt-label">移动到</div>
          <div class="gt-row">
            <button
              v-for="m in MOVE_TARGETS"
              :key="m.dir"
              class="btn ghost sm"
              :disabled="busy"
              @click="doMove(m.dir)"
            >
              {{ m.label }}
            </button>
          </div>
        </div>

        <div v-if="picked.kind === 'note'" class="gt-block">
          <div class="gt-label">连一条关系</div>
          <div class="gt-row">
            <select v-model="linkTarget" class="gt-input">
              <option value="">选另一端…</option>
              <option v-for="n in linkable" :key="n.id" :value="n.path">
                {{ n.label }}
              </option>
            </select>
            <input
              v-model="linkLabel"
              class="gt-input"
              placeholder="关系名（可空，如：导致 / 反驳）"
            />
            <button class="btn sm" :disabled="!linkTarget || busy" @click="doLink">连接</button>
          </div>
        </div>

        <div v-if="myManualEdges.length" class="gt-block">
          <div class="gt-label">已连的关系</div>
          <div v-for="(e, i) in myManualEdges" :key="i" class="gt-edge">
            <span class="gt-edge-t">{{ e.label || '（未命名）' }}</span>
            <button class="gt-x" :disabled="busy" @click="dropEdge(e)">✕</button>
          </div>
        </div>

        <!-- 改名弹层 -->
        <div v-if="renameOpen" class="gt-block">
          <div class="gt-label">新名字</div>
          <div class="gt-row">
            <input v-model="renameValue" class="gt-input" @keyup.enter="doRename" />
            <button class="btn sm" :disabled="busy" @click="doRename">确定</button>
          </div>
          <div class="gt-hint">会同时改文件名与 title —— 双链靠文件名解析。</div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped src="../styles/graph-three-trees.css"></style>
