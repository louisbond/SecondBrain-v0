<script setup>
/**
 * 加工区 · 创作要求（v47 从 ParseSection 抽出；v48 改用共享模板列表）。
 *
 * 抽出的原因：ParseSection.vue 加完「模板正文粘贴」后到 531 行，
 * 超过前端单文件 500 行硬上限。
 *
 * 内容是「要它写成什么样」的三件套 + 模板就地增删：
 *   · 合并总结（仅选文件模式、且选中 ≥2 篇时可用）
 *   · 模板（可选、可加、可删；新建时能粘贴正文骨架）
 *   · 目标字数
 *
 * v48：模板列表改用共享组件 `TemplateListSelect`，
 * 与采集区的「排版提示词」列表**同一个组件** —— 一致性由结构保证。
 *
 * 状态仍来自 `useReview()` 的注入上下文，本组件只负责渲染与交互。
 */
import { computed, inject, ref } from 'vue'
import { askConfirm } from '../../composables/useConfirm'
import { useReview } from '../../composables/useReview'
import { workbenchApi } from '../../api/client'
import PopSelect from '../../components/PopSelect.vue'
import TemplateListSelect from '../../components/TemplateListSelect.vue'

const { templateId, templates, minChars, charPresets, loadTemplates } = useReview()

const toast = inject('toast', null)

const templateOptions = computed(() => [
  { value: null, label: 'AI 自动匹配模板' },
  ...templates.value.map((t) => ({ value: t.id, label: t.name }))
])

const charOptions = computed(() => charPresets.value.map((c) => ({ value: c, label: `${c} 字` })))

function onTemplateChange(v) {
  templateId.value = v
}

function onCharsChange(v) {
  minChars.value = Number(v)
}

// ---- 模板就地增删 ----
const tplBusy = ref(false)

async function removeTemplate(opt) {
  const id = Number(opt?.value)
  if (!id || tplBusy.value) return
  if (
    !(await askConfirm({
      title: '删除模板',
      lines: String(`删除模板「${opt.label}」？`).split('\n'),
      danger: true
    }))
  )
    return
  tplBusy.value = true
  try {
    await workbenchApi.deleteTemplate(id)
    if (templateId.value === id) templateId.value = null
    await loadTemplates()
    toast?.('模板已删除', 'success')
  } catch (e) {
    toast?.('删除失败：' + (e.message || e), 'error')
  } finally {
    tplBusy.value = false
  }
}

/** 新建：名字 + 正文骨架都能填（用户要求「除取名外还要能粘贴内容」）。 */
async function createTemplate({ name, body }) {
  if (tplBusy.value) return
  tplBusy.value = true
  try {
    const r = await workbenchApi.createTemplate({
      name,
      body: body || '',
      description: ''
    })
    const id = r?.template?.id ?? r?.id
    await loadTemplates()
    if (id) templateId.value = Number(id)
    toast?.(`模板「${name}」已添加`, 'success')
  } catch (e) {
    toast?.('添加失败：' + (e.message || e), 'error')
  } finally {
    tplBusy.value = false
  }
}
</script>

<template>
  <div class="create-req">
    <span class="req-label">创作要求</span>

    <!--
      v71v（用户 2026-11-30）：「合并总结涉及不合理，去掉该模块」。

      原来的「合并总结」勾选框依赖两个隐含条件：选中 ≥2 篇、且都在
      `raw_ready`/`ready_to_parse` 白名单里。但选中的素材一旦被 AI 处理过
      就会离开白名单，`selectedIds` 里的 id 随之失效 —— 表现是
      「已选 4 / 2 篇」这种自相矛盾的数字，合并还会静默只取第一条。

      这个功能的收益（把几篇凑成一篇）远小于它带来的认知负担和边界 bug，
      所以整块移除。现在每篇各自生成一篇总结，行为可预测。
    -->

    <!-- v48：模板列表走共享组件（与采集区「排版提示词」同款） -->
    <!-- v71j：可见标签，与下面那个「字数」同款 -->
    <span class="sub-label">模板</span>
    <TemplateListSelect
      class="req-item"
      :model-value="templateId"
      :options="templateOptions"
      placeholder="AI 自动匹配模板"
      width="120px"
      title="按哪个模板排版（不选则让 AI 自己挑）"
      add-label="+ 添加模板"
      name-placeholder="新模板名称"
      body-placeholder="模板正文：粘贴写好的骨架，支持 Markdown 与 {{date}}/{{title}} 占位符"
      @update:model-value="onTemplateChange"
      @delete="removeTemplate"
      @create="createTemplate"
    />

    <!--
      v71j（用户 2026-11-29）：两个下拉前各加一个可见标签。

      截图里只能看到「结构化笔记」「500 字」两个下拉，看不出前者是
      "用哪个模板"、后者是"要多少字" —— 两个控件都得点开才知道是什么。
      标签是**可见的说明**，不是 title 提示（title 要 hover 才出现，等于没有）。
    -->
    <span class="sub-label">字数</span>
    <PopSelect
      class="req-item"
      :model-value="minChars"
      :options="charOptions"
      placeholder="字数"
      width="92px"
      title="目标字数（素材太短时后端会自动下调）"
      @update:model-value="onCharsChange"
    />
  </div>
</template>

