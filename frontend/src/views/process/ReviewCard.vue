<script setup>
/**
 * 核准卡片（v41 从 ProcessView.vue 拆出）。
 *
 * 状态与动作来自 `composables/useReview.js` 的注入上下文，
 * 本组件只负责渲染与绑定，不自己发请求、不自己持有表单状态。
 */
import { computed, inject } from 'vue'
import { useReview } from '../../composables/useReview'
import TaxonomySection from './TaxonomySection.vue'
import ContentEditor from '../../components/ContentEditor.vue'
import ReviewToolbar from '../../components/review/ReviewToolbar.vue'
import { useBulkSelect } from '../../composables/review/useBulkSelect'

const {
  form,
  current,
  // v69i：空态判断要用（没选中 / 选中但还没生成总结）
  hasSummary,
  // v70：核准区只接受 AI 总结过的条目（后端 MANUAL_CONFIRMABLE 同步收紧）
  canConfirm,
  saving,
  reanalyzing,
  canReanalyze,
  currentStageHint,
  aiModelLabel,
  summaryTypeLabel,
  summaryText,
  reanalyze,
  confirm,
  saveTitleNow,
  removeCurrent,
  sendToOriginal,
  // v46：核准区要自己列出「同队列的素材」（两行，点击切换）
  manualQueue,
  queue,
  selectItem,
  // v70：批量删除后要刷队列
  loadQueue
} = useReview()

/** toast 由 App 注入（独立挂载时可能没有）。 */
const toast = inject('toast', () => {})

/**
 * 核准区顶部的文件名列表（v46）。
 *
 * 用户要求：「显示文件名的区域同审阅的一样，在核准下有两行空间」——
 * 也就是不用回左侧队列找，直接在核准卡里点名字切换。
 * 两组的并集：未加工/待加工（manualQueue）+ 待入库（queue）。
 */
const fileList = computed(() => {
  const seen = new Set()
  const out = []
  for (const it of [...(manualQueue.value || []), ...(queue.value || [])]) {
    if (!it || seen.has(it.id)) continue
    seen.add(it.id)
    out.push(it)
  }
  return out
})

function pickFile(it) {
  if (!it?.id || it.id === current.value?.item?.id) return
  selectItem(it.id)
}

// v70：多选 / 批量删除抽到 composables/review/useBulkSelect.js
// （本组件有 500 行棘轮；而且这套逻辑与采集区审阅区各有一套独立的勾选态）。
const {
  multiMode,
  setMultiMode,
  checked,
  allChecked,
  toggleCheck,
  toggleAll,
  onMultiToggle,
  removeSelected
} = useBulkSelect({
  fileList,
  current,
  removeCurrent,
  loadQueue,
  toastRef: toast
})

/** 重命名：改当前条目标题，A 层文件名跟着变。 */
async function renameCurrent() {
  const it = current.value?.item
  if (!it) return
  const next = window.prompt('新的标题', it.title || '')
  if (next === null) return
  const t = String(next).trim()
  if (!t || t === it.title) return
  form.title = t
  await saveTitleNow()
}
</script>

