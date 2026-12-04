<script setup>
/**
 * ③ 标签 / ④ 分区（v41 从 ProcessView.vue 拆出；v0.12 压成两行）。
 *
 * 状态与动作来自 `composables/useReview.js` 的注入上下文，
 * 本组件只负责渲染与绑定，不自己发请求、不自己持有表单状态。
 *
 * v0.12（2026-11-18 用户要求「个人手稿后面还是要有分区和标签模块，
 * **占两行即可**」）：
 *   原来标签一块、分区一块，各占一大段（分区树还带缩进展开，纵向能吃掉半屏）。
 *   现在压成**两行**：
 *     第 1 行 = 标签（chips 横向排 + 手动添加输入框）
 *     第 2 行 = 分区（横向 chips + 分区树收进「分区树」浮层）
 */
import { inject, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useReview } from '../../composables/useReview'
import { useTagAdmin } from '../../composables/useTagAdmin'

const toast = inject('toast', null)
const router = useRouter()
// v64（用户反馈「生成建议那一行的标签还是不能删改查」）：
// 词表维护（改名 / 真删 / 查该标签下的笔记）就在这里做，不用再跳设置页。
const { busyTag, peeking, peekTag, peekNotes, renameTag, deleteTag, peekByName } =
  useTagAdmin(toast)

function onRenamed(src, dst) {
  // 当前这条的已选标签跟着改名，否则保存时会写回旧名
  form.tags = form.tags.map((t) => (t === src ? dst : t))
}
function onDeleted(name) {
  form.tags = form.tags.filter((t) => t !== name)
}
function openNote(path) {
  if (!path) return
  router.push('/note/' + encodeURIComponent(path))
}

const {
  current,
  form,
  otherTags,
  suggestedTags,
  suggestLoading,
  autoSuggest,
  requestSuggest,
  partitionTree,
  expanded,
  newPartition,
  newPartitionParent,
  toggleExpand,
  partSelected,
  partCount,
  togglePartPath,
  toggleNewPartition,
  isNewPartitionChecked,
  togglePartition,
  toggleVocabTag,
  addManualTag,
  createPartition
} = useReview()

/** 分区树浮层的展开状态（默认收起，保证只占一行）。 */
const treeOpen = ref(false)
</script>

