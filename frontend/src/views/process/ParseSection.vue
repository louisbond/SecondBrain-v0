<script setup>
/**
 * ① AI 总结（v41 从 ProcessView.vue 拆出；v0.12 重做素材来源；v0.13 独立成卡）。
 *
 * **v0.13（2026-11-18）**：从核准卡里提出来，单独放在核准区域**之前**。
 * 用户原话：「ai总结单拿出来放核准区域之前」。
 *
 * 职责只两件：
 *   1. 决定「拿哪份素材来总结」（选文件 / 粘文字，可多选）
 *   2. 决定「怎么总结」（创作模型、模板、字数档位）并触发生成
 *
 * **不再自己渲染结果正文** —— 结果统一落在核准卡的「AI 总结详情」框里
 * （`RawTextBlock` 可编辑，格式与「原文」框一致）。两处各渲染一份的话，
 * 用户改了一处另一处不动，是老 bug 的根源。现在只有一个编辑面。
 */
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'
import { onDataChanged } from '../../composables/dataSync'
import { settingsApi } from '../../api/client'
import { useReview } from '../../composables/useReview'
import ModelPicker from '../../components/ModelPicker.vue'
import CreateRequirement from './CreateRequirement.vue'
// v73：AI 配置就地内嵌 —— 报「未配置接口」时不必跳到设置页
import SettingsDrawer from '../../components/SettingsDrawer.vue'
import AiChainPanel from '../../components/stats/AiChainPanel.vue'

const toast = inject('toast', null)
/** v57：失败原因是「型号不存在」时，允许一键换成档案里能用的型号。 */
const fixing = ref(false)
/** v73：未配置接口时就地打开配置抽屉 */
const apiConfigOpen = ref(false)

async function autofixModel() {
  fixing.value = true
  try {
    const r = await settingsApi.autofixAiModel()
    if (r.ok) {
      toast?.(`已换成可用模型「${r.model}」，再点一次「AI 总结」即可`, 'success')
    } else {
      toast?.(r.error || '这套接口里没有可用的模型', 'error')
    }
  } catch (e) {
    toast?.('修正失败：' + String(e.detail || e.message || e), 'error')
  } finally {
    fixing.value = false
  }
}

const {
  parsingBusy,
  parseResult,
  runParse,
  sourceMode,
  selectedIds,
  candidates,
  pasteText,
  toggleCandidate,
  selectAllCandidates,
  clearCandidates,
  deletingCandidates,
  deletePickedCandidates,
  loadCandidates
} = useReview()

/** 已选数量：按钮上要能一眼看出「选了几篇」。 */
const pickedCount = computed(() => selectedIds.value.length)

const allPicked = computed(
  () => candidates.value.length > 0 && selectedIds.value.length === candidates.value.length
)

// ---- v46：模板就地增删（用户要求「内部还要有一行添加模板 + 名字右边叉号」）----
/** 删模板：确认后调后端；删的是当前选中项就退回「自动匹配」。 */

/** 新建模板：只填名字，正文留空（正文可以在设置里补）。 */

// ---------------------------------------------------------------- 候选区刷新
//
// v70k（用户 2026-11-23）：「ai总结完的文件要从候选区移到核准区，
// 但候选区的文件还在，而核准区的文件名字又不太对劲」。
//
// 根因：`loadCandidates()` **只在 onMounted 调一次**，之后再没刷新过。
// 于是 AI 总结完成时后端已把状态从 raw_ready 推成 pending_review，
// 候选区那份旧列表却还留着它 —— 同一条数据在候选区和核准区同时出现。
//
// 现在两个触发点：
//   ① 全局数据变化广播（AI 完成、审阅通过、删除都会发）
//   ② 本组件的 parseResult 变化（刚生成的总结 → 立刻重拉）
let offSync = null

onMounted(() => {
  loadCandidates()
  offSync = onDataChanged(() => {
    void loadCandidates()
  })
})

onUnmounted(() => {
  offSync?.()
  offSync = null
})
</script>