<template>
  <div class="card">
    <!-- v69i（用户要求）：「审阅和核准区域默认展开，就和有任务时的一样」。
         没选中素材 / 还没生成总结时，**不再整块替换成一行空态提示**，
         而是照常渲染完整核准卡（标题/摘要/手稿/标签/分区/入库按钮），
         字段留空、按钮禁用，顶部给一行说明告诉用户下一步做什么。
         这样用户第一次进来就能看到核准区有哪些字段、自己缺什么。 -->
    <div v-if="!current" class="rv-empty-hint">
      从上面的任务状态栏挑一条素材 —— 选中后这里可以填标题、写手稿、选标签与分区，
      最后点「总结入库」写入 B 层。字段先展示出来，选中素材后自动填充。
    </div>
    <div v-else-if="!canConfirm" class="rv-empty-hint">
      <strong>{{
        current.item?.display_title ||
        current.display_title ||
        current.item?.title ||
        current.title ||
        '这条素材'
      }}</strong>
      <span
        v-if="current.item?.md_missing || current.md_missing"
        class="badge danger"
        style="margin-left: 6px; font-size: calc(10px * var(--fs-scale, 1))"
        title="源文件已被删除，入 B 层前请先补正文"
      >
        文件已删
      </span>
      还没跑 AI 总结 —— 整条流程是
      <strong>采集 → 审阅通过（入 A 层）→ AI 总结 → 核准（入 B 层）</strong>，
      所以先在采集区点「审阅通过」，再到上方「AI 总结」里生成。
    </div>
    <div v-else-if="!hasSummary" class="rv-empty-hint">
      <strong>{{
        current.item?.display_title ||
        current.display_title ||
        current.item?.title ||
        current.title ||
        '这条素材'
      }}</strong>
      <span
        v-if="current.item?.md_missing || current.md_missing"
        class="badge danger"
        style="margin-left: 6px; font-size: calc(10px * var(--fs-scale, 1))"
        title="源文件已被删除，入 B 层前请先补正文"
      >
        文件已删
      </span>
      还没生成总结 —— 在上方「AI 总结」里点<strong>开始总结</strong>，
      出结果后这里的摘要框会自动填入（手稿/标签/分区现在就可以先写）。
    </div>
    <!-- v32：头部重排（用户：右上角的状态显示逻辑不清晰）。
                 原来一行里挤着：卡片标题 + 步骤说明 + 「要点式」badge
                 + 「OPENAI_COMPAT」badge + 两个按钮 —— 技术枚举和操作
                 混在一起，用户看不出哪个是"状态"、哪个是"能点的"。
                 现在分三层：
                   ① 标题行：只放标题 + 状态徽标 + 动作按钮
                   ② 步骤行：流程提示（灰字，不抢视觉）
                   ③ 来源行：AI 来源与摘要样式（可读中文 + tooltip） -->
    <div class="card-title">
      <span>✦</span> 核准
      <span class="badge" :class="currentStageHint.cls">
        {{ currentStageHint.text }}
      </span>
      <div class="spacer" style="flex: 1"></div>
      <!-- v46：去掉「加入待加工 / 退回未加工」（用户要求）——
           队列归属改由「待加工」分组本身决定，不再需要手动搬进搬出。 -->
      <button
        v-if="canReanalyze"
        class="btn ghost sm"
        :disabled="reanalyzing"
        title="摘要或分区标签不满意时，重新让 AI 分析一次"
        @click="reanalyze"
      >
        {{ reanalyzing ? '重新分析中…' : '重新分析' }}
      </button>
      <!--
        v68（用户要求）：【送到原创区】从「AI 总结」那行移到这里，
        位置在【重新分析】与【删除】之间。
        理由：它和这两个按钮一样，都是"对这条素材整体做点什么"的动作；
        而 AI 总结那行是"怎么生成"，混在一起语义不同。
      -->
      <button
        class="btn ghost sm"
        :disabled="!form.ai_summary && !form.personal_summary"
        title="把当前总结/手稿作为底稿送到原创区，在那边继续写"
        @click="sendToOriginal"
      >
        ✎ 送到原创区
      </button>
      <button
        class="btn ghost sm"
        style="color: var(--danger)"
        :disabled="!current && !(multiMode && checked.size)"
        :title="
          multiMode && checked.size
            ? `删除勾选的 ${checked.size} 条素材（含原文文件），不可恢复`
            : !current
              ? '先挑一条素材'
              : '删除这条素材（含原文文件），不可恢复'
        "
        @click="removeSelected"
      >
        {{ multiMode && checked.size ? `✕ 删除 ${checked.size} 条` : '✕ 删除' }}
      </button>
    </div>

    <!--
      文件名区 + 操作行（v47：与采集区审阅同款；
      核准**不放「审阅通过」**——它的入库是下方「总结入库」）

      v70z（用户 2026-11-24）：「文件名……放在【审核通过（A层）】的下一行
      （【核准】区也照着改）」。结构改成与审阅区一致的上下两行。
    -->
    <!--
      批次 7：与采集区审阅共用 `components/review/ReviewToolbar.vue`
      （以前这里和 ReviewSection 各写一份完全相同的模板与样式）。

      核准区**不放「审阅通过」**——它的入库动作是下方的「总结入库」，
      所以 `#right` 插槽只有「重命名」。
    -->
    <ReviewToolbar
      :visible="Boolean(fileList.length)"
      :items="fileList"
      :current-id="current?.item?.id ?? null"
      :multi="multiMode"
      :checked="checked"
      :all-checked="allChecked"
      :multi-title="'勾选多条后便于核对'"
      empty-text=""
      @pick="pickFile"
      @toggle="toggleCheck"
      @update:multi="setMultiMode"
      @toggle-all="toggleAll"
      @multi-toggle="onMultiToggle"
    >
      <template #right>
        <button class="btn ghost sm" @click="renameCurrent">重命名</button>
      </template>
    </ReviewToolbar>

    <div v-if="aiModelLabel" class="source-hint">
      AI 来源：{{ aiModelLabel }}
      <span class="sep">·</span>
      摘要样式：{{ summaryTypeLabel }}
    </div>

    <!-- v47：删掉这里重复的文件名行 —— 上面那两行胶囊已经显示标题，改名走「重命名」按钮 -->

    <!-- AI 总结详情（2026-11-18 用户要求）：
         以前这里只有一个小徽标「AI 摘要 3274 字」，看不出摘要长什么样。
         现在给一个**可编辑**的统一内容框 —— 格式与「原文」框完全一致
         （同一个 RawTextBlock 组件），改完直接入库保存的就是这一版。

         原文大块（SourceText）已按用户要求移除：加工区核准卡只看
         「摘要 / 手稿 / 标签 / 归类」，原始正文到采集区审阅区看。 -->
    <!-- v46：改用与原创稿 / 个人手稿同一个 ContentEditor ——
         阅读态（带行号、只露 8 行）+ 详情弹窗 + 一键编辑，四处完全一致。 -->
    <!--
      v71v（用户 2026-11-30 截图）：手稿里写着 `![[assets/屏幕截图_349.png]]`，
      显示成源码，图看不到。

      原因是 `render-inline-images` 只加在了**采集区审阅**的
      ContentEditor 上，加工区这两个漏了 —— 上一轮"审阅区图片显示"的
      改进只覆盖了一处。**同一类控件必须一次性全扫**（这个仓库的老毛病）。

      现在加工区两个框都开：图片那一行渲染成缩略图，其余行保持行号。
    -->
    <ContentEditor
      v-model="summaryText"
      label="① AI 总结详情"
      min-height="240px"
      max-height="42vh"
      render-inline-images
      empty-text="（还没有 AI 总结 —— 先在上方「AI 总结」生成，或直接在这里粘贴）"
    />

    <!-- ② 个人手稿（对解析不满意时写你的理解） -->
    <div class="section">
      <!--
        v68（用户要求）：「个人手稿的编辑模式的文本框各方面要和原创区-原创稿的
        文本框完全一致，完成统一格式」。

        原来这里多了个 `compact` —— 它把 Vditor 的**工具栏整个关掉**，
        于是手稿编辑时只有一块光秃秃的输入区：没有标题级别、没有加粗列表、
        没有插入文件、没有双链补全，和原创稿是两个东西。
        现在去掉 compact，参数与原创稿对齐（min 360 / max 48vh）。
      -->
      <ContentEditor
        v-model="form.personal_summary"
        label="② 个人手稿"
        min-height="360px"
        max-height="48vh"
        render-inline-images
        empty-text="（还没写手稿 —— 点右上「✎ 编辑」写下你的理解）"
      />
    </div>

    <TaxonomySection />

    <!-- ⑤ 唯一入库入口：放在手稿与分区之后 ——
         入库前该看的（原文 / 摘要 / 手稿 / 标签 / 分区）都在它上面。
         以前在 ① 解析下方还放了一个 primary，两个同义主按钮一屏并存，
         用户分不清"上面那个是不是只提交解析"。
         注意：这里是**加工链路的入库 = 写 B 层（02_Processed）**，
         与采集区「审阅通过 = 写 A 层」不是同一件事，文案必须区分。 -->
    <div class="row" style="margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line)">
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); align-self: center">
        手稿与分区可留空，入 B 层后再补
      </span>
      <div class="spacer" style="flex: 1"></div>
      <button
        class="btn primary"
        :disabled="saving || !current || !canConfirm"
        :title="
          !current
            ? '先在上面挑一条素材'
            : canConfirm
              ? '写入 B 层（02_Processed）'
              : '这条还没跑 AI 总结 —— 先在上面「AI 总结」生成，再来核准'
        "
        @click="confirm"
      >
        {{ saving ? '入库中…' : '✓ 总结入库（B 层）' }}
      </button>
    </div>
  </div>
