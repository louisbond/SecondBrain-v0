<script setup>
/**
 * 任务状态页：采集/加工的所有任务在这条流水线上的位置与结果。
 *
 * 从采集区、加工区跳转过来。每条任务显示：阶段、进度、耗时、
 * 失败原因（可读文本）+ 重试按钮。
 */
import { ref, computed, inject, watch } from 'vue'
import { onDataChanged } from '../composables/dataSync'
import { useStatusTasks } from '../composables/useStatusTasks'
import { useRouter, useRoute } from 'vue-router'
import { itemsApi, noteRoute } from '../api/client'
import { useItemActions } from '../composables/useItemActions'
import { requestFocusItem } from '../composables/review/focusRequest'
import { stageForStatus } from '../composables/useGlobalTasks'
import DiagnosticsCard from '../components/settings/DiagnosticsCard.vue'
import TaskRow from '../components/status/TaskRow.vue'

const toast = inject('toast')
const router = useRouter()
const route = useRoute()

const states = ref([])
const stats = ref({})
const loading = ref(false)

/**
 * 「采集完成」里**还在等用户动手**的构成（v71v）。
 *
 * 用户 2026-11-30 截图：那栏写「已完成」，而条目的徽标是
 * 「待你核准」「原文就绪」—— 两个说法打架。
 *
 * 真相是两套语义都对：
 *   · 「采集完成」= 任务执行完了（转写跑完 / 抓取成功）
 *   · 徽标        = 业务下一步是什么（等你审阅 / 等你核准）
 *
 * 所以副标题不能只报一个「待审阅」，要把三条待办都摊开，
 * 用户才不会以为"已完成 = 没我事"。
 */
const pendingBreakdown = computed(() => {
  const by = stats.value.by_status || {}
  const wait = Number(by.extracted || 0) // 待审阅（未入 A 层）
  const todo = Number(by.raw_ready || 0) + Number(by.ready_to_parse || 0) // 待加工
  const hand = Number(by.pending_review || 0) // 待手核（已在 A 层，等核准）
  const parts = []
  if (wait) parts.push(`${wait} 待审阅`)
  if (todo) parts.push(`${todo} 待加工`)
  if (hand) parts.push(`${hand} 待手核`)
  return parts.join(' · ')
})

// v33：从采集区的状态条点某个状态跳过来时带 ?filter=done，
// 落地就该是那一类，不用再手动点一次筛选。
const VALID_FILTERS = ['all', 'run', 'wait', 'done', 'fail']
const filter = ref(
  VALID_FILTERS.includes(String(route.query.filter || '')) ? String(route.query.filter) : 'all'
)

// 停留在本页时再点别的状态（例如从侧边栏）也要跟着变
watch(
  () => route.query.filter,
  (v) => {
    const f = String(v || '')
    if (VALID_FILTERS.includes(f)) filter.value = f
  }
)

const filtered = computed(() => {
  if (filter.value === 'all') return states.value
  return states.value.filter((i) => i.state === filter.value)
})

const FILTERS = [
  { id: 'all', label: '全部' },
  { id: 'run', label: '进行中' },
  { id: 'wait', label: '等待' },
  { id: 'done', label: '采集完成' },
  { id: 'fail', label: '失败' }
]

/**
 * 来源一行文字。
 *
 * 原来直接铺 `platform` 与 `source_url`：速记条目会显示
 * `quick_note · quicknote:2026-11-16T09:28:00:305461ee` —— 内部平台码
 * 与内部 scheme，用户既看不懂也不知道它跟"速记"是同一件事。
 * 现在只把**真实链接**显示出来，内部来源换成人话。
 */

// 加载/重试 + 「别处删了立刻刷新」的订阅都在 useStatusTasks（本文件有 500 行棘轮）
const { load, retry } = useStatusTasks({
  states,
  stats,
  loading,
  toast,
  onDataChanged
})

// ---- 行内编辑 / 删除（逻辑拆到 useItemActions，避免本文件超 500 行）----
const { editing, editTitle, editSummary, editBusy, removing, openEdit, saveEdit, removeItem } =
  useItemActions(toast, load)

const filling = ref(null)
const fillText = ref('')
const fillBusy = ref(false)