<template>
  <!-- ① AI 总结（独立一块，排在核准区之前） -->
  <div class="card parse-card">
    <div class="card-title">
      <span>✎</span> AI 总结
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); font-weight: 400; text-transform: none">
        选素材 → 选模板与字数 → AI 总结，结果落到下方核准区
      </span>
    </div>

    <!-- 来源切换：选文件 / 粘文字 -->
    <div class="row wrap" style="gap: 6px; margin-bottom: 8px">
      <button class="src-tab" :class="{ on: sourceMode === 'file' }" @click="sourceMode = 'file'">
        ▤ 选文件
      </button>
      <button class="src-tab" :class="{ on: sourceMode === 'paste' }" @click="sourceMode = 'paste'">
        ✎ 粘文字
      </button>
      <span class="dim" style="font-size: calc(11px * var(--fs-scale, 1))">
        {{
          sourceMode === 'file'
            ? '从待入库/待手核的素材里挑，可以多选'
            : '把一段文字直接贴进来做 AI 总结'
        }}
      </span>
    </div>

    <!-- 选文件：文件清单 + 全选 -->
    <div v-if="sourceMode === 'file'" class="cand-box">
      <div class="row wrap" style="gap: 6px; margin-bottom: 7px">
        <button class="btn ghost sm" @click="selectAllCandidates">
          {{ allPicked ? '取消全选' : '全选' }}
        </button>
        <!--
          v71s（用户 2026-11-30）：「选择区域去除不完全」。

          原按钮叫「清空」，用户以为会把整个候选区清掉 —— 但它只取消勾选，
          下面的候选列表仍然在。名字和实际行为不符，点完觉得"没生效"。

          改成「取消勾选」，一眼就知道它只影响勾选状态。
          真要删素材用右边的「✕ 删除」。
        -->
        <button
          class="btn ghost sm"
          :disabled="!pickedCount"
          title="只取消勾选，不删除素材"
          @click="clearCandidates"
        >
          取消勾选
        </button>
        <!--
          v70aa（用户 2026-11-25）：「加个【删除】按钮，实现删除功能」。

          注意「清空」只是**取消勾选**、不删任何东西 —— 这两个挨着放容易混淆，
          所以删除用 danger 样式 + 明确文案「✕ 删除」，确认框里会列清
          连带会删掉什么（A 层原文 / 音频 / B 层成品 / 引用它的 C 层笔记）。
        -->
        <button
          class="btn danger sm"
          :disabled="!pickedCount || deletingCandidates"
          :title="pickedCount ? `删除勾选的 ${pickedCount} 条素材` : '先勾选要删除的素材'"
          @click="deletePickedCandidates"
        >
          {{ deletingCandidates ? '删除中…' : '✕ 删除' }}
        </button>
        <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">
          已选 {{ pickedCount }} / {{ candidates.length }} 篇
        </span>
      </div>
      <div class="cand-list">
        <button
          v-for="c in candidates"
          :key="c.id"
          class="cand"
          :class="{ on: selectedIds.includes(c.id) }"
          :title="c.title || ''"
          @click="toggleCandidate(c.id)"
        >
          <span class="cand-box-mark">{{ selectedIds.includes(c.id) ? '☑' : '☐' }}</span>
          {{ c.title || '（无标题）' }}
        </button>
        <div v-if="!candidates.length" class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); padding: 4px 2px">
          没有可选素材 —— 先在采集区采集，并在「审阅」里点「审阅通过」（入 A 层后才会出现在这里）
        </div>
      </div>
    </div>

    <!-- 粘文字 -->
    <div v-else class="cand-box">
      <textarea
        v-model="pasteText"
        rows="5"
        placeholder="把要总结的文字直接贴在这里…（不需要先建成素材）"
      ></textarea>
    </div>

    <div class="row wrap parse-row">
      <!-- 创作模型**位居最左**（用户 2026-11-09，与采集区的提取模型一致） -->
      <ModelPicker kind="create" label="创作模型" />

      <!--
        创作要求（v46 用户要求）：合并总结 + 模板 + 字数**收进一块**，
        紧挨创作模型右侧 —— 这三项都是「要它写成什么样」，
        拆开摆会像三件互不相干的事，还白占一行宽度。
      -->
      <CreateRequirement />

      <!-- 必须显式传 'ai'：直接写 runParse 会把 MouseEvent 当 mode 传进
           payload，后端 pattern="^(ai|local)$" 直接 422（v46 自检发现） -->
      <!-- v68（用户要求）：【AI 总结】固定在这一行的**最右边** -->
      <button class="btn primary parse-run" :disabled="parsingBusy" @click="runParse('ai')">
        <!--
          v70z（用户 2026-11-24）：「【ai总结】按钮不用计数」。
          原来多选 3 篇时按钮写「AI 总结（3 篇）」—— 上面「已选 3/4 篇」
          已经说清了数量，按钮再带一遍是重复；而且数字变化会让按钮宽度
          跳动，视觉上很闹。固定文案。
        -->
        {{ parsingBusy ? '总结中…' : parseResult && !parseResult.ok ? '重新总结' : 'AI 总结' }}
      </button>

      <!--
        v48：**模型档案**与**提示词**两个入口都撤掉（用户要求）：
          · 模型档案 —— 里面的「多套接口档案」只存不用（后端没有任何调用方），
            「笔记风格」也不影响任何产出，「推理强度」与创作模型旁的
            「思考强度」是同一件事的两个入口 —— 整个面板没有独有功能。
          · 提示词 —— 移到采集区「保留音频」那一行，改名「排版提示词」
            （作用是对采集到的文字做基础排版）。
        面向接口提示词（prompts/extract.txt）的编辑入口挪到
        设置 → 常规设置 → 提示词与模板，功能不丢。
      -->
    </div>

    <div v-if="parsingBusy" class="dim" style="margin-top: 6px; font-size: calc(11.5px * var(--fs-scale, 1))">
      正在总结（长内容需要 1–3 分钟）
    </div>
    <!--
      v57：失败提示分两层。
      主行是后端 classify() 给出的**中文可行动**说明（不再把 ark 的 404 JSON
      原样糊在界面上）；原始错误收进「技术细节」折叠，排查时再看。
    -->
    <div v-if="parseResult && !parseResult.ok" class="alert warn" style="margin-top: 8px">
      <div>{{ parseResult.error }}</div>
      <div
        v-if="parseResult.error_code === 'not_configured'"
        class="dim"
        style="margin-top: 4px; font-size: calc(11.5px * var(--fs-scale, 1))"
      >
        <!-- v73：默认两条链都走 API；标签建议等可在提取模型处切回本地。 -->
        默认两条链都走 API，标签建议等可在提取模型处切回本地。
        <button class="btn ghost sm" style="margin-left: 6px" @click="apiConfigOpen = true">
          配置接口
        </button>
      </div>
      <button
        v-if="parseResult.error_code === 'not_found'"
        class="btn ghost sm"
        style="margin-top: 6px"
        :disabled="fixing"
        @click="autofixModel"
      >
        {{ fixing ? '正在挑选可用模型…' : '一键换成可用模型' }}
      </button>
      <details v-if="parseResult.error_raw" style="margin-top: 4px; font-size: calc(11px * var(--fs-scale, 1))">
        <summary class="dim" style="cursor: pointer">技术细节</summary>
        <pre class="mono dim" style="white-space: pre-wrap; margin: 4px 0 0">{{
          parseResult.error_raw
        }}</pre>
      </details>
    </div>
    <div v-if="parseResult && parseResult.ok" class="alert info" style="margin-top: 8px">
      已按模板「{{ parseResult.template?.name }}」总结 {{ parseResult.chars }} 字
      <span v-if="parseResult.matched_by === 'ai'">（AI 自动匹配）</span>
      <span v-if="parseResult.adjusted">
        （素材较短，目标已下调为 {{ parseResult.min_chars }} 字）
      </span>
      <!-- 结果正文统一落在下方核准卡的「AI 总结详情」框（可编辑） -->
      <div class="dim" style="margin-top: 4px; font-size: calc(11.5px * var(--fs-scale, 1))">
        正文已填入下方核准区的「AI 总结详情」，可直接修改。
      </div>
      <!-- 批量：逐篇结果一览 -->
      <div v-if="parseResult.results?.length" class="batch-list">
        <div v-for="(r, i) in parseResult.results" :key="i" class="batch-row">
          <span class="badge" :class="r.ok ? 'ok' : 'danger'">{{ r.ok ? '✓' : '✕' }}</span>
          <span class="dim mono" style="font-size: calc(10.5px * var(--fs-scale, 1))">#{{ r.item_id }}</span>
          <span class="batch-name">{{ r.title || '（无标题）' }}</span>
          <span class="dim" style="font-size: calc(11px * var(--fs-scale, 1))">{{ r.ok ? r.chars + ' 字' : r.error }}</span>
        </div>
      </div>
    </div>

    <!--
      这里**不再渲染**「生成结果」（v45 用户要求）。
      同一份 summaryText 原来在解析段和核准卡各渲染一份 —— 两处长得一样、
      改一处另一处跟着变，用户看到两个「总结」框不知道哪个说了算。
      现在正文只有一个展示/编辑面：下方核准卡的「AI 总结详情」。
      解析段只保留上面的「已生成 N 字」提示与批量逐篇结果一览。
    -->

    <!-- v73：配置抽屉就地打开，URL 不变 —— 用户不用离开加工区 -->
    <SettingsDrawer v-model:open="apiConfigOpen" title="配置 AI 接口" width="760px">
      <AiChainPanel />
    </SettingsDrawer>
  </div>
