<script setup>
/**
 * 首页（v36 瘦身）：搜索卡（筛选面板抽到 SearchFilters）+ 图谱 + 文件树。
 */
import { ref, computed, onMounted, inject, watch } from 'vue'
import { useRouter } from 'vue-router'
import { searchApi, notesApi, workbenchApi, noteRoute } from '../api/client'
import GraphThreeTrees from '../components/GraphThreeTrees.vue'
import FileTreeFourLayers from '../components/FileTreeFourLayers.vue'
import GraphControls from '../components/graph/GraphControls.vue'
import VocabManagerModal from '../components/home/VocabManagerModal.vue'
import SearchResults from '../components/home/SearchResults.vue'
import { vaultVersion } from '../composables/useVaultRefresh'
import { useGraphView } from '../composables/useGraphView'
import { usePersisted } from '../composables/usePersisted'
import SearchFilters from '../components/home/SearchFilters.vue'

const toast = inject('toast')
const router = useRouter()

// ---------------- 搜索 ----------------
const query = ref('')
const results = ref([])
const total = ref(0)
/**
 * v70ab（用户 2026-11-25）：搜过没有 / 搜的是什么。
 *
 * 之前结果 0 条时整个 SearchResults 都不渲染，页面毫无反应 ——
 * 用户分不清"没搜到"和"点了没生效"。
 * 这两个值传给 SearchResults，让它能显示「没有找到「xxx」」。
 */
const searched = ref(false)
const lastQuery = ref('')
const elapsed = ref(0)
const searchMode = ref('')
const searching = ref(false)
/** v68：keyword=FTS 全文（快准）；smart=本地模型理解描述后召回（慢，按"意思"找） */
// v69f：记住上次选的模式（用户要求设置要跨重启保留）
const searchKind = usePersisted('home.searchKind', 'keyword', {
  validate: (v) => v === 'keyword' || v === 'smart'
})
const smartTerms = ref([])
const smartTopic = ref('')
const smartEngine = ref('')

/** 智能检索：描述 → 本地模型提炼检索词 → 多路召回。 */
async function doSmartSearch() {
  const q = query.value.trim()
  if (!q) {
    toast('请描述你要找的内容', 'warn')
    return
  }
  searching.value = true
  try {
    const data = await searchApi.smart(q, 12)
    results.value = (data.results || []).map((r) => ({
      note_path: r.note_path,
      title: r.title,
      snippet: r.excerpt || '',
      score: r.score,
      hits: r.hits || []
    }))
    total.value = data.total || 0
    elapsed.value = 0
    searched.value = true
    lastQuery.value = q
    searchMode.value = data.engine === 'local' ? '智能检索 · 本地模型' : '智能检索 · 关键词降级'
    smartTerms.value = data.terms || []
    smartTopic.value = data.topic || ''
    smartEngine.value = data.engine || ''
    if (data.error && data.engine !== 'local') {
      toast('本地模型不可用，已改用关键词召回', 'warn')
    }
  } catch (e) {
    toast('智能检索失败：' + (e.message || e), 'error')
  } finally {
    searching.value = false
  }
}

/** 统一入口：按当前二选一模式分派。 */
function runSearch() {
  if (searchKind.value === 'smart') return doSmartSearch()
  return doSearch()
}

// ---------------- 筛选（值在父级，交互在 SearchFilters）----------------
const selectedTags = ref([])
const selectedParts = ref([])
const includeInbox = ref(false)
const includeArchived = ref(false)
const showFilters = ref(false)

const activeFilterCount = computed(
  () =>
    selectedTags.value.length +
    selectedParts.value.length +
    (includeInbox.value ? 1 : 0) +
    (includeArchived.value ? 1 : 0)
)

async function doSearch() {
  if (!query.value.trim()) {
    toast('请输入关键词', 'warn')
    return
  }
  searching.value = true
  try {
    const data = await searchApi.query({
      query: query.value,
      tags: selectedTags.value,
      partitions: selectedParts.value,
      include_inbox: includeInbox.value,
      include_archived: includeArchived.value,
      limit: 20
    })
    results.value = data.results || []
    total.value = data.total || 0
    elapsed.value = data.elapsed_ms || 0
    searched.value = true
    lastQuery.value = query.value.trim()
    searchMode.value = data.search_mode || ''
  } catch (e) {
    toast('搜索失败：' + e.message, 'error')
  } finally {
    searching.value = false
  }
}

/** 打开阅读页。用路由跳转而不是 window.location.href——
 *  后者会整页重载，丢掉 SPA 状态（筛选/滚动位置全丢），还会重复拉一遍数据。 */