<style scoped>
/*
 * 三件套收在一个浅框里。
 *
 * v48：**三个子项的间距必须一致**（用户点名「合并总结、模板和字数模块三者
 * 之间相隔的距离要基本一致」）。之前只有 .create-req 的 gap=10px，
 * 但「合并总结」是 label、模板/字数是 PopSelect（自带内边距与边框），
 * 视觉间隔各不相同 —— 所以这里给每个子项套一层等宽容器，
 * 用同一套 margin 规则控制真正的"块间距"。
 */
/*
 * v52 尺寸精修（用户点名「创作模型和创作要求的高度差挺多」）：
 *   以前：外框 padding 4px + 内部下拉默认 32px → 整块实测约 42px；
 *         而旁边的创作模型外框锁 32px（内部下拉被压到 24px）。两者差 ~10px。
 *   现在：两块外框统一锁 32px、内框下拉统一 26px、正文统一 12px。
 *   纵向不再靠 padding 撑，靠 align-items:center 居中（与 ModelPicker 同法）。
 */
.create-req {
  display: flex;
  align-items: center;
  gap: 0;
  /*
   * v71i（用户 2026-11-29）：「排版有毛病，换行了」。
   *
   * 截图里「创作要求 / 合并总结 / 结构化笔记 / 500 字」这一块整体掉到了
   * 下一行，AI 总结按钮孤零零留在右侧。
   *
   * 根因是这里 `flex-wrap: wrap`：这块内容一旦比可用宽度宽一点点，
   * 浏览器就把**整个子项**折到下一行。而它内部有固定宽度的下拉
   * （模板 120px + 字数 92px + "创作要求"标签 + 合并总结 checkbox），
   * 加上左侧的「创作模型」和右侧「AI 总结」，一行的预算很容易被挤爆。
   *
   * 改成 `nowrap` + 内部控件可收缩：宁可让文字省略，也不整块换行。
   * 固定高度 32px 也要求它不能换行 —— 换行后内容会溢出被裁掉。
   */
  flex-wrap: nowrap;
  min-width: 0;
  height: var(--ctrl-h, 32px);
  padding: 0 10px;
  border-radius: var(--radius-md);
  border: 1px dashed var(--line);
  background: color-mix(in srgb, var(--bg-elevated) 55%, transparent);
  font-size: calc(12px * var(--fs-scale, 1));
}
/* 展开「+添加模板」表单时内部会出现输入框/正文框，
   固定高度会溢出 —— 这时放开高度让内容自适应（收起态仍是精确 32px） */
.create-req:has(.tls-new),
.create-req:has(.mp-add-pop) {
  height: auto;
  min-height: var(--ctrl-h, 32px);
  padding: 4px 10px;
}
/* 内部下拉（模板 / 字数）统一压到紧凑档 26px，与创作模型里的下拉同高 */
/*
 * 内部子项允许收缩，否则 nowrap 会把它们挤出容器。
 *
 * v71s（用户 2026-11-30 截图）：光有 shrink 不够 —— 所有子项都能无限压缩，
 * 结果下拉被压到只剩「AI 自动匹配...」「50...」几个省略号，看不出选了什么。
 * 所以下面再给"有明确宽度意图"的控件兜一个下限。
 */
.create-req > * {
  flex-shrink: 1;
  min-width: 0;
}
/* 带固定 width 的下拉不许被压扁：宁可让最右边的 AI 总结按钮让位 */
.create-req .req-item,
.create-req :deep(.ps) {
  flex: 0 1 auto;
  min-width: 88px;
}
.create-req .req-label {
  flex-shrink: 0;
  white-space: nowrap;
}

.create-req :deep(.ps-trigger) {
  height: var(--ctrl-h-sm, 26px);
}
.req-label {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text-dim);
  flex: none;
  margin-right: 8px;
}
/*
 * v71j：控件前的可见小标签（模板 / 字数）。
 *
 * 尺寸取 11px 而不是 12px —— 它比「创作要求」那个分组标题弱一档
 * （那是本组的名字，这两个只是字段名），但比 `--text-muted` 深一档，
 * 保证在深色主题下也能读出来（11px 用 muted 会糊）。
 *
 * `flex: none` + `nowrap` 是硬要求：这一行是 32px 固定高、`flex-wrap: nowrap`，
 * 标签一旦换行会把内容挤出容器被裁掉。
 */
.sub-label {
  flex: none;
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1;
  color: var(--text-dim);
  white-space: nowrap;
  /* 与它后面的控件贴近（4px），与它前面的元素拉开（由控件的 margin-right 负责） */
  margin-right: 4px;
}
/*
 * v53：三个子项间隔 12→8px。
 * 用户反馈「模板和字数中间隔了好大空隙，把格子都拉宽了」——
 * 原来模板下拉固定 200px（文字只占 ~90px），加上 12px 间隔显空。
 * 现在模板收窄到 150px + 间隔统一 8px，整块从 466px 缩到约 390px。
 */
.req-item {
  margin-right: 8px;
}
.req-item:last-child {
  margin-right: 0;
}

/* v73（遗留项 #19）：父层给了 340px 下限；这里放开换行与高度，
   避免在 720–1180px 区间仍被固定 32px 高度裁掉控件。 */
@media (max-width: 1180px) {
  .create-req {
    flex-wrap: wrap;
    height: auto;
    row-gap: 6px;
  }
}

@media (max-width: 720px) {
  .create-req {
    flex: 1 1 100%;
  }
  .req-item {
    margin-right: 8px;
  }
}
</style>
