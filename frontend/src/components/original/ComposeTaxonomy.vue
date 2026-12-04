<script setup>
/**
 * 原创区的「标签 + 分区」选择器（从 OriginalView 抽出，v44）。
 *
 * 抽出的直接原因：OriginalView 修完分区树 bug 后顶到 524 行，
 * 超过仓库的 500 行棘轮（tests/frontend_structure_test.py）。
 * 结构上它也确实是独立职责：两个 v-model（tags / partitions）+ 一份分区树。
 *
 * 约定：
 *   · tags 里放**标签名**；
 *   · partitions 里放分区**路径**（`知识管理/方法论`），后端按路径落树，
 *     只给叶子名会挂到根分区。
 *
 * v66（用户：「原创区，上次我给你的任务还是没完成」）：
 *   V62 定的口径是「归档建议只在**加工区/原创区**入库流程前起作用」，
 *   加工区有「✦ 生成建议」，原创区一直没有 —— 写完全新正文只能自己想标签。
 *   现在这里也加一个：搜正文 → 本地模型给候选 → 虚线 chip，点一下采纳。
 *   只出建议不落库，采纳与否完全由人决定。
 */
import { computed, inject, ref, watch } from 'vue'
import { notesApi } from '../../api/client'

const props = defineProps({
  tags: { type: Array, default: () => [] },
  partitions: { type: Array, default: () => [] },
  tree: { type: Array, default: () => [] },
  /** 生成建议要看正文和标题，由 OriginalView 传进来（本组件不持有稿子）。 */
  body: { type: String, default: '' },
  title: { type: String, default: '' },
  /** 自动建议总开关：关掉时按钮禁用、建议 chip 不显示。 */
  autoSuggest: { type: Boolean, default: false }
})
const emit = defineEmits(['update:tags', 'update:partitions', 'update:autoSuggest'])

const toast = inject('toast', null)
const suggesting = ref(false)
/** 建议来源，用来在按钮旁写一句「本地模型 / 关键词」，别让人以为走了外接。 */
const sugEngine = ref('')

const treeOpen = ref(false)
const expanded = ref({})
/** 生成结果只作未采纳候选，与加工区同款：本地 ref，不持久化。 */
const suggestedTags = ref([])
const suggestedParts = ref([])
const visibleSuggestedTags = computed(() =>
  props.autoSuggest ? suggestedTags.value.filter((t) => !props.tags.includes(t)) : []
)
const visibleSuggestedParts = computed(() =>
  props.autoSuggest ? suggestedParts.value.filter((p) => !props.partitions.includes(p)) : []
)

// 新稿（标题与正文都空）时清掉未采纳建议，避免跨稿残留
watch([() => props.title, () => props.body], ([title, body]) => {
  if (!String(title || '').trim() && !String(body || '').trim()) {
    suggestedTags.value = []
    suggestedParts.value = []
  }
})

// 关掉总开关后不再显示任何建议，重新勾选由自动队列重新生成
watch(
  () => props.autoSuggest,
  (on) => {
    if (!on) {
      suggestedTags.value = []
      suggestedParts.value = []
    }
  }
)

function toggleExpand(path) {
  expanded.value = { ...expanded.value, [path]: !expanded.value[path] }
}

/** 只显示祖先都展开了的节点；options 本身是摊平树，靠 depth/path 过滤。 */
const visibleOptions = computed(() =>
  options.value.filter((o) => {
    const parts = o.path.split('/')
    for (let i = 1; i < parts.length; i += 1) {
      if (!expanded.value[parts.slice(0, i).join('/')]) return false
    }
    return true
  })
)

function hasChildren(path) {
  return options.value.some((o) => o.path.startsWith(`${path}/`))
}

/** 分区树摊平成可选列表（带层级缩进），任意层级都能选到。 */
const options = computed(() => {
  const out = []
  const walk = (nodes, depth) => {
    for (const n of nodes || []) {
      if (!n?.path) continue
      out.push({ path: n.path, name: n.name || n.path, depth })
      walk(n.children, depth + 1)
    }
  }
  walk(props.tree, 0)
  return out
})