</template>

<style scoped>
/*
 * v52：这里的 .create-req / .req-label / .tpl-new* 是 v47 把创作要求抽成
 * `CreateRequirement.vue` 之前遗留的样式 —— 模板里早已不用这些类，
 * 但 Vue scoped 会给子组件根元素也打上父组件的 scopeId，于是这些死规则
 * 依然命中 `<CreateRequirement>` 的根节点，与子组件内部的同名规则互相覆盖。
 * 结果就是「创作要求」的实际 padding/border 取决于样式注入顺序，
 * 改子组件样式经常看不到变化。已全部移除，样式归 CreateRequirement 独占。
 */

/* 独立成卡：与核准卡之间留一点间距 */
.parse-card {
  margin-bottom: 10px;
}

/*
 * 解析行：模型 + 模板 + 字数 + 生成键同一行。
 *
 * v71m（用户 2026-11-30）：「空白区域减少一点，【AI 总结】不要换行」。
 *
 * ## 为什么会换行 + 留一大片空白
 *
 * 原来是 `flex-wrap: wrap` + `.parse-run { margin-left: auto }`。这两个组合
 * 起来的效果很坑：
 *
 *   · 行内宽度一不够，`AI 总结` 就被折到**下一行**；
 *   · 折下去之后它是那一行唯一的孩子，而 `margin-left: auto` 会把这行
 *     剩余空间全吃掉 —— 于是它贴在右缘、左边留下**整片空白**；
 *   · 卡片高度被这一行撑高，看起来像"下面空了一大块"。
 *
 * ## 改法
 *
 * `nowrap` + 允许中间那组收缩。宁可让「创作要求」块内的下拉变窄
 * （它自己有 `text-overflow`），也不让按钮单独掉下去。
 * 按钮本身 `flex: none` 钉住，绝不能压它 —— 它是这一行最该看清的。
 */