// v0.7.9：本地视频 → 口播台词。不依赖解析服务/分享链接/Cookie，最可靠的一条路。
const fileInput = ref(null)
const uploadTarget = ref(null)
const uploading = ref(false)

// v0.7.9：口播台词靠「上传视频 → 本机转写」。
// 只要有还没有 ASR 结果的视频类条目就显示入口 —— 不只是失败条目：
// 抖音/快手本地适配器「成功」时拿到的也常只是标题+简介，同样需要转写。
// 注意不能拿 item.state 判断「在跑」：那是 STAGE_MAP 的配色（extracted 也是 run），
// 真在跑要看 job.state。

// v0.8：听音频核对。文本丢了语气/停顿/重音，要确认「他到底是什么意思」
// 只能听原声。展开后在行内嵌播放器 + 带时间码的分段。
const listening = ref(null)
function toggleListen(id) {
  listening.value = listening.value === id ? null : id
}

function pickMedia(id) {
  uploadTarget.value = id
  fileInput.value?.click()
}

async function onMediaChosen(e) {
  const file = e.target.files?.[0]
  e.target.value = ''
  const id = uploadTarget.value
  if (!file || !id) return
  uploading.value = true
  try {
    const r = await itemsApi.uploadMedia(id, file)
    toast(r.message || '已排队转写', 'success', 6000)
    await load()
  } catch (err) {
    toast('上传失败：' + err.message, 'error')
  } finally {
    uploading.value = false
    uploadTarget.value = null
  }
}

function openFill(item) {
  filling.value = item.id
  fillText.value = ''
}

async function submitFill(id) {
  if (!fillText.value.trim()) {
    toast('先粘贴文案', 'warn')
    return
  }
  fillBusy.value = true
  try {
    await itemsApi.manualFill(id, fillText.value.trim())
    toast('已补充文案并重新入库', 'success')
    filling.value = null
    fillText.value = ''
    await load()
  } catch (e) {
    toast('补充失败：' + e.message, 'error')
  } finally {
    fillBusy.value = false
  }
}

/**
 * 点一条任务 → 跳到能处理它的地方（v71j 重写跳转规则）。
 *
 * ## 以前为什么"跳错了"
 *
 * 只按**路径**分流：vault 里有正式路径就开笔记，否则一律 `/workbench`。
 * 于是任务栏和「全部任务」对同一批数据去两个地方：
 *
 *   任务栏点「待加工」(raw_ready) → /process
 *   全部任务点一条 raw_ready      → /workbench   ← 用户说的"跳错"
 *
 * ## 现在
 *
 * 先 `requestFocusItem`，再问 `stageForStatus()` —— 它从 `STAGES` 派生，
 * 与任务栏**同一张表**，不可能再分家。有归属就按那组的 `to`/`filter` 跳；
 * 没有归属（已入库的 reviewed 等）才回落按路径开笔记。
 *
 * 为什么"有归属"优先于"有路径"：`pending_review` 的条目可能已经有
 * _reports 里的中间产物路径，但用户意图是"去处理它"，不是"读那个中间文件"。
 *
 * 为什么 focus 放在分流**之前**：这是 v70bd 的约定（点 A 必须看到 A）。
 * 以前只在 /workbench 分支调，于是点「待加工」会落到加工区默认选中别的。
 * 消费方拿不到这条时会自己忽略并回落，所以对目标页不消费它的场景无害。
 */
function openItem(item) {
  const path = String(item.processed_path || item.inbox_path || '')
  const m = path ? path.match(/(01_Inbox|02_Processed|03_Notes|99_Archive|_reports)[\\/]/) : null

  requestFocusItem(item.id)

  const stage = stageForStatus(item.status)
  if (stage) {
    const target = stage.filter
      ? { path: stage.to, query: { filter: stage.filter } }
      : { path: stage.to }
    return void router.push(target)
  }
  if (!m) return void router.push('/workbench')
  router.push(noteRoute(path.slice(path.indexOf(m[1]))))
}

// 挂载即拉一次 + 5 秒轮询 + 数据变化订阅，全在 composable 里
</script>

