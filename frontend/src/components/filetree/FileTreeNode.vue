<script setup>
/**
 * 四层树的单个节点（递归，v67 从 FileTreeFourLayers 抽出）。
 *
 * 为什么要递归：vault 里除了四层根目录，还会有一层自定义分区
 * （`02_Processed/成长树/`），所以"目录 → 子目录 → 文件"是两层嵌套。
 * 用递归组件写一次就够，比写两层 v-for 更短也更不容易漏层。
 *
 * 纯展示 + 发事件，所有状态（折叠）由父组件持有 —— 这样"全部展开/收起"
 * 之类的操作以后加得上，不用改这个文件。
 */

const props = defineProps({
  node: { type: Object, required: true },
  depth: { type: Number, default: 0 },
  collapsed: { type: Object, default: () => ({}) },
  activePath: { type: String, default: '' },
  /**
   * v71aa：多选态。
   *
   * 多选打开时不再响应单击/双击（点哪都是勾选），
   * 否则用户想勾一个却顺手打开了阅读页。
   */
  multiMode: { type: Boolean, default: false },
  /** 已勾选的 path 集合（Set） */
  checked: { type: Object, default: () => new Set() },
  /** v71ac：当前选中的目录路径（整行高亮，联动但不过滤文件） */
  selectedDir: { type: String, default: '' }
})

const emit = defineEmits([
  'toggle',
  'focus',
  'edit',
  'move',
  'del',
  'check',
  'select',
  'folder-create',
  'folder-rename',
  'folder-move',
  'folder-delete'
])

/**
 * 单击文件（v70m，用户 2026-11-24）。
 *
 * 原话：「右侧【知识库】的文件也打不开」。
 * 根因是设计问题：单击只 emit `focus`（图谱里高亮那个节点，不跳转），
 * 双击才 `emit('edit')` 打开阅读页 —— 而用户习惯单击，点了没反应
 * 自然认为"打不开"。
 *
 * 现在单击**同时**做两件事：先在图谱里聚焦（保留原来的用途），
 * 再打开文件。双击行为保持不变（也是打开）。
 */
/**
 * 单击文件 —— **只做图谱聚焦，不打开**（v70n 改回原设计）。
 *
 * 用户 2026-11-24 纠正：「这个改错了，上次是双击打不开」。
 *
 * v70m 我以为"单击没反应 = 打不开"，就把单击也改成打开文件。
 * 但那次"打不开"的真正原因是**页面渲染成透明**（`.view-enter-from`
 * 的 opacity:0 卡住、rAF 不跑），与单击/双击无关 —— 那个已单独修好。
 *
 * 所以恢复分工：
 *   · 单击 → focus（图谱里高亮这个节点）
 *   · 双击 → edit/open（进阅读页）
 *
 * @param {string} path 文件路径
 */
function onFileClick(path) {
  emit('focus', path)
}

/** 目录里（含子孙）有多少个 md —— 折叠时也能看出这一层有没有东西。 */
function countFiles(node) {
  let n = 0
  for (const c of node.children || []) {
    if (c.kind === 'file') n += 1
    else n += countFiles(c)
  }
  return n
}

const isDir = props.node.kind === 'dir'
const isCollapsed = () => !!props.collapsed[props.node.path]
// v73：Prettier 会把模板里两条语句拆成无分隔的多行（Vue 编译报错），
// 收敛成一个方法调用，格式化和编译都稳。
const selectAndToggle = () => {
  emit('select', props.node.path)
  emit('toggle', props.node.path)
}
</script>

