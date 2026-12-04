<script setup>
/**
 * 四层目录树（v67）。
 *
 * 用户原话：「首页，知识库中的文件夹显示的是导入的 vault 目录中的文件/文件夹，
 * 要包含 a/b/c/d 层，要有删改的功能（增查分别已实现），对于改，知识库目前
 * 打开不了文件，复用代码做一个编辑窗口，双击文件名即可打开编辑；对于删除，
 * 要弹窗确认（如有与其他文件的关联也要在弹窗中说明）；对于移动，移动也要
 * 弹窗确认（确认后对于有位置关联的文件，自动更新相对位置）」
 *
 * 与旧的 `FileTree` 的区别（**为什么另起一个组件**）：
 *   · 旧的数据源是 `notesApi.list()`（数据库索引，只有 B/C 层），
 *     结构是「根 + 一级目录 + md」，A 层原素材和 D 层日志根本不在里面；
 *   · 这里的数据源是 `workbenchApi.vaultTree()`（直接扫盘），
 *     真实反映 vault 目录，A/B/C/D 四层全都看得到；
 *   · 还多了删/改/移动与双击编辑。
 * 硬塞进旧组件会把它改成"两种模式"，那种组件没人敢动。
 *
 * 四个动作的交互统一成「先确认、再执行」：
 *   双击文件 → 打开编辑弹窗（阅读 + 就地改正文/标题 → 保存）
 *   删除     → 弹窗列出被谁引用，确认才删
 *   移动     → 弹窗选目标目录，确认后自动改正引用该文件的相对位置
 */

import { computed, inject, ref } from 'vue'
import { notesApi } from '../api/client'
import { askConfirm } from '../composables/useConfirm'
import { useTreeSelection } from '../composables/useTreeSelection'
import { useFolderTree } from '../composables/useFolderTree'
import { useRouter } from 'vue-router'
const router = useRouter()
import TreeDialogs from './filetree/TreeDialogs.vue'
import FileTreeNode from './filetree/FileTreeNode.vue'
import TreeMultiBar from './filetree/TreeMultiBar.vue'
import FolderDialogs from './filetree/FolderDialogs.vue'

const props = defineProps({
  /** vault-tree 的原始树（目录 → 子目录 / .md） */
  tree: { type: Array, default: () => [] },
  /** 高亮的笔记路径（与图谱联动） */
  activePath: { type: String, default: '' }
})
const emit = defineEmits(['open', 'focus', 'changed'])

const toast = inject('toast', () => {})

/** 四层 → 展示名与配色（顺序即展示顺序）。 */
const LAYERS = [
  { key: '01_Inbox', label: 'A 层 · 原素材', cls: 'a' },
  { key: '02_Processed', label: 'B 层 · 提炼', cls: 'b' },
  { key: '03_Notes', label: 'C 层 · 原创', cls: 'c' },
  { key: '_reports', label: 'D 层 · 日志报表', cls: 'd' },
  { key: '99_Archive', label: '归档', cls: 'x' },
  { key: 'assets', label: '附件', cls: 'x' }
]

/** 折叠状态（按目录路径）。默认全展开 —— 用户是来"看库里有什么"的。 */
const collapsed = ref({})

function toggle(path) {
  collapsed.value = { ...collapsed.value, [path]: !collapsed.value[path] }
}

/** 目录排序：四层按 LAYERS 顺序在前，其它（自定义分区）按名称。 */
function layerRank(name) {
  const i = LAYERS.findIndex((l) => l.key === name)
  return i === -1 ? 99 : i
}

const roots = computed(() => {
  const list = (props.tree || []).filter((n) => n.kind === 'dir')
  // 根节点要挂上「A 层 · 原素材」这种展示名与配色（递归组件读 node.label/node.cls）。
  // 不挂的话树上显示的是 01_Inbox / 02_Processed 这种内部目录名，
  // 用户看不出"这是第几层"——而这正是本轮要表达的（A/B/C/D 四层）。
  const mapped = list.map((n) => {
    const lv = LAYERS.find((l) => l.key === n.name)
    return lv ? { ...n, label: lv.label, cls: lv.cls } : n
  })
  return mapped.sort((a, b) => {
    const ra = layerRank(a.name)
    const rb = layerRank(b.name)
    if (ra !== rb) return ra - rb
    return String(a.name).localeCompare(String(b.name), 'zh')
  })
})