</template>

<style scoped>
/* v69i：空态提示条。
   贴在卡片顶部，不占大块空间 —— 目的是"说明"而不是"占位"，
   真正的核准字段在它下面照常展示。 */
.rv-empty-hint {
  margin: 0 0 12px;
  padding: 8px 11px;
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.7;
  color: var(--text-muted);
  background: var(--bg-input);
  border: 1px dashed var(--border);
  border-radius: var(--radius-md, 8px);
}
.rv-empty-hint strong {
  color: var(--text);
  font-weight: 600;
}

.ai-summary-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  font-size: calc(12px * var(--fs-scale, 1));
}

/* 素材工具条：三颗小按钮，不抢正文视觉 */
/* 标题：默认只读文本，点一下才变输入框（避免一直杵着个大框很突兀） */
.title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 8px 0;
  min-height: 30px;
}

.title-text {
  font-size: calc(15px * var(--fs-scale, 1));
  font-weight: 600;
  cursor: text;
  padding: 3px 6px;
  border-radius: var(--radius-sm);
  border: 1px dashed transparent;
}

.title-text:hover {
  border-color: var(--line, #33353d);
  background: var(--bg-elevated, #22242b);
}

.title-input {
  flex: 1;
  min-width: 260px;
  padding: 4px 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--ai, #7c6cf0);
  background: var(--bg-input, #1b1c22);
  color: var(--text, #e6e7ea);
  font-size: calc(15px * var(--fs-scale, 1));
  font-weight: 600;
}
/* AI 来源：弱化显示，用户想查的时候能找到就行 */
.source-hint {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  opacity: 0.75;
  margin-bottom: 10px;
}
.source-hint .sep {
  margin: 0 5px;
  opacity: 0.6;
}
.badge.accent {
  color: var(--accent);
  border-color: var(--accent-border);
}
.badge.warn {
  color: var(--warn);
  border-color: var(--warn);
}

.section {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
</style>