<template>
  <!-- 目录 -->
  <div v-if="isDir">
    <!--
      v71af：目录整行以前是 <button>，里面又嵌了四个 <button> —— 浏览器
      不允许按钮套按钮，会把内层按钮甩到 DOM 外面，表现为「文件夹不能像
      文件一样处理」。改成 div[role=button]，外层可点、内层动作各自可点。
    -->
    <div
      class="ft4-dir"
      :class="{ lv: depth === 0, selected: node.path === selectedDir }"
      :style="{ paddingLeft: `${8 + depth * 14}px` }"
      role="button"
      tabindex="0"
      @click="selectAndToggle"
      @keydown.enter="selectAndToggle"
    >
      <span class="ft4-caret">{{ isCollapsed() ? '▸' : '▾' }}</span>
      <span class="ft4-name" :class="node.cls">{{ node.label || node.name }}</span>
      <span v-if="node.isPartition" class="ft4-part" title="这是一个分区（文件夹）">分区</span>
      <span class="ft4-n">{{ countFiles(node) }}</span>
      <!-- v71ac：文件夹与文件一样能增删改移；@click.stop 防止触发整行选中 -->
      <span v-if="!multiMode" class="ft4-acts">
        <button title="新建子文件夹" @click.stop="emit('folder-create', node)">＋</button>
        <button title="重命名文件夹" @click.stop="emit('folder-rename', node)">✎</button>
        <button title="移动文件夹" @click.stop="emit('folder-move', node)">⇄</button>
        <button title="删除文件夹" class="danger" @click.stop="emit('folder-delete', node)">
          ✕
        </button>
      </span>
    </div>

    <template v-if="!isCollapsed()">
      <FileTreeNode
        v-for="child in node.children || []"
        :key="child.path"
        :node="child"
        :depth="depth + 1"
        :collapsed="collapsed"
        :active-path="activePath"
        :multi-mode="multiMode"
        :checked="checked"
        :selected-dir="selectedDir"
        @toggle="(p) => emit('toggle', p)"
        @focus="(p) => emit('focus', p)"
        @edit="(p) => emit('edit', p)"
        @move="(p) => emit('move', p)"
        @del="(p) => emit('del', p)"
        @check="(p) => emit('check', p)"
        @select="(p) => emit('select', p)"
        @folder-create="(n) => emit('folder-create', n)"
        @folder-rename="(n) => emit('folder-rename', n)"
        @folder-move="(n) => emit('folder-move', n)"
        @folder-delete="(n) => emit('folder-delete', n)"
      />
    </template>
  </div>

  <!-- 文件 -->
  <div
    v-else
    class="ft4-file"
    :class="{ active: node.path === activePath, picked: multiMode && checked.has(node.path) }"
    :style="{ paddingLeft: `${8 + depth * 14}px` }"
    @click="multiMode ? emit('check', node.path) : onFileClick(node.path)"
    @dblclick="multiMode ? null : emit('edit', node.path)"
  >
    <!--
      v71aa：多选勾选框。
      用 @click.stop 阻止冒泡 —— 否则点勾选框会同时触发外层的 check，
      一次点击勾上又取消，看起来"点了没反应"。
    -->
    <input
      v-if="multiMode"
      class="ft4-chk"
      type="checkbox"
      :checked="checked.has(node.path)"
      @click.stop="emit('check', node.path)"
    />
    <span class="ft4-fname" :title="node.path">{{ node.name }}</span>
    <span v-if="!multiMode" class="ft4-acts">
      <button title="编辑" @click.stop="emit('edit', node.path)">✎</button>
      <button title="移动" @click.stop="emit('move', node.path)">⇄</button>
      <button title="删除" class="danger" @click.stop="emit('del', node.path)">✕</button>
    </span>
  </div>
</template>
<style scoped>
/*
  节点样式必须写在这里，不能依赖父组件的 scoped 样式：
  Vue 的 scoped 只给**子组件根元素**打父的 scope id，而这里一个节点
  是 <div>（根）包着 <button>/<span> 多层，深的那些拿不到父 scope id。
  以前父组件里有 .ft4-dir / .ft4-file 等规则，只对根 <div> 生效，
  内层节点实际是"裸"的 —— 表现为层级缩进看不出、hover 也无反馈。
*/

/* 目录 */
.ft4-dir {
  box-sizing: border-box;
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 3px 2px; /* 左内边距由 :style 按深度覆盖 */
  cursor: pointer;
  text-align: left;
}
.ft4-dir.lv {
  font-weight: 600;
}
.ft4-dir:hover {
  color: var(--accent);
}
/* v71ac：选中目录整行高亮（联动图谱/右侧，不过滤文件列表） */
.ft4-dir.selected {
  background: color-mix(in srgb, var(--accent, #6c8cff) 16%, transparent);
  box-shadow: inset 2px 0 0 var(--accent);
}
.ft4-part {
  flex: none;
  font-size: calc(9px * var(--fs-scale, 1));
  padding: 0 4px;
  border: 1px solid var(--line);
  border-radius: 3px;
  color: var(--text-dim);
}
.ft4-caret {
  width: 10px;
  flex: none;
  color: var(--text-dim);
  font-size: calc(10px * var(--fs-scale, 1));
}
.ft4-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 四层配色：一眼分出 A/B/C/D */
.ft4-name.a {
  color: #6aa9e0;
}
.ft4-name.b {
  color: #8bbf6a;
}
.ft4-name.c {
  color: #d9a441;
}
.ft4-name.d {
  color: #a88bd9;
}
.ft4-n {
  flex: none;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}

/* 文件 */
.ft4-file {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 2px 2px; /* 左内边距由 :style 按深度覆盖 */
  border-radius: 4px;
  cursor: pointer;
}
.ft4-file:hover {
  background: var(--bg-input);
}
.ft4-file.active {
  background: var(--bg-input);
  box-shadow: inset 2px 0 0 var(--accent);
}
/* v71aa：多选态 —— 勾中的行整行高亮，与审阅区、文件管理页保持同一套观感 */
.ft4-file.picked {
  background: color-mix(in srgb, var(--accent, #6c8cff) 16%, transparent);
  box-shadow: inset 2px 0 0 var(--accent);
}
.ft4-chk {
  flex: none;
  margin: 0 2px 0 0;
  cursor: pointer;
}
.ft4-fname {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ft4-acts {
  display: none;
  gap: 1px;
  flex: none;
}
/* v71af：目录行同样要在 hover 时露出 ＋✎⇄✕，
   以前只给 .ft4-file 写了这条，文件夹的四个按钮永远 display:none。 */
.ft4-file:hover .ft4-acts,
.ft4-dir:hover .ft4-acts {
  display: flex;
}
.ft4-acts button {
  border: 0;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(11px * var(--fs-scale, 1));
  padding: 0 3px;
  line-height: 1.4;
}
.ft4-acts button:hover {
  color: var(--accent);
}
.ft4-acts button.danger:hover {
  color: var(--danger);
}
</style>