function openNote(path) {
  if (!path) return
  router.push(noteRoute(path))
}

// ---------------- 右侧文件树（v67：改成扫盘的四层树）----------------
/** v67：数据源换成扫盘（vault-tree），四层全可见。A 层素材没有图谱节点是数据决定的。 */
const vaultTree = ref([])
/** 当前聚焦的笔记路径（图谱与文件树共用；必须在 useGraphView 之前声明） */
const activeNotePath = ref('')

// ---------------- 图谱（v69d 抽到 composables/useGraphView.js）----------------
// 抽出原因：加完颜色组后面板参数变多，本文件顶破 500 行棘轮。
// 图谱只跟文件树通过 activeNotePath 交互，所以这里传一个 ref 进去即可。
const { graph, loadingGraph, graphView, graphPartitions, loadGraph } = useGraphView({
  activeNotePath,
  toast
})

/** 文件树单击：只高亮（图谱同步聚焦），不跳转。 */
function onTreeFocus(path) {
  activeNotePath.value = path
}
const showVocab = ref(false)
const treeRef = ref(null)
const threeTrees = ref(null) // 三层树实例（v71w，图谱数据由它自己拉）

async function loadNotes() {
  try {
    // 注意解包：后端返回 `{ tree: [...] }`，api.get 不会自动取里面的字段
    // （v67 第一版这里直接把对象塞进数组型 prop，结果树永远显示「库还是空的」）
    const res = await workbenchApi.vaultTree()
    const tree = Array.isArray(res) ? res : res?.tree
    vaultTree.value = Array.isArray(tree) ? tree : []
  } catch {
    /* 树加载失败不影响搜索/图谱 */
  }
}

/** 树里删除/移动/编辑之后：图谱和树都刷新（结构变了）。 */
async function reloadAfterTreeChange() {
  await Promise.all([loadGraph(), loadNotes()])
}

/** 首页直接删除笔记（二次确认） */
async function removeNote(r) {
  const name = r.title || r.note_path
  if (!confirm(`删除笔记「${name}」？文件会一并删掉，不可恢复。`)) return
  try {
    await notesApi.remove(r.note_path)
    results.value = (results.value || []).filter((x) => x.note_path !== r.note_path)
    total.value = Math.max(0, (total.value || 1) - 1)
    toast('已删除', 'success')
    // 删除后图谱与右侧文件树都要跟着变，否则留下一个点不开的幽灵条目
    await reloadAfterTreeChange()
  } catch (e) {
    toast('删除失败：' + (e.message || e), 'error')
  }
}

onMounted(async () => {
  loadNotes()
  await loadGraph()
  threeTrees.value?.load?.()
})

// v58：审阅通过 / 入库后自动刷新文件树与知识图谱（用户反馈「入库后首页看不到」）
watch(vaultVersion, async () => {
  await Promise.all([loadNotes(), loadGraph()])
  threeTrees.value?.load?.()
})
</script>