<template>
  <div class="taxonomy-sections">
    <!-- v71ap：建议独占一行，复选框是总开关 -->
    <div class="tx-row tx-suggest-row">
      <span class="tx-label">建议</span>
      <div class="tx-chips">
        <input
          class="tx-auto"
          type="checkbox"
          v-model="autoSuggest"
          title="勾选后进入每条自动给建议，未勾选不生成任何建议"
        />
        <button
          class="btn ghost sm tx-suggest"
          :disabled="suggestLoading || !autoSuggest"
          title="用本机 ollama 读正文，给出标签 / 分区 / 关键词建议（不消耗外接 API 额度）"
          @click="requestSuggest"
        >
          {{ suggestLoading ? '生成中…' : '✦ 生成建议' }}
        </button>
      </div>
    </div>

    <!-- ③ 标签：一行 -->
    <div class="tx-row">
      <span class="tx-label">③ 标签</span>
      <div class="tx-chips">
        <!-- v58：AI 建议标签。点一下即采纳；关掉总开关则不显示。 -->
        <template v-if="autoSuggest">
          <span
            v-for="t in suggestedTags"
            :key="'sg-' + t"
            class="check-chip suggested"
            :title="`AI 建议：${t}（点击采纳）`"
            @click="toggleVocabTag(t)"
            >✦ {{ t }}</span
          >
        </template>
        <span
          v-for="t in otherTags"
          :key="t"
          class="check-chip"
          :class="{ checked: form.tags.includes(t) }"
          :title="t"
          @click="toggleVocabTag(t)"
        >
          <span>{{ form.tags.includes(t) ? '☑' : '☐' }}</span> {{ t }}
        </span>
        <!-- v64：已选标签带「改名 / 删除 / 查」三个动作（用户：标签不能只增） -->
        <span
          v-for="t in form.tags"
          :key="'own-' + t"
          class="check-chip checked tag-owned"
          :title="t"
          @click="toggleVocabTag(t)"
        >
          <span class="tag-name">{{ t }}</span>
          <button
            class="tag-op"
            :disabled="busyTag === t"
            title="改标签名（所有笔记一起改）"
            @click.stop="renameTag(t, onRenamed)"
          >
            ✎
          </button>
          <button
            class="tag-op"
            :disabled="busyTag === t"
            title="删除标签（有笔记在用时会被拦住，只能改名或合并）"
            @click.stop="deleteTag(t, onDeleted)"
          >
            ×
          </button>
          <button
            class="tag-op"
            :disabled="peeking"
            title="查看这个标签下的笔记"
            @click.stop="peekByName(t)"
          >
            ⌕
          </button>
        </span>
        <input
          type="text"
          class="tx-input"
          placeholder="＋ 标签（回车）"
          @keydown.enter.prevent="addManualTag"
        />
      </div>
    </div>

    <!-- v64：查标签下的笔记（点「⌕」展开；点笔记进阅读页） -->
    <div v-if="peekTag && peekNotes.length" class="tx-peek">
      <span class="dim">「{{ peekTag }}」下的笔记：</span>
      <button
        v-for="n in peekNotes"
        :key="n.note_path || n.id"
        class="peek-item"
        :title="n.note_path || ''"
        @click="openNote(n.note_path)"
      >
        {{ n.title || n.note_path }}
      </button>
    </div>

    <!-- ④ 分区：一行 -->
    <div class="tx-row">
      <span class="tx-label">④ 分区</span>
      <div class="tx-chips">
        <!-- 已选分区 -->
        <span
          v-for="p in form.partitions"
          :key="p"
          class="check-chip checked"
          @click="togglePartition(p)"
          >{{ p }} ✕</span
        >
        <!-- 待定分区（AI 建议、勾选即创建） -->
        <span
          v-for="p in current?.pending_partitions || []"
          :key="p.name"
          class="check-chip pending"
          :class="{ checked: isNewPartitionChecked(p.name) }"
          :title="p.reason"
          @click="toggleNewPartition(p.name)"
        >
          <span>{{ isNewPartitionChecked(p.name) ? '☑' : '☐' }}</span> +{{ p.name }}
        </span>

        <!-- 分区树：收进浮层，默认不占地方 -->
        <span class="tree-wrap">
          <button class="tx-tree-btn" :class="{ on: treeOpen }" @click="treeOpen = !treeOpen">
            ▤ 分区树{{ partitionTree.length ? `（${partitionTree.length}）` : '' }} ▾
          </button>
          <span v-if="treeOpen" class="tree-pop">
            <span class="tree-pop-head">选分区（选父分区即含其子树）</span>
            <span class="tree">
              <span v-for="node in partitionTree" :key="node.id" class="tree-node">
                <span class="tree-row">
                  <button class="tree-toggle" @click="toggleExpand(node.path)">
                    {{ expanded[node.path] ? '▾' : '▸' }}
                  </button>
                  <span
                    class="tree-label"
                    :class="{ checked: partSelected(node.path) }"
                    @click="togglePartPath(node.path)"
                    >{{ node.name }}</span
                  >
                  <span class="dim mono" style="margin-left: auto; font-size: calc(11px * var(--fs-scale, 1))">
                    {{ partCount(node) }}
                  </span>
                </span>
                <span v-if="expanded[node.path]" class="tree-children">
                  <span
                    v-for="child in node.children"
                    :key="child.id"
                    class="tree-row"
                    style="padding-left: 16px"
                  >
                    <span
                      class="tree-label"
                      :class="{ checked: partSelected(child.path) }"
                      @click="togglePartPath(child.path)"
                      >{{ child.name }}</span
                    >
                    <span class="dim mono" style="margin-left: auto; font-size: calc(11px * var(--fs-scale, 1))">
                      {{ partCount(child) }}
                    </span>
                  </span>
                </span>
              </span>
              <span v-if="!partitionTree.length" class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">
                还没有分区
              </span>
            </span>
            <span class="tree-pop-foot">
              <select v-model="newPartitionParent" style="width: auto; flex: 0 0 auto">
                <option :value="null">挂到根分区</option>
                <option v-for="node in partitionTree" :key="node.id" :value="node.id">
                  {{ node.name }}
                </option>
              </select>
              <input
                v-model="newPartition"
                type="text"
                placeholder="新分区名，回车创建"
                style="flex: 1"
                @keydown.enter.prevent="createPartition($event)"
              />
            </span>
          </span>
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* v58：AI 建议标签用虚边 + 星标区分（点一下加入已选） */
.check-chip.suggested {
  border-style: dashed;
  opacity: 0.92;
}

