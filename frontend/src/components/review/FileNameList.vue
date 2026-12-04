<script setup>
/**
 * 文件名胶囊列表（批次 7）。
 *
 * ## 为什么抽出来
 *
 * 采集区审阅（`ReviewSection.vue`）和加工区核准（`ReviewCard.vue`）以前
 * **各写一份完全相同的模板与样式**，注释里到处是「与采集区审阅同款」。
 * 后果是同一个 UI 改动要在两处各做一遍，漏一处就是「一边变了另一边没变」
 * —— 批次 7 的起因正是我改了一处、忘了另一处。
 *
 * ## 样式只写在这里
 *
 * 所有 `rv-names` / `rv-name` / `rv-name--pick` / `rv-t` 的规则都搬进
 * 本组件，两处调用方**不许再写一份**。这不是洁癖：两处各写一份时
 * 谁的 `<style scoped>` 后加载谁就赢，而 Vue 的注入顺序依组件树，
 * 出现"同样的 CSS 在两页表现不同"时极难查。
 *
 * ## 固定两行高度
 *
 * 用户明确要求「留两行区域显示文件名」。76px = 3 行 × 24px + 间距：
 * 胶囊本身可以折成两行（`-webkit-line-clamp: 2`），所以 76px 能放下
 * 两排双行胶囊。超出的横向滚动，不把整块撑高。
 */
defineProps({
  /** 条目列表，至少要有 `id` 与 `title` */
  items: { type: Array, default: () => [] },
  /** 当前选中项 id（单选态高亮用） */
  currentId: { type: [Number, String], default: null },
  /** 是否多选态（显示勾选框而不是纯按钮） */
  multi: { type: Boolean, default: false },
  /** 已勾选的 id 集合（Set） */
  checked: { type: Object, default: () => new Set() },
  /** 空列表时的提示文案 */
  emptyText: { type: String, default: '还没有待审阅的素材' },
  /** 空列表时的诊断结论（区分"真的没有"和"接口出问题"） */
  emptyDiag: { type: String, default: '' },
  /** 列表读取错误（列表为空时必须显示，否则用户看不到接口挂了） */
  error: { type: String, default: '' },
  /**
   * 是否正在读取列表（v71r）。
   *
   * 用来区分"还没拉到数据"和"真的没有素材"—— 前者不该断言
   * 「还没有待审阅的素材」，那句话在数据到达前是错的，
   * 用户会以为数据丢了。
   */
  loading: { type: Boolean, default: false }
})

const emit = defineEmits(['pick', 'toggle'])

/**
 * 只有**采集区**的条目带 `md_missing`（A 层 md 被删了）。
 * 核准区读的是另一套数据、没有这个字段 —— 传进来也没有，判空即可，
 * 不需要额外的开关。
 */
function isMissing(it) {
  return Boolean(it && it.md_missing)
}
</script>

<template>
  <div class="rv-names" :class="{ empty: !items.length }">
    <template v-for="it in items" :key="it.id">
      <label
        v-if="multi"
        class="rv-name rv-name--pick"
        :class="{ on: checked.has(it.id) }"
        :title="it.title || ''"
      >
        <input type="checkbox" :checked="checked.has(it.id)" @change="emit('toggle', it.id)" />
        <span class="rv-t">{{ it.title || '（无标题）' }}</span>
        <span v-if="isMissing(it)" class="badge danger rv-miss" title="源文件已被删除">
          文件已删
        </span>
      </label>
      <button
        v-else
        class="rv-name"
        :class="{ on: currentId === it.id, 'is-missing': isMissing(it) }"
        :title="it.title || ''"
        @click="emit('pick', it)"
      >
        {{ it.title || '（无标题）' }}
        <span v-if="isMissing(it)" class="badge danger rv-miss">文件已删</span>
      </button>
    </template>

    <!-- 空列表文案（v71r 修正）。
     原来这条无条件显示「还没有待审阅的素材」，但它可能**在说谎**：
     自检结论（emptyDiag）要额外请求一次 status 才算得出来，
     在它出来的那 0.3~0.8 秒里，界面就已经断言"没有素材"了。

     实测场景（用户 2026-11-30 截图）：任务栏「5 待审阅」、
     审阅区写「还没有待审阅的素材」—— 数据其实在，只是这一帧还没拉到。
     用户看到会以为数据丢了。

     现在：有诊断结论时让位给它（诊断说得更准）；
     两者都空时也不说死，改成中性的「正在读取…」。 -->
    <div v-if="!items.length && !emptyDiag && !error" class="dim rv-empty">
      {{ loading ? '正在读取审阅列表…' : emptyText }}
    </div>

    <!-- 空列表 + 有诊断结论：把"为什么空"摆出来 -->
    <div v-if="!items.length && emptyDiag" class="alert warn rv-diag">⚠ {{ emptyDiag }}</div>

    <!--
      列表为空时的错误**必须显示**。以前 err 只渲染在 `v-if="current"`
      的元信息行里 —— 列表为空时 current 是 null，于是接口报错在界面上
      完全不可见，用户只看到"还没有待审阅的素材"，以为功能没做。
    -->
    <div v-if="error && !items.length" class="badge danger rv-err">
      读取审阅列表失败：{{ error }}
    </div>
  </div>
</template>

<style scoped>
/* 文件名区：**固定高度**，行数是死的（用户要求"留两行区域"）。
   76px = 3 行 × 24px + 2 个 6px 间距 - 余量；胶囊可折两行，所以能放两排。 */
.rv-names {
  display: flex;
  flex-wrap: wrap;
  align-content: flex-start;
  gap: 6px;
  height: 76px;
  overflow-x: auto;
  /* v58：500 条素材里只看得到 4-6 条却不能滚 —— 改成可滚 */
  overflow-y: auto;
  padding: 1px 0 2px;
}
.rv-names.empty {
  align-content: center;
}

/* v70z（用户 2026-11-24）：「图中的文件名显示不太完全，高度给够一点」。
   原来 max-width: 220px + nowrap + ellipsis，长标题被截成
   「22岁中国小伙大三措学,平常拿到…」，关键信息全丢。
   现在上限 520px（约 40 汉字）且允许折两行。 */
.rv-name {
  max-width: 520px;
  padding: 4px 11px;
  border-radius: 12px;
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-dim);
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.45;
  white-space: normal;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  text-align: left;
  cursor: pointer;
  flex: 0 0 auto;
}
.rv-name:hover {
  color: var(--text);
  border-color: var(--border-light);
}
.rv-name.on {
  color: var(--accent);
  border-color: var(--accent-border);
  background: var(--accent-soft);
  font-weight: 600;
}

/* v70m：文件已删的列表项（一眼看出哪些是坏的） */
.rv-name.is-missing {
  border-color: var(--danger);
  opacity: 0.75;
}
.rv-miss {
  margin-left: 6px;
  font-size: calc(10px * var(--fs-scale, 1));
  padding: 1px 5px;
  flex: none;
}

/* 多选态：整块可点，勾选框在左 */
.rv-name--pick {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
}
.rv-name--pick input {
  margin: 0;
  width: 12px;
  height: 12px;
  flex: none;
  cursor: pointer;
}
.rv-name--pick.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}
/* 多选态下的标题也允许折行，否则长标题仍被截成一行省略号 */
.rv-t {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: normal;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  text-align: left;
}

.rv-empty {
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 4px 2px;
}
.rv-diag {
  font-size: calc(11.5px * var(--fs-scale, 1));
  margin-top: 4px;
}
.rv-err {
  align-self: center;
}
</style>