<template>
  <div class="home-page">
    <!-- ① 搜索（v35：今日回顾已删，搜索与图谱填满整屏） -->
    <div class="card home-search">
      <div class="row home-search-row">
        <input
          v-model="query"
          type="text"
          :placeholder="
            searchKind === 'smart'
              ? '描述你要找的内容，例如「上次看的那篇讲注意力的文章」'
              : '搜索整个知识库…（回车）'
          "
          style="flex: 1"
          @keydown.enter="runSearch"
        />
        <!--
          v68（用户要求）：「【搜索】按钮变为【搜索】【智能检索】的二选一」。
          做成连体分段控件（和采集区的识别策略同一形态），
          选中哪一项，右边那个按钮就执行哪种检索。
        -->
        <div class="search-kind">
          <button
            class="kind-btn"
            :class="{ on: searchKind === 'keyword' }"
            title="按关键词做全文检索：快、精确，命中词会高亮"
            :disabled="searching"
            @click="searchKind = 'keyword'"
          >
            搜索
          </button>
          <button
            class="kind-btn"
            :class="{ on: searchKind === 'smart' }"
            title="用一段描述找文件：本地模型理解意思后召回，耗时 20–60 秒"
            :disabled="searching"
            @click="searchKind = 'smart'"
          >
            智能检索
          </button>
        </div>
        <button class="btn primary" :disabled="searching" @click="runSearch">
          {{ searching ? (searchKind === 'smart' ? '理解中…' : '搜索中…') : '执行' }}
        </button>
        <button
          class="btn ghost sm"
          :class="{ primary: showFilters || activeFilterCount }"
          title="按归类 / 标签 / 范围筛选"
          @click="showFilters = !showFilters"
        >
          筛选<span v-if="activeFilterCount"> · {{ activeFilterCount }}</span>
        </button>
      </div>

      <!-- 智能检索的"它理解成了什么"，让用户能判断检索词提得对不对 -->
      <div v-if="searchKind === 'smart' && smartTerms.length" class="smart-terms">
        <span class="dim">理解为：</span>
        <span v-for="t in smartTerms" :key="t" class="smart-term">{{ t }}</span>
        <span v-if="smartTopic" class="dim">· 主题：{{ smartTopic }}</span>
      </div>

      <!-- 筛选面板（可折叠，不占默认视线） -->
      <SearchFilters
        v-if="showFilters"
        v-model:selected-tags="selectedTags"
        v-model:selected-parts="selectedParts"
        v-model:include-inbox="includeInbox"
        v-model:include-archived="includeArchived"
      />

      <div v-if="total" class="dim mono" style="font-size: calc(11.5px * var(--fs-scale, 1)); margin-top: 6px">
        {{ total }} 条 · {{ elapsed }}ms · {{ searchMode }}
      </div>
      <SearchResults
        :results="results"
        :smart="searchKind === 'smart'"
        :searched="searched"
        :keyword="lastQuery"
        @open="openNote"
        @remove="removeNote"
      />
    </div>

    <!-- ② 左：图谱 · 右：文件树（拖拽移动后图谱跟着变） -->
    <div class="home-main">
      <div class="card home-graph">
        <div class="card-title">
          <span>◈</span> 知识图谱
          <div class="spacer" style="flex: 1"></div>
          <!-- v72b：统计收进 tooltip 式折叠，标题栏只留两个操作按钮 -->
          <details class="graph-stats">
            <summary class="dim mono">统计 ▾</summary>
            <span class="dim mono">
              {{ graph.stats?.notes || 0 }} 笔记 · {{ graph.stats?.manuscripts || 0 }} 手稿 ·
              {{ graph.stats?.partitions || 0 }} 分区 · {{ graph.stats?.tags || 0 }} 标签
            </span>
          </details>
          <!-- v68：入口从「搜索筛选」移到这里（管的是知识组织，不是这次搜索怎么筛） -->
          <button class="btn ghost sm icon-only" title="管理分区与标签" @click="showVocab = true">
            ⚙
          </button>
          <button
            class="btn ghost sm icon-only"
            title="刷新图谱"
            :disabled="loadingGraph"
            @click="loadGraph"
          >
            {{ loadingGraph ? '◷' : '↻' }}
          </button>
        </div>
        <div class="graph-wrap">
          <!-- v71w：三层各成一棵树（A/B/C 切换，节点可改名/移动/连关系） -->
          <!-- v71z（用户 2026-12-01「节点无法双击进行操作」）：
             这里原来绑的是 `openGraphNode`，而它只做「图谱选中 + 右侧文件树高亮」，
             **不跳转**。所以双击发了事件、父组件也收到了，页面却纹丝不动 ——
             用户看到的就是"双击没反应"。双击的语义是打开这篇，必须走路由。 -->
          <GraphThreeTrees ref="threeTrees" :view="graphView" @open-note="openNote" />
          <!-- v68：Obsidian 式控制面板（搜索 / 颜色组 / 筛选 / 外观 / 力度 / 播放动画） -->
          <div class="graph-controls">
            <GraphControls v-model="graphView" :partitions="graphPartitions" />
          </div>
        </div>
        <!--
        v71z：原来这里有一条「已选中：xxx」的提示条。它读 `graphSel`，
        而 `graphSel` 只由 `openGraphNode` 赋值 —— 那个函数上一版就改成
        走路由了，于是这条永远不显示。删掉，别留一个"看起来是功能、
        其实是死代码"的东西。
      --></div>

      <!--
        v67：换成**四层目录树**（用户要求「知识库中的文件夹显示的是导入的 vault
        目录中的文件/文件夹，要包含 a/b/c/d 层」）。

        旧 FileTree 读的是 notesApi.list()（数据库索引，只有 B/C 层），
        A 层原素材与 D 层日志根本不在里面。新组件读 vault-tree（直接扫盘），
        四层全可见，并带双击编辑 / 删除确认（含引用清单）/ 移动确认。
      -->
      <FileTreeFourLayers
        ref="treeRef"
        class="home-tree"
        :tree="vaultTree"
        :active-path="activeNotePath"
        @focus="onTreeFocus"
        @open="openNote"
        @changed="reloadAfterTreeChange"
      />
    </div>
    <!-- v68：管理归类与标签（从搜索筛选面板迁来） -->
    <VocabManagerModal :open="showVocab" @close="showVocab = false" />
  </div>
