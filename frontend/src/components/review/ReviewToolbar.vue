<script setup>
/**
 * 审阅/核准工具栏（批次 7）：文件名行 + 操作行，上下两行。
 *
 * ## 为什么抽出来
 *
 * 采集区审阅与加工区核准是「逐项相同的孪生」—— 模板、样式各写一份，
 * 改一处漏一处（批次 7 的起因就是我改了 `.rv-bar--stack` 忘了另一处，
 * 结果核准区布局没变）。
 *
 * 现在两边都用本组件，**CSS 只在这里写一份**。
 *
 * ## 结构（v70z 用户要求的上下两行）
 *
 * ```
 * ┌─────────────────────────────────────────────┐
 * │ [多选] [全选]  左段插槽 …      右段插槽 …     │  ← 操作行（order:1）
 * ├─────────────────────────────────────────────┤
 * │ 文件名胶囊 文件名胶囊 文件名胶囊 …            │  ← 文件名行（order:2）
 * └─────────────────────────────────────────────┘
 * ```
 *
 * DOM 顺序是「文件名在前、操作在后」（历史结构，两处都依赖这个顺序做
 * 键盘 Tab 顺序），视觉顺序靠 `order` 调 —— 比搬 DOM 风险小。
 *
 * ## ⚠️ CSS 顺序不能调（踩过一次）
 *
 * ```css
 * .rv-bar .rv-names { flex: 1; }        ← 通用规则必须先写
 * .rv-bar--stack .rv-names { flex: none; }  ← 覆盖后写
 * ```
 *
 * 两者优先级相同（都是一个类 + 一个类），后写的才生效。反过来写时
 * `flex: 1` 会赢，在 column 方向等价于 `flex-basis: 0`，
 * 把 76px 的固定高度压成一行 30px。
 */
import FileNameList from './FileNameList.vue'

defineProps({
  /** 条目列表（转发给 FileNameList） */
  items: { type: Array, default: () => [] },
  /** 当前选中项 id */
  currentId: { type: [Number, String], default: null },
  /** 多选态 */
  multi: { type: Boolean, default: false },
  /** 已勾选的 id 集合 */
  checked: { type: Object, default: () => new Set() },
  /** 是否「全部勾上了」（由父组件算，它才知道多选集合与列表的关系） */
  allChecked: { type: Boolean, default: false },
  /** 是否显示「全选」（只有部分页面需要） */
  showSelectAll: { type: Boolean, default: true },
  /** 多选标签的 title（两处语义略不同：审阅=批量通过，核准=批量核对） */
  multiTitle: { type: String, default: '勾选多条后可批量操作' },
  emptyText: { type: String, default: '还没有待审阅的素材' },
  emptyDiag: { type: String, default: '' },
  error: { type: String, default: '' },
  /** 是否正在读取（v71r：区分「还没拉到」和「真的没有」） */
  loading: { type: Boolean, default: false },
  /** 整块是否显示（核准区在没有文件时连工具栏都不显示） */
  visible: { type: Boolean, default: true }
})

const emit = defineEmits(['pick', 'toggle', 'update:multi', 'toggleAll', 'multiToggle'])

function onMultiChange(e) {
  emit('update:multi', e.target.checked)
  // 退出多选要清空勾选 —— 由父组件（它持有 checked）处理
  emit('multiToggle', e.target.checked)
}
</script>

<template>
  <div v-if="visible" class="rv-bar rv-bar--stack">
    <!-- ⚠️ 顺序：文件名在前、操作在后（DOM 与历史结构一致） -->
    <FileNameList
      :items="items"
      :current-id="currentId"
      :multi="multi"
      :checked="checked"
      :empty-text="emptyText"
      :empty-diag="emptyDiag"
      :error="error"
      :loading="loading"
      @pick="emit('pick', $event)"
      @toggle="emit('toggle', $event)"
    />

    <div class="rv-ops">
      <!-- 左段：排版模板、应用排版等（由调用方插进来）。
           v70ay（用户 2026-11-27）：「多选/全选改为靠在重命名左边」——
           所以多选/全选**不在左段了**，挪到右段、紧贴「重命名」的左侧。
           左段现在只剩调用方插的控件。 -->
      <div class="rv-ops-left">
        <slot name="left" />
      </div>

      <!-- 右段：多选/全选 + 主操作（审阅通过 / 核准入库）。
           v70ay：多选/全选挪到这里，紧靠「重命名」左边 ——
           它们是"选中一批再动手"的前置动作，和右段的批量操作在语义上是一组，
           放在最左边反而不挨着。 -->
      <div class="rv-ops-right">
        <label class="rv-chk" :title="multiTitle">
          <input type="checkbox" :checked="multi" @change="onMultiChange" />
          多选
        </label>
        <label v-if="multi && showSelectAll" class="rv-chk">
          <input type="checkbox" :checked="allChecked" @change="emit('toggleAll')" />
          全选
        </label>
        <slot name="right" />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* ⚠️ 顺序：通用规则在前、--stack 覆盖在后。反过来会被 flex:1 盖掉。 */
.rv-bar {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 6px;
}
.rv-bar .rv-names {
  flex: 1;
  min-width: 0;
  margin-bottom: 0;
}

.rv-ops {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
  padding-top: 2px;
}

.rv-bar--stack {
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
}
.rv-bar--stack .rv-ops {
  /* 操作行在上；内部左右两段（margin-right:auto 把右段顶到最右） */
  justify-content: flex-start;
  flex-wrap: wrap;
  padding-top: 0;
  order: 1;
}
.rv-bar--stack .rv-names {
  width: 100%;
  /* 必须 none：通用规则的 flex:1 在 column 方向会把 76px 压成 30px */
  flex: none;
  order: 2;
}

/* 左段：多选/全选 + 调用方插进来的控件 */
.rv-ops-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-right: auto;
}
/* 右段：主操作 */
.rv-ops-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
}

.rv-chk {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  cursor: pointer;
  white-space: nowrap;
}
.rv-chk input {
  margin: 0;
  width: 12px;
  height: 12px;
  cursor: pointer;
}
</style>
