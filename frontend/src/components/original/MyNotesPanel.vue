<script setup>
/**
 * 原创区右栏：我的创作列表。
 *
 * 从 OriginalView 拆出来（原页面 554 行，超过仓库 500 行棘轮）。
 * 只负责展示与两个事件，数据仍由页面持有。
 */
defineProps({
  notes: { type: Array, default: () => [] },
  /** 被条数上限截断（还有更早的创作没列出来） */
  truncated: { type: Boolean, default: false },
  shown: { type: Number, default: 0 }
})

const emit = defineEmits(['refresh', 'remove', 'load-all', 'open'])
</script>

<template>
  <div class="my-notes">
    <!-- 150px 宽的侧栏里，「我的创作 · N 篇」+「刷新」挤一行必然被截成「我的创…」。
         现在标题独占一行且允许折行，刷新收成一个图标按钮贴右上。 -->
    <div class="mn-head">
      <span class="mn-title">
        我的创作
        <em class="mn-count">{{ notes.length }}</em>
      </span>
      <button class="btn ghost sm mn-refresh" title="刷新列表" @click="emit('refresh')">⟳</button>
    </div>
    <div v-if="!notes.length" class="mn-empty">还没有保存过创作笔记</div>
    <div v-for="n in notes" :key="n.note_path" class="mn-row">
      <!-- 侧栏只有 150px 宽：标题独占一行，日期与删除键落到第二行 -->
      <span
        class="mn-name"
        :title="`点一下给《${n.title || n.note_path}》生成建议`"
        @click="emit('open', n)"
        >{{ n.title || n.note_path }}</span
      >
      <div class="mn-sub">
        <span class="dim mn-time">{{ (n.updated_at || '').slice(0, 10) }}</span>
        <button class="btn ghost sm mn-del" title="删除这篇创作笔记" @click="emit('remove', n)">
          ✕
        </button>
      </div>
    </div>
    <!-- 截断提示：以前超过 200 篇是静默截掉，用户找不到自己的旧稿 -->
    <div v-if="truncated" class="mn-more">
      只显示前 {{ shown }} 篇
      <button class="btn ghost sm" @click="emit('load-all')">加载全部</button>
    </div>
  </div>
</template>

<style scoped>
.my-notes {
  border: 1px solid var(--line, #33353d);
  border-radius: var(--radius);
  padding: 8px 10px;
  background: var(--bg-elevated, #22242b);
  max-height: 100%;
  overflow: auto;
}

.mn-head {
  display: flex;
  align-items: flex-start;
  gap: 4px;
  margin-bottom: 6px;
}

/* 标题允许折行，不再 ellipsis 截断；150px 下「我的创作」正好一行 */
.mn-title {
  flex: 1 1 auto;
  min-width: 0;
  font-size: calc(12.5px * var(--fs-scale, 1));
  font-weight: 600;
  line-height: 1.35;
  white-space: normal;
  word-break: break-word;
}

.mn-count {
  font-style: normal;
  font-weight: 400;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
}

/* 图标按钮：不占标题宽度，也不需要「刷新」两个字 */
.mn-refresh {
  flex: none;
  padding: 1px 5px;
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.4;
}

.mn-empty {
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim, #9a9daa);
}

.mn-more {
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px dashed var(--line, #33353d);
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim, #9a9daa);
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-start;
}

.mn-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 5px 0;
  border-top: 1px dashed var(--line, #33353d);
}

.mn-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: calc(12.5px * var(--fs-scale, 1));
}

.mn-sub {
  display: flex;
  align-items: center;
  gap: 6px;
}

.mn-time {
  font-size: calc(11px * var(--fs-scale, 1));
  flex: 1 1 auto;
  min-width: 0;
}

.mn-del {
  flex: none;
  color: var(--danger);
  opacity: 0.6;
}

.mn-row:hover .mn-del {
  opacity: 1;
}
</style>