<template>
  <div class="status-page">
    <!-- 统计条 -->
    <div class="card">
      <div class="stat-row">
        <div class="stat">
          <div class="num">{{ stats.total || 0 }}</div>
          <div class="dim">全部</div>
        </div>
        <div class="stat">
          <div class="num accent">{{ stats.running || 0 }}</div>
          <div class="dim">进行中</div>
        </div>
        <div class="stat">
          <div class="num">{{ stats.wait || 0 }}</div>
          <div class="dim">等待</div>
        </div>
        <!--
          v70i（用户 2026-11-23）：「转写完成的应该和 AI 总结完成的一样放在
          【已完成】，而不是【等待】」。

          所以这里**只保留状态四分类**：等待=排队中，进行中=正在跑，
          已完成=成功结束（含"转写完成·待审阅"），失败=任意环节中断。
          「待审阅」不再单独占一栏 —— 它是业务待办，用副标题挂在「已完成」下面。
        -->
        <div class="stat">
          <div class="num ok">{{ stats.done || 0 }}</div>
          <!--
            v71v（用户 2026-11-30 截图）：「状态显示对不上」。

            截图里 6 条都挂在「已完成」筛选下，可徽标却写
            「待你核准」「原文就绪」—— 看起来自相矛盾。

            其实两套语义都对，只是**没人告诉用户**：
              · 这里的「已完成」= **任务执行完了**（转写跑完/抓取成功）
              · 徽标写的是**业务下一步**（还等你审阅/核准）

            所以栏名改成「采集完成」，副标题把"其中多少条还在等你"说全
            （原来只有"待审阅"一项，待加工/待手核根本看不见）。
          -->
          <div class="dim">采集完成</div>
          <div v-if="pendingBreakdown" class="sub dim">其中 {{ pendingBreakdown }}</div>
        </div>
        <div class="stat">
          <div class="num danger">{{ stats.fail || 0 }}</div>
          <div class="dim">失败</div>
        </div>
        <div class="spacer" style="flex: 1"></div>
        <div class="dim mono" style="align-self: center">
          <!--
          v31：进度只统计**未完成**的条目（后端已改）。
          全都完成了显示「已全部完成」，比一个孤零零的 100% 清楚。

          v71：`avg_progress` 是**队列平均**，不是"某条任务做到哪了"——
          旧文案「进行中进度 45%」读起来像是在说某一条。
          这正是用户报「界面 50%、库里 43%」那个矛盾的来源之一：
          两个数都是真的，但说的是不同的事，而界面上没写清楚。
          现在标签里明确写出「队列平均」，并说明它是几条的平均。
        -->
          {{
            stats.pending
              ? `进行中 ${stats.running || 0} 条 · 队列平均 ${Math.round((stats.avg_progress || 0) * 100)}%`
              : stats.total
                ? '已全部完成'
                : '暂无任务'
          }}
        </div>
        <button class="btn ghost sm" :disabled="loading" @click="load">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <!-- 筛选 + 列表 -->
    <div class="card">
      <div class="tabs" style="margin-bottom: 10px">
        <button
          v-for="f in FILTERS"
          :key="f.id"
          class="tab"
          :class="{ active: filter === f.id }"
          @click="filter = f.id"
        >
          {{ f.label }}
        </button>
      </div>

      <TaskRow
        v-for="item in filtered"
        :key="item.id"
        :item="item"
        :editing="editing"
        :listening="listening"
        :filling="filling"
        :removing="removing"
        :uploading="uploading"
        :upload-target="uploadTarget"
        :fill-text="fillText"
        :fill-busy="fillBusy"
        :edit-title="editTitle"
        :edit-summary="editSummary"
        :edit-busy="editBusy"
        @open="openItem"
        @toggle-listen="toggleListen"
        @open-fill="openFill"
        @submit-fill="submitFill"
        @cancel-fill="filling = null"
        @pick-media="pickMedia"
        @retry="retry"
        @open-edit="openEdit"
        @cancel-edit="editing = null"
        @save-edit="saveEdit"
        @remove="removeItem"
        @update:fill-text="fillText = $event"
        @update:edit-title="editTitle = $event"
        @update:edit-summary="editSummary = $event"
      />

      <input
        ref="fileInput"
        type="file"
        accept="video/*,audio/*,.mp4,.m4a,.mp3,.webm,.mov,.wav,.flv,.mkv,.aac"
        style="display: none"
        @change="onMediaChosen"
      />

      <div v-if="!filtered.length" class="empty" style="padding: 24px 8px">
        <div class="icon">≡</div>
        <div>{{ filter === 'all' ? '还没有任务' : '这一类暂时没有' }}</div>
      </div>

      <!--
        v68（用户要求）：「【异常日志】移动到【失败】中的页面」。
        以前挂在加工区（看着像"加工才需要日志"），但失败条目分散在各处，
        真正的排查入口应该是这里 —— 失败视图本身就是"哪儿出错了"的页面。
      -->
      <DiagnosticsCard v-if="filter === 'fail'" compact />
    </div>
  </div>