.parse-row {
  gap: 8px;
  align-items: center;
  flex-wrap: nowrap;
  min-width: 0;
}

/* 中间那块（创作要求）是唯一允许被压缩的：它内部有省略号 */
.parse-row > .create-req {
  flex: 0 1 auto;
  min-width: 0;
}
/* v51 起全局 .btn / 单行输入 / PopSelect / ModelPicker 触发器统一锁 32px
   （--ctrl-h），这里不再需要本地 height 补丁。
   v54：行内 sm 按钮（送到原创区）也纳入同一 32px 带 —— 保持 12px 小字号
   作为主次区分，但高度与主按钮齐平，避免 26px 在一行里"矮半截"。 */
.parse-row .btn.sm {
  height: var(--ctrl-h, 32px);
}

/* v68：【AI 总结】推到本行最右（用户要求）。
 *
 * v71m：容器改成 nowrap 后 `margin-left:auto` 仍然有效（贴右缘），
 * 但要加 `flex: none` —— 否则 it 会被当成可收缩项，在窄屏被压成
 * 一个字宽再换行，正是用户看到的"AI总结换行"。 */
.parse-run {
  margin-left: auto;
  flex: none;
  white-space: nowrap;
}

/* 来源切换小页签：与 check-chip / .btn.sm 同属 26px 紧凑档 */
.src-tab {
  display: inline-flex;
  align-items: center;
  min-height: var(--ctrl-h-sm, 26px);
  padding: 2px 11px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text-dim);
  font-size: calc(12px * var(--fs-scale, 1));
  cursor: pointer;
}
.src-tab.on {
  color: var(--accent);
  border-color: var(--accent-border);
  background: var(--accent-soft);
  font-weight: 600;
}

/* 候选文件盒 */
.cand-box {
  margin-bottom: 9px;
  padding: 9px 11px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--bg-soft, rgba(255, 255, 255, 0.02));
}
.cand-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 92px;
  overflow-y: auto;
}
.cand {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 230px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--bg-elevated);
  color: var(--text-dim);
  font-size: calc(11.5px * var(--fs-scale, 1));
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cand:hover {
  color: var(--text);
}
.cand.on {
  color: var(--accent);
  border-color: var(--accent-border);
  background: var(--accent-soft);
}
.cand-box-mark {
  font-size: calc(11px * var(--fs-scale, 1));
  flex: none;
}
.merge-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  cursor: pointer;
  white-space: nowrap;
}
.merge-toggle input {
  margin: 0;
  accent-color: var(--accent);
}

/* 批量结果一览 */
.batch-list {
  margin-top: 7px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.batch-row {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.batch-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 260px;
}

/*
 * v71ah（用户截图「缩小时布局混乱」）：桌面端 nowrap 是为了不让
 * 「AI 总结」按钮掉下去，但窗口约 900px 时它会把「创作要求」里的
 * 字数下拉压成一条缝。中等宽度改为允许整块折行 —— 宁可多占一行，
 * 也不要控件互相挤压/重叠。
 */
@media (max-width: 1180px) {
  .parse-row {
    flex-wrap: wrap;
    row-gap: 8px;
  }
  .parse-row > .create-req {
    /* v73（遗留项 #19）：380px 是理想宽度，但没有下限 —— 在 720–1180px
       区间被 ModelPicker 挤到 200px 以下，内部两个下拉压成「AI 自动…」「50…」。
       给一个内容最小宽，不够宽就让整块换行，而不是把控件压扁。 */
    flex: 1 1 380px;
    min-width: 340px;
  }
  .parse-run {
    margin-left: auto;
  }
}
</style>
