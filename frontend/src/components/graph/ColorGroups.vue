<script setup>
/**
 * 图谱「颜色组」面板（v69d），仿 Obsidian 的 Groups 分区。
 *
 * Obsidian 那块长这样：
 *   Groups
 *     [查询词输入框] [色块]  [×]
 *     [查询词输入框] [色块]  [×]
 *     + 新建颜色组
 *
 * 我们做两档，因为用户的库是「分区驱动」的（四层 + 分区树），
 * 手写一堆搜索词太重：
 *   ① 按分区上色：一键，列出库里实际存在的分区，点色块就换色。
 *      子分区自动继承父分区颜色（没有单独指定时）。
 *   ② 自定义组：手写「搜索词 + 颜色」，支持 `tag:标签名` 语法。
 *
 * 全部是纯前端显示参数，不落库（与 GraphControls 的取舍一致）。
 */
import { computed, ref } from 'vue'

import { GROUP_COLORS, UNCATEGORIZED_COLOR } from './palette'

const props = defineProps({
  modelValue: { type: Object, required: true },
  /** 库里实际存在的分区路径（来自 graph 节点），用于「按分区上色」 */
  partitions: { type: Array, default: () => [] }
})
const emit = defineEmits(['update:modelValue'])

const showAdd = ref(false)
const draftQ = ref('')
const draftColor = ref(GROUP_COLORS[0])
/** 当前展开色板的分区路径（''=都没展开）。一次只开一个，免得面板变长。 */
const openPart = ref('')
/** 当前展开色板的自定义组下标（-1=没展开）。 */
const openGroup = ref(-1)

function toggleOpen(p) {
  openPart.value = openPart.value === p ? '' : p
}

/** 当前自定义组列表 */
const groups = computed(() => props.modelValue.colorGroups || [])

/** 分区 → 颜色 映射（数组保持顺序，便于稳定渲染） */
const partColors = computed(() => props.modelValue.partitionColors || [])

function setKey(key, value) {
  emit('update:modelValue', { ...props.modelValue, [key]: value })
}

function colorOfPartition(path) {
  return partColors.value.find((p) => p.path === path)?.color || ''
}

function pickPartitionColor(path, color) {
  const list = partColors.value.filter((p) => p.path !== path)
  // 再点同一个颜色 = 取消（Obsidian 也是这个交互）
  if (colorOfPartition(path) !== color) list.push({ path, color })
  setKey('partitionColors', list)
}

function addGroup() {
  const q = draftQ.value.trim()
  if (!q) return
  setKey('colorGroups', [...groups.value, { q, color: draftColor.value }])
  draftQ.value = ''
  showAdd.value = false
}

function removeGroup(i) {
  setKey(
    'colorGroups',
    groups.value.filter((_, idx) => idx !== i)
  )
}

function setGroupColor(i, color) {
  setKey(
    'colorGroups',
    groups.value.map((g, idx) => (idx === i ? { ...g, color } : g))
  )
}
</script>