</template>

<style scoped>
@import '../styles/graph-panel.css';
/* v35：首页去掉「今日回顾」后，搜索 + 图谱要**正好填满视口**，
   不留滚动条也不留空白（用户：剩下的格子正好填满窗口）。 */
.home-page {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
  min-height: 0;
}
.home-search {
  flex: 0 0 auto;
  margin-bottom: 0;
  /* 内容少时不出滚动；结果多时自己滚。
     v64：46% → 32%，把竖向空间让给「图谱 + 文件树」这一块。 */
  max-height: 32%;
  overflow-y: auto;
}
/* v68：搜索行的二选一分段控件（与采集区识别策略同形态：连体 + 选中整块高亮） */
.home-search-row {
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.search-kind {
  display: inline-flex;
  border: 1px solid var(--border);
  border-radius: var(--radius-md, 8px);
  overflow: hidden;
  flex: none;
  background: var(--bg-input);
}
.kind-btn {
  border: 0;
  border-right: 1px solid var(--border);
  background: transparent;
  color: var(--text-dim);
  font: inherit;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 6px 12px;
  cursor: pointer;
  transition:
    background 0.16s ease,
    color 0.16s ease;
}
.kind-btn:last-child {
  border-right: 0;
}
.kind-btn:hover:not(.on):not(:disabled) {
  background: var(--bg-elevated);
  color: var(--text);
}
.kind-btn.on {
  background: var(--accent);
  color: #fff;
  font-weight: 600;
}
.kind-btn:disabled {
  opacity: 0.6;
  cursor: default;
}

/* 智能检索：把"模型理解成了什么"摊开给用户看 */
.smart-terms {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 7px;
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.smart-term {
  border: 1px dashed var(--accent);
  color: var(--accent);
  border-radius: 999px;
  padding: 1px 8px;
  font-size: calc(11px * var(--fs-scale, 1));
}

.home-main {
  display: flex;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

/* v64：窄屏（<1200px）文件树再收一点，避免把图谱挤成一条 */
@media (max-width: 1200px) {
  .home-tree {
    width: 240px;
    min-width: 200px;
  }
}

/* 手机端（v69k）：搜索框独占一行（内联 flex:1 压得只剩 "搜索整个知…"）；
   图谱与文件树纵向堆叠（文件树 300px + flex:none，窄屏会把图谱挤没）。
   顺序要紧：必须在上面的 1200px 之后，同特异性时后者胜出。 */
@media (max-width: 720px) {
  .home-search-row input[type='text'] {
    flex: 1 1 100% !important;
    width: 100%;
    min-width: 0;
  }
  .home-search-row .search-kind {
    flex: 0 0 auto;
  }
  .home-main {
    flex-direction: column;
    gap: 8px;
  }
  .home-tree {
    width: 100%;
    min-width: 0;
    max-height: 34vh;
    overflow: auto;
  }
  /* v72c：图谱标题栏只留按钮，统计文字收进 ▾ 里，不再折成两行 */
  .graph-stats > span {
    font-size: calc(10.5px * var(--fs-scale, 1));
  }
  .home-graph > .card-title {
    gap: 6px;
  }
}

.home-tree {
  /* v64 重排：150px 太窄 —— 文件名只能露两三个字，加了「文件管理」按钮
     之后头部直接挤爆。改成 300px（窄屏 240px），图谱区仍然吃满剩余宽度。 */
  width: 300px;
  min-width: 240px;
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

/* v68：图谱 + 右侧控制面板（Obsidian 式） */
/* v72b：图谱统计默认收起，两个操作按钮原位不动 */
.graph-stats {
  position: relative;
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.graph-stats > summary {
  cursor: pointer;
  list-style: none;
}
.graph-stats > summary::-webkit-details-marker {
  display: none;
}
.graph-stats > span {
  position: absolute;
  right: 0;
  top: 100%;
  z-index: 20;
  white-space: nowrap;
  padding: 5px 8px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-panel);
}
.graph-wrap {
  position: relative;
  flex: 1;
  /* v72c：原来是 min-height:0，被 flex 压扁后内部 320px 画布溢出卡片，
     和标题栏、控制面板叠成多层。给父容器一个安全高度。 */
  min-height: 380px;
  display: flex;
}
.home-graph {
  flex: 1;
  min-height: 0;
  margin-bottom: 0;
  display: flex;
  flex-direction: column;
}
/* Graph3D 外面的容器（组件根节点）吃掉剩余高度 */
.home-graph :deep(.graph3d) {
  flex: 1;
  min-height: 0;
}
</style>