function addTag(event) {
  const value = String(event.target.value || '').trim()
  event.target.value = ''
  if (!value || props.tags.includes(value)) return
  emit('update:tags', [...props.tags, value])
}

function removeTag(name) {
  emit(
    'update:tags',
    props.tags.filter((t) => t !== name)
  )
}

function adoptTag(name) {
  if (!props.tags.includes(name)) emit('update:tags', [...props.tags, name])
}

function adoptPart(path) {
  if (!props.partitions.includes(path)) emit('update:partitions', [...props.partitions, path])
}

/**
 * 生成归档建议。
 *
 * 走 `POST /api/notes/archive-suggest`（不依赖素材 id）：只算不写，
 * 返回的标签/分区先放进虚线 chip，用户点哪个加哪个 —— 不自动塞进表单，
 * 否则「建议」就变成了「替你决定」。
 */
/** 把一次建议结果写成虚线 chip；自动队列与手动按钮共用。 */
function showSuggestion(r) {
  sugEngine.value = r.engine || ''
  suggestedTags.value = (r.tags || []).filter((t) => t && !props.tags.includes(t))
  suggestedParts.value = [...(r.partitions || []), ...(r.new_partitions || [])]
    .map((name) => resolvePath(name))
    .filter((p, i, arr) => p && arr.indexOf(p) === i && !props.partitions.includes(p))
  return suggestedTags.value.length + suggestedParts.value.length
}

async function generateSuggest(mode = 'keyword') {
  const body = String(props.body || '').trim()
  if (body.length < 40) {
    toast?.('正文太短，先写够 40 个字再生成建议', 'warn')
    return
  }
  if (mode === 'ai' && suggesting.value) return
  suggesting.value = true
  try {
    // v72d：默认 keyword 不走本地大模型，毫秒级；ai 是可选的深度建议
    const r = await notesApi.archiveSuggest(props.title || '', body, mode)
    if (!showSuggestion(r)) toast?.('没生成出新建议（可能都已经选上了）', 'warn')
    else if (mode === 'keyword') toast?.('已按正文关键词给出建议（秒出，不耗模型）')
  } catch (e) {
    toast?.('生成建议失败：' + (e.message || e), 'error')
  } finally {
    suggesting.value = false
  }
}

defineExpose({ showSuggestion })

/** 建议里给的是分区**名字**，要翻成树里的 path 才能勾中。 */
function resolvePath(name) {
  const want = String(name || '').trim()
  if (!want) return ''
  const hit = options.value.find((o) => o.path === want || o.name === want)
  // 树里没有（= 模型新建的分区）就原样返回名字，chip 照样能显示、能点。
  // 后端 notes.create 对未知路径会挂到根分区，不会报错。
  return hit ? hit.path : want
}

function togglePartition(path) {
  const hit = props.partitions.includes(path)
  emit(
    'update:partitions',
    hit ? props.partitions.filter((p) => p !== path) : [...props.partitions, path]
  )
}
</script>