.taxonomy-sections {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

/*
  两行布局：标签一行、分区一行。
  每行 = 左边一个固定宽的标签 + 右边横向排的 chips。
*/
.tx-row {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  margin-bottom: 7px;
}
.tx-label {
  flex: none;
  width: 52px;
  padding-top: 3px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-muted);
  font-weight: 550;
  white-space: nowrap;
}
/* v64：已选标签内的改名/删除/查看小按钮 */
.tag-owned {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding-right: 4px;
}
.tag-name {
  margin-right: 1px;
}
.tag-op {
  border: 0;
  background: transparent;
  color: inherit;
  opacity: 0.65;
  font-size: calc(10.5px * var(--fs-scale, 1));
  line-height: 1;
  padding: 1px 2px;
  cursor: pointer;
  border-radius: 3px;
}
.tag-op:hover {
  opacity: 1;
  background: rgba(255, 255, 255, 0.12);
}

/* v64：查标签下的笔记 */
.tx-peek {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin: 2px 0 4px 0;
  padding: 6px 8px;
  border: 1px dashed var(--line);
  border-radius: var(--radius-md);
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.peek-item {
  border: 1px solid var(--border);
  background: var(--surface-2, transparent);
  color: var(--text);
  border-radius: 999px;
  padding: 1px 8px;
  font-size: calc(11px * var(--fs-scale, 1));
  cursor: pointer;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.peek-item:hover {
  border-color: var(--accent);
}

.tx-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  flex: 1;
  min-width: 0;
}
/* v71ap：建议独占行 + 总开关复选框 */
.tx-suggest-row {
  margin-bottom: 6px;
}
.tx-auto {
  flex: none;
  cursor: pointer;
  accent-color: var(--accent);
}
/* v63：建议按钮压在 chip 行首，别把行高撑开 */
.tx-suggest {
  flex: none;
  font-size: calc(11px * var(--fs-scale, 1));
  padding: 2px 8px;
}
.tx-input {
  width: 116px;
  padding: 2px 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  border-radius: 999px;
}

/* 分区树浮层 */
.tree-wrap {
  position: relative;
  display: inline-flex;
}
.tx-tree-btn {
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--bg-elevated);
  color: var(--text-dim);
  font-size: calc(11.5px * var(--fs-scale, 1));
  cursor: pointer;
  white-space: nowrap;
}
.tx-tree-btn:hover {
  color: var(--text);
}
.tx-tree-btn.on {
  color: var(--accent);
  border-color: var(--accent-border);
  background: var(--accent-soft);
}
.tree-pop {
  position: absolute;
  top: calc(100% + 5px);
  left: 0;
  z-index: 50;
  width: 320px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 11px;
  border-radius: var(--radius);
  border: 1px solid var(--border-light);
  background: var(--bg-elevated);
  box-shadow: var(--shadow);
}
.tree-pop-head {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  padding-bottom: 5px;
  border-bottom: 1px dashed var(--line);
}
.tree {
  display: flex;
  flex-direction: column;
  max-height: 220px;
  overflow-y: auto;
}
.tree-node {
  margin: 1px 0;
}
.tree-row {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 3px 4px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.tree-row:hover {
  background: var(--accent-soft);
}
.tree-toggle {
  width: 16px;
  border: none;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  padding: 0;
}
.tree-label {
  font-size: calc(12.5px * var(--fs-scale, 1));
}
.tree-label.checked {
  color: var(--accent);
  font-weight: 600;
}
.tree-children {
  border-left: 1px solid var(--line);
  margin-left: 8px;
}
.tree-pop-foot {
  display: flex;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--line);
}
</style>
