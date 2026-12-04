<script setup>
/**
 * 搜索筛选面板（从 HomeView 抽出）：归类树 + 标签 + 范围 + 词表管理弹窗。
 *
 * 筛选值通过 v-model 与父级（搜索页）双向同步：
 * 父级持有四个值并在 doSearch 时读取；面板只负责交互。
 *
 * v0.13（2026-11-18）：用户要求「分区都改为归类」，并优化展开后的布局。
 *   · 文案：分区 → 归类（树、按钮、空态、管理弹窗标题全改）
 *   · 布局：原来两列（左树 260px / 右标签+范围），标签区跟范围挤在一起、
 *     没有分栏标题，展开后一屏看下来不知道哪块是什么。
 *     现在改成**三块卡片**：归类 / 标签 / 范围，各有标题与独立边框，
 *     顶部一行放「管理归类与标签」按钮与已选数量提示。
 */
import { ref, onMounted } from 'vue'
import { searchApi } from '../../api/client'
import { partitionsApi } from '../../api/taxonomy'

const selectedTags = defineModel('selectedTags', { type: Array, default: () => [] })
const selectedParts = defineModel('selectedParts', { type: Array, default: () => [] })
const includeInbox = defineModel('includeInbox', { type: Boolean, default: false })
const includeArchived = defineModel('includeArchived', { type: Boolean, default: false })

const tagList = ref([])
const partitionTree = ref([])
const expanded = ref({})
// 归类与标签管理（从设置页移到首页，搜索区就地管理）

async function loadVocab() {
  try {
    // 走 api client：裸 fetch 不带 x-sb-token，LAN 模式下这一块会静默空掉
    const [t, p] = await Promise.all([searchApi.vocabulary(), partitionsApi.list()])
    tagList.value = (t.tags || []).map((x) =>
      typeof x === 'string' ? { id: x, name: x, count: 0 } : x
    )
    partitionTree.value = p.tree || []
  } catch {
    /* 词表加载失败不阻塞搜索 */
  }
}

function toggleTag(name) {
  const i = selectedTags.value.indexOf(name)
  if (i >= 0) selectedTags.value.splice(i, 1)
  else selectedTags.value.push(name)
}

function togglePart(path) {
  const i = selectedParts.value.indexOf(path)
  if (i >= 0) selectedParts.value.splice(i, 1)
  else selectedParts.value.push(path)
}

function toggleExpand(path) {
  expanded.value[path] = !expanded.value[path]
}

function partChecked(path) {
  return selectedParts.value.includes(path)
}

function partCount(node) {
  // v71al：disk_count 已含子孙，不能再递归累加，否则翻倍
  return node.disk_count ?? node.count ?? 0
}

defineExpose({ reload: loadVocab })

onMounted(loadVocab)
</script>