<template>
  <div class="compose-taxonomy">
    <div class="ct-row ct-suggest-row">
      <span class="ct-row-label">建议</span>
      <div class="ct-row-chips">
        <input
          class="ct-auto"
          type="checkbox"
          :checked="autoSuggest"
          title="勾选后自动给当前稿/新入库笔记生成建议"
          @change="emit('update:autoSuggest', $event.target.checked)"
        />
        <!-- v72d：主按钮秒出（纯关键词，不调模型）；深度建议才用本机 ollama -->
        <button
          class="btn ghost sm ct-suggest"
          :disabled="suggesting || !autoSuggest"
          title="按正文关键词与已有标签/分区词表匹配，秒出，不调用大模型"
          @click="generateSuggest('keyword')"
        >
          {{ suggesting ? '匹配中…' : '✦ 生成建议' }}
        </button>
        <button
          class="btn ghost sm ct-deep"
          :disabled="suggesting || !autoSuggest"
          title="用本机 ollama 细读正文，1–3 分钟，不消耗外接 API 额度"
          @click="generateSuggest('ai')"
        >
          {{ suggesting ? '生成中…' : '深度建议（本地模型）' }}
        </button>
        <span
          v-if="sugEngine === 'keyword'"
          class="dim ct-engine"
          title="建议来自关键词与词表匹配（未调用大模型）"
          >关键词秒出</span
        >
      </div>
    </div>

    <div class="ct-row ct-tag-row">
      <span class="ct-row-label">标签</span>
      <div class="ct-row-chips">
        <span
          v-for="t in visibleSuggestedTags"
          :key="'sg-' + t"
          class="check-chip suggested"
          :title="`AI 建议：${t}（点击采纳）`"
          @click="adoptTag(t)"
          >✦ {{ t }}</span
        >
        <span
          v-for="t in tags"
          :key="t"
          class="check-chip checked"
          title="点击移除该标签"
          @click="removeTag(t)"
          >{{ t }} ✕</span
        >
        <input
          type="text"
          placeholder="＋ 标签（回车）"
          style="width: 150px"
          @keydown.enter.prevent="addTag"
        />
      </div>
    </div>

    <div class="ct-row ct-part-row">
      <span class="ct-row-label">分区</span>
      <div class="ct-row-chips">
        <button class="btn ghost sm" @click="treeOpen = !treeOpen">
          ▤ 分区树{{ tree.length ? `（${tree.length}）` : '' }} ▾
        </button>
        <span
          v-for="p in visibleSuggestedParts"
          :key="'sgp-' + p"
          class="check-chip suggested"
          :title="`AI 建议分区：${p}（点击采纳）`"
          @click="adoptPart(p)"
          >✦ {{ p.split('/').pop() }}</span
        >
        <span
          v-for="p in partitions"
          :key="p"
          class="check-chip checked"
          :title="p"
          @click="togglePartition(p)"
          >{{ p.split('/').pop() }} ✕</span
        >
        <span v-if="!tree.length" class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))"
          >还没有分区，到整合区图谱标题栏的「⚙ 管理归类与标签」新建</span
        >
        <div v-if="treeOpen" class="sb-tree-pop ct-pop">
          <div class="sb-tree-head">点名称采纳 / 取消</div>
          <div
            v-for="n in visibleOptions"
            :key="n.path"
            class="sb-tree-row"
            :style="{ paddingLeft: n.depth * 12 + 'px' }"
          >
            <button
              v-if="hasChildren(n.path)"
              class="tree-toggle sb-tree-toggle"
              @click="toggleExpand(n.path)"
            >
              {{ expanded[n.path] ? '▾' : '▸' }}
            </button>
            <span v-else class="sb-tree-caret"></span>
            <span
              class="sb-tree-label"
              :class="{ checked: partitions.includes(n.path) }"
              :title="n.path"
              @click="togglePartition(n.path)"
            >
              {{ partitions.includes(n.path) ? '☑' : '☐' }} {{ n.name }}
            </span>
            <span class="tree-count">{{ n.disk_count ?? n.count }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.compose-taxonomy {
  margin-top: 8px;
  position: relative;
  /* v72d：分类三行是尾随内容，绝不能被编辑器挤扁 */
  flex: none;
}
.ct-pop {
  position: absolute;
  top: calc(100% - 8px);
  left: 8px;
  z-index: 60;
  min-width: 320px;
  max-width: min(520px, 92vw);
}

/* v71ao：与加工区同款 —— 紧凑纯按钮 + 虚线建议 chip，点一下才采纳 */
.ct-suggest-row {
  margin-bottom: 6px;
}
.ct-auto {
  flex: none;
  cursor: pointer;
  accent-color: var(--accent);
}
.ct-suggest {
  flex: none;
  font-size: calc(11px * var(--fs-scale, 1));
  padding: 2px 8px;
}
.check-chip.suggested {
  border-style: dashed;
  opacity: 0.92;
}
.ct-engine {
  font-size: calc(11.5px * var(--fs-scale, 1));
  align-self: center;
}
</style>