/**
 * 双击文件 → 在**居中阅读页**打开（v68 用户要求）。
 *
 * 用户原话：「点开文件实际会有两个窗口……知识库中的小窗口影响了居中的大窗口
 * 的显示，去掉小窗口」。
 *
 * 以前这里会弹一个 820px 的编辑窗（TreeDialogs 的 editor），而阅读页本身
 * 也是一个大窗口 —— 两个叠在一起，小窗压在大窗上，看起来像界面坏了。
 *
 * 现在：双击**只发 `open` 事件**，由父组件（HomeView）路由跳转到
 * `/note/<path>` —— 那一页有完整的编辑器（带保存、插入文件、双链），
 * 是唯一的编辑入口。侧栏不再有自己的编辑窗。
 *
 * 删除/移动的确认弹窗保留：它们是"一次性确认"，不会与阅读页同时存在。
 */
function openFile(path) {
  emit('open', path)
}

// ---------------- 多选（v71aa，用户 2026-12-01）----------------
/**
 * 用户原话：「a 删除完了，关联的 b/c 没变化。该部分还得加上多选模块」。
 *
 * 逻辑在 `composables/useTreeSelection.js`（本文件在结构红线额度内，
 * 详情见那个文件的注释）。这里只把依赖注入进去：
 *   · `remove`  —— 走 `notesApi.remove`（默认 cascade），删 A 层会连带 B/C
 *   · `onChanged` —— 删完让父组件刷新树与图谱
 */
const {
  multiMode,
  checked,
  busy: batchBusy,
  allFiles,
  count: checkedCount,
  allChecked,
  toggle: toggleCheck,
  selectAll: toggleAll,
  setMode: setMultiMode,
  removeChecked
} = useTreeSelection({
  tree: computed(() => props.tree || []),
  remove: (path) => notesApi.remove(path),
  toast,
  onChanged: () => emit('changed'),
  confirm: askConfirm
})

// ---------------- 删除（先查引用）----------------
const delDialog = ref({ open: false, path: '', refs: [], loading: false, busy: false })

async function askDelete(path) {
  delDialog.value = { open: true, path, refs: [], loading: true, busy: false }
  try {
    // 复用反链接口：谁在 [[引用]] 这篇
    const r = await notesApi.backlinks(path, 50)
    delDialog.value.refs = r.backlinks || []
  } catch {
    delDialog.value.refs = []
  } finally {
    delDialog.value.loading = false
  }
}

async function doDelete() {
  if (delDialog.value.busy) return
  delDialog.value.busy = true
  try {
    await notesApi.remove(delDialog.value.path)
    toast('已删除', 'success')
    delDialog.value.open = false
    emit('changed')
  } catch (e) {
    toast(`删除失败：${e.detail || e.message || e}`, 'error')
  } finally {
    delDialog.value.busy = false
  }
}

// ---------------- 移动（自动修引用）----------------
const moveDialog = ref({
  open: false,
  path: '',
  toDir: '',
  refs: [],
  loading: false,
  busy: false
})

/** 所有可选的目录（只列四层与自定义分区，不含 assets 这种附件目录）。 */
const dirOptions = computed(() => {
  const out = []
  for (const r of roots.value) {
    if (r.name === 'assets') continue
    out.push({ label: r.name, value: r.name })
    for (const c of r.children || []) {
      if (c.kind === 'dir') out.push({ label: `  ${r.name} / ${c.name}`, value: c.path })
    }
  }
  return out
})

async function askMove(path) {
  const parts = String(path).split('/')
  const curDir = parts.slice(0, -1).join('/')
  moveDialog.value = {
    open: true,
    path,
    toDir: curDir,
    refs: [],
    loading: true,
    busy: false
  }
  try {
    const r = await notesApi.backlinks(path, 50)
    moveDialog.value.refs = r.backlinks || []
  } catch {
    moveDialog.value.refs = []
  } finally {
    moveDialog.value.loading = false
  }
}

async function doMove() {
  const d = moveDialog.value
  if (d.busy || !d.toDir) return
  d.busy = true
  try {
    const r = await notesApi.move(d.path, d.toDir)
    toast(r.moved ? '已移动' : '位置没变', r.moved ? 'success' : 'info')
    d.open = false
    emit('changed')
  } catch (e) {
    toast(`移动失败：${e.detail || e.message || e}`, 'error')
  } finally {
    d.busy = false
  }
}

// 子组件弹窗的 v-model 回写（ref 必须写 .value，不能直接赋值）
function setDel(v) {
  delDialog.value = v
}
function setMove(v) {
  moveDialog.value = v
}

// ---------------- 文件夹 CRUD（v71ac）----------------
/**
 * 分区=文件夹。所有目录写操作走 foldersApi（磁盘 + 分区表 + frontmatter 同步），
 * 不直接调 partitionsApi —— 那条路只改数据库，会造成树和库分裂。
 */