<template>
  <div class="filter-panel">
    <!-- 顶栏：管理入口 + 已选数量（一眼知道筛了什么） -->
    <div class="filter-top">
      <span class="filter-title">筛选条件</span>
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">
        已选 {{ selectedParts.length + selectedTags.length }} 项
      </span>
      <div class="spacer" style="flex: 1"></div>
      <!-- v68：入口已按用户要求移到「知识图谱」标题栏（那边管的是知识组织） -->
    </div>

    <div class="filter-grid">
      <!-- ① 归类树 -->
      <div class="filter-col">
        <div class="filter-label">归类</div>
        <div class="tree">
          <div v-for="node in partitionTree" :key="node.id" class="tree-node">
            <div class="tree-row">
              <button class="tree-toggle" @click="toggleExpand(node.path)">
                {{ expanded[node.path] ? '▾' : '▸' }}
              </button>
              <span
                class="tree-label"
                :class="{ checked: partChecked(node.path) }"
                @click="togglePart(node.path)"
                >{{ node.name }}</span
              >
              <span class="dim mono" style="margin-left: auto; font-size: calc(11px * var(--fs-scale, 1))">
                {{ partCount(node) }}
              </span>
            </div>
            <div v-if="expanded[node.path]" class="tree-children">
              <div
                v-for="child in node.children"
                :key="child.id"
                class="tree-row"
                style="padding-left: 16px"
              >
                <span
                  class="tree-label"
                  :class="{ checked: partChecked(child.path) }"
                  @click="togglePart(child.path)"
                  >{{ child.name }}</span
                >
                <span class="dim mono" style="margin-left: auto; font-size: calc(11px * var(--fs-scale, 1))">
                  {{ partCount(child) }}
                </span>
              </div>
            </div>
          </div>
        </div>
        <div v-if="!partitionTree.length" class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">还没有归类</div>
      </div>

      <!-- ② 标签 -->
      <div class="filter-col">
        <div class="filter-label">标签</div>
        <div class="row wrap tag-cloud">
          <span
            v-for="t in tagList"
            :key="t.id"
            class="check-chip"
            :class="{ checked: selectedTags.includes(t.name) }"
            @click="toggleTag(t.name)"
          >
            <span>{{ selectedTags.includes(t.name) ? '☑' : '☐' }}</span> {{ t.name }}
            <span class="dim mono">{{ t.count }}</span>
          </span>
          <span v-if="!tagList.length" class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))"> 还没有标签 </span>
        </div>
      </div>

      <!-- ③ 范围 -->
      <div class="filter-col filter-col--narrow">
        <div class="filter-label">范围</div>
        <label class="check-row"> <input v-model="includeInbox" type="checkbox" /> 含收件箱 </label>
        <label class="check-row">
          <input v-model="includeArchived" type="checkbox" /> 含归档
        </label>
      </div>
    </div>
  </div>
</template>

<style scoped>
.vocab-mask {
  position: fixed;
  inset: 0;
  z-index: 80;
  background: rgb(0 0 0 / 55%);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px;
}

.vocab-modal {
  width: min(920px, 92vw);
  max-height: 84vh;
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-lg);
  border: 1px solid var(--line, #33353d);
  background: var(--bg-panel, #1b1c22);
  padding: 16px 18px;
  box-shadow: 0 16px 50px rgb(0 0 0 / 55%);
}

.vocab-body {
  overflow: auto;
  min-height: 0;
}

/* 面板外框：不再是一个大网格，而是「顶栏 + 三块分栏」 */
.filter-panel {
  margin-top: 10px;
  padding: 10px 12px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-soft, rgba(255, 255, 255, 0.02));
}

/* 顶栏：标题 + 已选数 + 管理按钮 */
.filter-top {
  display: flex;
  align-items: center;
  gap: 9px;
  padding-bottom: 9px;
  margin-bottom: 10px;
  border-bottom: 1px dashed var(--line);
}
.filter-title {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}

/* 三块分栏：归类 / 标签 / 范围 */
.filter-grid {
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr) 140px;
  gap: 10px;
  align-items: start;
}
@media (max-width: 900px) {
  .filter-grid {
    grid-template-columns: 1fr;
  }
}

/* 每块独立成小卡，一眼分得清哪块是什么 */
.filter-col {
  padding: 9px 11px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--bg-elevated, #22242b);
  min-width: 0;
}
.filter-col--narrow {
  min-width: 0;
}

.filter-label {
  font-size: calc(11.5px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text-muted);
  margin-bottom: 7px;
}

/* 标签云：最多占三行，超了可滚 */
.tag-cloud {
  max-height: 96px;
  overflow-y: auto;
  align-content: flex-start;
}

/* 范围：竖排两个勾选项 */
.check-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim);
  cursor: pointer;
  white-space: nowrap;
  padding: 2px 0;
}
.check-row input {
  margin: 0;
  accent-color: var(--accent);
}

.tree-node {
  margin: 1px 0;
}
.tree-row {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 2px 4px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.tree-row:hover {
  background: var(--accent-soft);
}
.tree-toggle {
  width: 14px;
  border: none;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  padding: 0;
  font-size: calc(10px * var(--fs-scale, 1));
}
.tree-label {
  font-size: calc(12px * var(--fs-scale, 1));
}
.tree-label.checked {
  color: var(--accent);
  font-weight: 600;
}
.tree-children {
  border-left: 1px solid var(--line);
  margin-left: 7px;
}
</style>