<template>
  <!-- ① 按分区上色 -->
  <div class="gc-sub">按分区</div>
  <div v-if="!partitions.length" class="gc-empty">库里还没有分区</div>
  <!--
    v69d 修版式：面板只有约 240px 宽，把 12 个色点平铺在每行会把
    分区名挤成**竖排单字**（截图实测「笔/记/方/法」竖着排，完全没法读）。
    改成 Obsidian 的做法：一行只显示「分区名 + 当前颜色」，
    点那个色点才展开色板。展开时也只占一行，不再抢名字的宽度。
  -->
  <div v-for="p in partitions" :key="p" class="gc-part">
    <button class="gc-part-name" :title="p" @click="toggleOpen(p)">
      <i class="gc-dot cur" :style="{ background: colorOfPartition(p) || 'transparent' }"></i>
      <span class="gc-nm">{{ p }}</span>
    </button>
    <div v-if="openPart === p" class="gc-palette">
      <button
        v-for="c in GROUP_COLORS"
        :key="c"
        class="gc-dot"
        :class="{ on: colorOfPartition(p) === c }"
        :style="{ background: c }"
        :title="colorOfPartition(p) === c ? '取消' : '用这个颜色'"
        @click="pickPartitionColor(p, c)"
      />
    </div>
  </div>
  <div v-if="partColors.length" class="gc-hint">
    未归类的笔记显示为
    <i class="gc-dot inline" :style="{ background: UNCATEGORIZED_COLOR }"></i>
  </div>

  <!-- ② 自定义组 -->
  <div class="gc-sub" style="margin-top: 10px">自定义组</div>
  <div v-for="(g, i) in groups" :key="i" class="gc-row">
    <input
      class="gc-q"
      :value="g.q"
      placeholder="搜索词，如 tag:重要"
      @change="
        setKey(
          'colorGroups',
          groups.map((x, idx) => (idx === i ? { ...x, q: $event.target.value } : x))
        )
      "
    />
    <button
      class="gc-dot cur"
      :style="{ background: g.color }"
      title="换颜色"
      @click="openGroup = openGroup === i ? -1 : i"
    />
    <button class="gc-x" title="删除这一组" @click="removeGroup(i)">×</button>
  </div>
  <div v-if="openGroup >= 0" class="gc-palette">
    <button
      v-for="c in GROUP_COLORS"
      :key="c"
      class="gc-dot"
      :class="{ on: groups[openGroup]?.color === c }"
      :style="{ background: c }"
      @click="setGroupColor(openGroup, c)"
    />
  </div>

  <button v-if="!showAdd" class="gc-add" @click="showAdd = true">＋ 新建颜色组</button>
  <div v-else class="gc-add-box">
    <input v-model="draftQ" class="gc-q" placeholder="搜索词，如 知识管理 或 tag:重要" />
    <div class="gc-palette">
      <button
        v-for="c in GROUP_COLORS"
        :key="c"
        class="gc-dot"
        :class="{ on: draftColor === c }"
        :style="{ background: c }"
        @click="draftColor = c"
      />
    </div>
    <div class="gc-acts">
      <button class="gc-mini" @click="showAdd = false">取消</button>
      <button class="gc-mini primary" :disabled="!draftQ.trim()" @click="addGroup">添加</button>
    </div>
  </div>
</template>

<style scoped>
.gc-sub {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  margin: 2px 0 5px;
}
.gc-empty {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  padding: 4px 0 6px;
}
.gc-part {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 1px 0;
  min-width: 0;
}
/* 分区行：色点 + 名字。名字必须能完整显示（曾经被挤成竖排单字）。 */
.gc-part-name {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: calc(11.5px * var(--fs-scale, 1));
  text-align: left;
  padding: 3px 4px;
  border-radius: 5px;
  cursor: pointer;
  min-width: 0;
}
.gc-part-name:hover {
  background: var(--bg-input);
}
.gc-nm {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 色板：展开后独占一行，横向排布，不抢名字宽度。 */
.gc-palette {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
  padding: 4px 4px 6px;
}
.gc-dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  border: 1px solid rgba(255, 255, 255, 0.18);
  padding: 0;
  cursor: pointer;
  opacity: 0.55;
  transition:
    transform 0.12s ease,
    opacity 0.12s ease;
  flex: 0 0 auto;
}
/* 分区行左侧的"当前颜色"指示点：未上色时只显示一个空心圈，表示"还没设" */
.gc-dot.cur {
  cursor: pointer;
  opacity: 1;
  border-color: rgba(255, 255, 255, 0.35);
  border-style: dashed;
}
.gc-dot:hover {
  opacity: 1;
  transform: scale(1.25);
}
.gc-dot.on {
  opacity: 1;
  box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.75);
  transform: scale(1.15);
}
.gc-dot.inline {
  display: inline-block;
  vertical-align: -1px;
  margin: 0 2px;
}
.gc-hint {
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  margin-top: 4px;
}
.gc-row,
.gc-add-box {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}
.gc-add-box {
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  margin-top: 6px;
}
.gc-q {
  flex: 1;
  min-width: 0;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 3px 6px;
  font: inherit;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text);
  outline: none;
}
.gc-q:focus {
  border-color: var(--accent);
}
.gc-x {
  border: 0;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(14px * var(--fs-scale, 1));
  line-height: 1;
  padding: 0 2px;
}
.gc-x:hover {
  color: var(--danger);
}
.gc-add {
  margin-top: 6px;
  width: 100%;
  text-align: left;
  border: 1px dashed var(--border);
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  font: inherit;
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 4px 8px;
  cursor: pointer;
}
.gc-add:hover {
  border-color: var(--accent);
  color: var(--accent);
}
.gc-acts {
  display: flex;
  gap: 6px;
  justify-content: flex-end;
}
.gc-mini {
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  border-radius: 6px;
  font: inherit;
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 3px 10px;
  cursor: pointer;
}
.gc-mini.primary {
  border-color: var(--accent);
  color: var(--accent);
}
.gc-mini:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