const {
  selectedDir,
  busy: folderBusy,
  dialog: folderDialog,
  dirsOf,
  select: selectDir,
  open: openFolderDialog,
  close: closeFolderDialog,
  createFolder,
  renameFolder,
  moveFolder,
  deleteFolder
} = useFolderTree({
  toast,
  confirm: askConfirm,
  onChanged: () => emit('changed')
})

function onFolderField(key, value) {
  folderDialog.value = { ...folderDialog.value, [key]: value }
  // 新建时改父目录，默认名跟着变（用户可直接改）
  if (key === 'parent' && folderDialog.value.kind === 'create') {
    folderDialog.value.parent = value
  }
}
</script>

<template>
  <div class="card ft4">
    <div class="card-title">
      <span>▤</span> 知识库
      <div class="spacer" style="flex: 1"></div>
      <button
        class="btn ghost xs"
        title="新建或导入文件夹（导入一律放 C 层）"
        :disabled="folderBusy"
        @click="openFolderDialog('create')"
      >
        ＋ 文件夹
      </button>
      <!-- v73：/files 页原来只能从隐藏 chip 偶然进入 —— 给常驻入口 -->
      <button
        class="btn ghost xs"
        title="按层批量管理文件（改名 / 移动 / 删除）"
        @click="router.push('/files')"
      >
        文件管理 ↗
      </button>
      <span class="dim" style="font-size: calc(11px * var(--fs-scale, 1))">A / B / C / D 四层</span>
    </div>

    <!--
      v71aa：多选工具栏（用户要求「该部分还得加上多选模块」）。
      组件在 filetree/TreeMultiBar.vue（目录有结构红线额度）。
    -->
    <TreeMultiBar
      :multi-mode="multiMode"
      :all-checked="allChecked"
      :checked-count="checkedCount"
      :total-files="allFiles.length"
      :busy="batchBusy"
      @toggle-mode="setMultiMode"
      @toggle-all="toggleAll"
      @remove="removeChecked"
    />

    <div class="ft4-body">
      <div v-if="!roots.length" class="dim ft4-empty">库还是空的</div>

      <!-- 节点渲染走递归组件（filetree/FileTreeNode.vue） -->
      <FileTreeNode
        v-for="root in roots"
        :key="root.path"
        :node="root"
        :depth="0"
        :collapsed="collapsed"
        :active-path="activePath"
        :multi-mode="multiMode"
        :checked="checked"
        :selected-dir="selectedDir"
        @toggle="toggle"
        @focus="(p) => emit('focus', p)"
        @edit="openFile"
        @move="askMove"
        @del="askDelete"
        @check="toggleCheck"
        @select="selectDir"
        @folder-create="(n) => openFolderDialog('create', n)"
        @folder-rename="(n) => openFolderDialog('rename', n)"
        @folder-move="(n) => openFolderDialog('move', n)"
        @folder-delete="(n) => openFolderDialog('delete', n)"
      />
    </div>

    <!--
      v68：只保留**删除 / 移动**两个确认弹窗（它们是一次性确认，不与阅读页共存）。
      「编辑」弹窗已按用户要求去掉 —— 双击文件名直接进居中的阅读页编辑。
    -->
    <TreeDialogs
      editor-disabled
      :del="delDialog"
      :move="moveDialog"
      :dir-options="dirOptions"
      @update:del="setDel"
      @update:move="setMove"
      @do-delete="doDelete"
      @do-move="doMove"
    />

    <!-- v71ac：文件夹四个弹窗（新建/改名/移动/删除确认） -->
    <FolderDialogs
      :dialog="folderDialog"
      :dirs="dirsOf(tree)"
      :busy="folderBusy"
      @close="closeFolderDialog"
      @field="onFolderField"
      @create="createFolder"
      @rename="renameFolder"
      @move="moveFolder"
      @delete="deleteFolder"
    />
  </div>
</template>

<style scoped>
.ft4 {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}
/* v71aa：多选工具栏的样式在 filetree/TreeMultiBar.vue 里（跟着组件走） */
.ft4-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 2px 2px 6px;
}
.ft4-empty {
  padding: 16px 8px;
  text-align: center;
}

/* 树的容器：本组件自己渲染；
   节点（目录/文件）的样式在 filetree/FileTreeNode.vue 里（递归组件，scoped 独立）。 */
.ft4-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 2px 2px 6px;
}
.ft4-empty {
  padding: 16px 8px;
  text-align: center;
}
</style>