</template>

<style scoped>
.status-page {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.stat-row {
  display: flex;
  gap: 26px;
  align-items: stretch;
}
.stat .num {
  font-size: calc(22px * var(--fs-scale, 1));
  font-weight: 650;
}
.stat .num.accent {
  color: var(--accent);
}
.stat .num.ok {
  color: var(--ok, #35c48e);
}
.stat .num.danger {
  color: var(--danger);
}
/* v70i：已完成下面的业务副标题（"其中 N 条待审阅"） */
.stat .sub {
  font-size: calc(10px * var(--fs-scale, 1));
  margin-top: 1px;
  line-height: 1.2;
}
.task-item {
  display: flex;
  gap: 10px;
  padding: 9px 6px;
  border-top: 1px solid var(--line);
  cursor: pointer;
}
.task-item:first-of-type {
  border-top: none;
}
.task-item:hover {
  background: var(--bg-hover);
  border-radius: var(--radius-md);
}
.danger-text {
  color: var(--danger);
}
.progress-track {
  height: 4px;
  border-radius: 2px;
  background: var(--bg-hover);
  overflow: hidden;
  max-width: 320px;
}
.progress-bar {
  height: 100%;
  background: var(--accent);
  border-radius: 2px;
  transition: width 0.4s;
}
.progress-bar.fail {
  background: var(--danger);
}
.fill-box {
  padding: 10px 12px 12px;
  margin: 0 0 8px;
  border-radius: var(--radius-md);
  background: var(--bg-elevated, rgba(255, 255, 255, 0.03));
  border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
}
.fill-box textarea {
  width: 100%;
  box-sizing: border-box;
  line-height: 1.6;
}

.edit-box {
  padding: 10px 12px 12px;
  margin: 0 0 8px;
  border-radius: var(--radius-md);
  background: var(--bg-elevated, rgba(255, 255, 255, 0.03));
  border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
}
.edit-box label {
  display: block;
  font-size: calc(11.5px * var(--fs-scale, 1));
  margin-bottom: 4px;
}
.edit-box input,
.edit-box textarea {
  width: 100%;
  box-sizing: border-box;
  line-height: 1.6;
}
.edit-box textarea {
  resize: vertical;
}

/* 进度条下面那句「识别语音 3/13 段 · 预计还需 1m40s」 */
.stage-text {
  margin-top: 4px;
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1.5;
}

/* v71：卡住告警。
   用告警黄而不是危险红 —— 这条**没有失败**，只是没在动；
   红会让人以为数据坏了，黄表达"需要你看一眼"。 */
.stall-text {
  margin-top: 4px;
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1.5;
  font-weight: 600;
  color: var(--warn);
  font-variant-numeric: tabular-nums;
}

/* 卡住时的重试按钮：描边用告警色，与普通「重试」（失败态用 ghost 默认色）
   区分 —— 一条是"重新来一次"，一条是"它可能根本没在动"。 */
.stall-btn {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 45%, transparent);
}
.stall-btn:hover:not(:disabled) {
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 12%, transparent);
}

/* 听音频的展开区，和 fill-box 保持同一套视觉 */
.listen-box {
  padding: 10px 12px 12px;
  margin: 0 0 8px;
  border-radius: var(--radius-md);
  background: var(--bg-elevated, rgba(255, 255, 255, 0.03));
  border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
}

/* 手机上三个按钮挤在右侧会把标题压成两三行，改到正文下方整行排开 */
@media (max-width: 720px) {
  .task-item {
    flex-wrap: wrap;
  }
  .task-item > .row.wrap {
    width: 100%;
    justify-content: flex-start;
    align-self: stretch;
  }
}
</style>
