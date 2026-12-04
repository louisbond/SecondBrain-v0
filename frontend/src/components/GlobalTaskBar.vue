<script setup>
/**
 * 全局任务条（置顶，常驻）。
 *
 * 为什么放在 App 壳里而不是采集区：任务状态是**全局**的 ——
 * 采集区只看到采集那一段，加工/原创/看板上同样需要知道
 * 「后台还有几条在跑、几条等我处理、有没有失败」。
 *
 * 数据全部来自 useGlobalTasks（单例轮询），组件本身不打接口。
 * 空闲时也不隐藏：隐藏会让人以为坏了，明确显示「空闲」+ 库中总条数。
 *
 * v0.12（2026-11-18）：七组 + hover 展开浮层。
 *   · 分组：等待 / 采集中 / 待审阅 / 待加工 / 加工中 / 待手核 / 失败
 *   · 鼠标悬停某组 → 向下展开浮层（TaskGroupPop），最多 3 条 + 滚轮滚动
 *   · 浮层里的 ✕：非失败组 = 终止，失败组 = 删除（另有 ↻ 重试）
 */
import { computed, inject, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useGlobalTasks } from '../composables/useGlobalTasks'
import { deleteItem, retryItem } from '../composables/useTaskActions'
import { askConfirm } from '../composables/useConfirm'
import { useQuickRestart } from '../composables/useQuickRestart'
import TaskGroupPop from './TaskGroupPop.vue'
import StageRuler from './StageRuler.vue'
import UncategorizedChip from './UncategorizedChip.vue'

const router = useRouter()
const toast = inject('toast', () => {})

// v71aq：按钮外观不改，点击行为换成快速重启（实现见 composables/useQuickRestart.js）
const {
  stats,
  chips,
  activeText,
  elapsedText,
  etaText,
  busy,
  pct,
  isRunning,
  capacity,
  stage,
  stages,
  itemsOf,
  activeItem,
  stalled,
  stallHint,
  refresh
} = useGlobalTasks()

/** 当前展开浮层的分组 key（null = 都没展开）。 */
const openKey = ref(null)

/**
 * 未归类的笔记数。
 *
 * 口径在服务端算（notes 里没有分区关联 + 未归档），
 * 跟着 stats 一起轮询，界面上不用再打一个接口。
 */
const uncatCount = () => Number(stats.value?.uncategorized || 0)

/**
 * 只保留**计数非零**的分组（v71s，用户 2026-11-30）。
 *
 * 用户截图：「看起来毛病很多」——任务栏一行挤 7 个分组，其中
 * 「0 等待 / 0 未归类 / 0 失败」是纯噪音，把真正有内容的挤得看不出重点。
 *
 * 失败组也一起隐藏：0 失败是常态，天天显示会让人以为要盯着它；
 * 真出问题时它带数字出现，那时才值得醒目。
 *
 * 全 0 时回退显示完整分组，否则任务栏空掉、看起来像坏了。
 */
const visibleChips = computed(() => {
  const nonZero = chips.value.filter((c) => Number(c.count) > 0)
  // v73（#21）：非零也可能 5–7 组，最多 4 组，其余走「全部任务」入口
  return nonZero.length ? nonZero.slice(0, 4) : chips.value.slice(0, 4)
})

/**
 * 悬停展开。
 *
 * 用「延迟关闭」而不是纯 CSS `:hover`：浮层里有按钮要点击，
 * 鼠标从标签移到浮层的路上不能收起（中间有几像素间隙）。
 */
let closeTimer = null

function openPop(key) {
  if (closeTimer) {
    clearTimeout(closeTimer)
    closeTimer = null
  }
  openKey.value = key
}

function scheduleClose() {
  if (closeTimer) clearTimeout(closeTimer)
  closeTimer = setTimeout(() => {
    openKey.value = null
    closeTimer = null
  }, 180)
}

// v73：手机没有 hover —— 点 chip 也能开/关浮层（保留 mouseenter 兼容桌面）
function togglePop(key) {
  if (openKey.value === key) openKey.value = null
  else openPop(key)
}

const total = () => Number(stats.value?.total || 0)

/**
 * 分组悬停提示（v70）。
 *
 * 「采集中」这一组要特别说明**转写是串行排队**的 ——
 * 用户看到 5 条「采集中」会以为 5 个并行在转，实际上 ASR 池只有 1 个 worker，
 * 其余在等。把这个事实写进 title，比在界面上加一个"排队中"子分组更省地方，
 * 也不会因为屏幕窄被裁掉。
 */
function chipTitle(c) {
  if (!c.count) return `没有${c.label}的任务`
  const base = `${c.label} ${c.count} 条 · 点击查看文件`
  if (c.key === 'collecting') {
    const cap = capacity.value || { asr: 1 }
    return `${base}\n语音转写是排队执行（同时最多 ${cap.asr} 个），其余在等待`
  }
  if (c.key === 'pending') return `${base}\n与审阅区同源：含抓取失败，审阅通过即减`
  return base
}

/** 某组是否处于「正在跑」状态（呼吸点）。 */
function isBusyStage(key) {
  const c = chips.value.find((x) => x.key === key)
  return c ? isRunning(key, c.count) : false
}

/**
 * 卡住时那颗出口按钮的忙碌态。
 *
 * 用户实测（2026-11-27）：一条转写卡了 3.5 小时，界面上**只有不断增长的
 * 计时器，没有任何可点的出口**。这里补两个：↻ 重试、✕ 清除。
 *
 * 为什么放在任务条而不是只放状态页：任务条是**所有页面**都看得到的那一行，
 * 卡住的任务正是"我一直在盯着它"的那条 —— 出口必须在视线里。
 */
const stalledBusy = ref('')

const { quickRestart } = useQuickRestart({
  getActiveItem: () => activeItem.value,
  busy: stalledBusy,
  retryItem,
  refresh,
  toast
})

/** v73：刷新只读，不再 requeue；重启挪到卡顿告警的 ↻ 重试按钮 */
function onRefreshClick() {
  refresh()
}
async function onRetryStalled() {
  await quickRestart()
}

/**
 * 清除这条（含原文/音频/成品，进回收站）。
 *
 * 用 askConfirm 而不是 window.confirm：深色主题里原生弹窗是浅色方块 +
 * 标题显示 localhost，与任务条这种"随手点一下"的位置不搭，而且
 * 它显示不了多行清单（这里要列出将删除什么）。
 */
async function onRemoveStalled() {
  const it = activeItem.value
  if (!it || stalledBusy.value) return
  const okGo = await askConfirm({
    title: '清除这条任务',
    lines: [
      `「${it.title || '未命名'}」`,
      '先停止正在跑的任务，再删除条目、A 层原文、归档音频与成品。',
      '已入库的笔记保留；删除项进回收站，30 天内可恢复。'
    ],
    okText: '清除',
    danger: true
  })
  if (!okGo) return
  stalledBusy.value = 'remove'
  try {
    const r = await deleteItem(it)
    toast(r.message, r.ok ? 'success' : 'error', 6000)
    if (r.ok) refresh()
  } finally {
    stalledBusy.value = ''
  }
}
</script>

<template>
  <div class="gtb" :class="{ 'gtb--busy': busy }">
    <span class="gtb-lead">
      <span class="gtb-dot" :class="{ on: busy }"></span>
      任务
    </span>

    <!--
      分组成员。每组是一个「相对定位容器」：浮层绝对定位在它下方。
      @mouseenter/@mouseleave 负责展开与延迟收起。

      「未归类」插在「失败」之前（v45/v47 用户要求）：
      它虽然在数据源上是笔记（notes）而不是 items.status，但视觉与交互
      必须和左右相邻分组成一列，不能单独浮在右侧。
    -->
    <!--
      v69k：给计数区包一层 `.gtb-chips`。
      目的：手机上 8 个状态计数在 390px 一行放不下，外层 `overflow: hidden`
      会把右边几个直接**裁掉**（实测 gtb-refresh 的 right=405 > 390），
      表现是"看到一半就没了"且没有滚动条。
      包一层之后手机端可以给它 `overflow-x: auto` 变成横向滚动 ——
      用户知道右边还有，能划过去。桌面端这层是 `display: contents`，
      布局完全不变（不影响原来的 flex 排布）。
    -->
    <div class="gtb-chips">
      <!--
        未归类（v71s 改成独立渲染）。原来挂在 `c.key === 'failed'` 的 v-if 里，
        但 0 值分组现在会被隐藏，失败组没了它也跟着不显示 ——
        而未归类有值时恰恰最该被看到。
      -->
      <UncategorizedChip v-if="uncatCount() > 0" :count="uncatCount()" />

      <template v-for="c in visibleChips" :key="c.key">
        <div class="gtb-cell" @mouseenter="openPop(c.key)" @mouseleave="scheduleClose">
          <button
            class="gtb-chip"
            :class="[`is-${c.key}`, { zero: !c.count, running: isBusyStage(c.key) }]"
            :title="chipTitle(c)"
            @click="togglePop(c.key)"
          >
            <span class="gtb-num">{{ c.count }}</span>
            <span class="gtb-label">{{ c.label }}</span>
          </button>

          <TaskGroupPop
            v-if="openKey === c.key"
            :stage-key="c.key"
            :label="c.label"
            :items="itemsOf(c.key)"
            @mouseenter="openPop(c.key)"
            @mouseleave="scheduleClose"
          />
        </div>
      </template>
    </div>

    <!-- 正在做什么：一眼能看到"它还在动"，不用跳去状态页 -->
    <template v-if="activeText">
      <span class="gtb-sep"></span>
      <span class="gtb-active" :title="activeText">{{ activeText }}</span>
      <!--
        v71：`pct` 可能是 null（拿不到可信进度）。
        这时**不画进度条也不给数字**，只在旁边写「进行中」——
        编一个百分比（比如退回队列平均值）正是 50%-vs-43% 那个 bug 的来源。
      -->
      <template v-if="pct !== null">
        <span class="gtb-track"><span class="gtb-bar" :style="{ width: pct + '%' }" /></span>
        <span class="gtb-pct">{{ pct }}%</span>
      </template>
      <span v-else class="gtb-nopct" title="这条任务还没上报进度（不是卡住了，是暂时算不出百分比）">
        进行中
      </span>
      <!-- v68：任务计时（等宽数字，避免秒数跳动时宽度抖动） -->
      <span v-if="elapsedText" class="gtb-timer" title="这次任务已用时长">⏱ {{ elapsedText }}</span>
      <span v-if="etaText" class="gtb-eta" title="后端预计剩余时间（不是本地估算）"
        >还需 {{ etaText }}</span
      >
      <!-- 阶段刻度尺：六道工序一眼看完，当前那段高亮（发丝线 + 等宽标签） -->
      <StageRuler :stages="stages" :index="stage.index" :label="stage.label" />

      <!--
        v71 视觉调整（交付总监实测截图后改）：卡住提示原来只是三个裸元素排在
        行尾，与「刷新 / 全部任务」挤在一起、11px 小字、无底色 —— 截图里几乎
        看不见。而这正是用户最需要看见的那条信息（"它在卡着，你可以救我"）。

        现在：整块包进 `.gtb-stallbox`，给它自己的底色与左边界，成为任务条上
        一个**独立的告警区块**，而不是行尾的散装文字。
      -->

      <!--
        v71（用户实测 2026-11-27）：一条转写卡了 3.5 小时，界面只有秒数在涨。

        根因是**没有任何一处读 `jobs.updated_at`** —— 它一直在库里更新，
        后端也早就透出来了，但界面只认 `created_at` 算出来的 elapsed_s
        （那个值在 reclaim 重试时会继承上一次，越滚越大且永远不停）。

        现在两条信息分开表达，各自说真话：
          · ⏱ 3:29:10        = 这个任务一共被养了多久（不断涨，正常）
          · ⚠ 已 34 分钟没有进展 = 上一次进展是多久前（>=10 分钟才出现）

        右侧给两个出口。不是"建议你去某页操作"，是就地能点。
      -->
      <span
        v-if="stalled"
        class="gtb-stallbox"
        :title="`${stallHint}（任务已跑很久但库里的进展时间没再更新）`"
      >
        <span class="gtb-stall">⚠ {{ stallHint }}</span>
        <button
          class="gtb-fix"
          :disabled="!!stalledBusy"
          title="停掉当前这次并重新排队（会从抓取/转写重新开始）"
          @click="onRetryStalled"
        >
          {{ stalledBusy === 'retry' ? '重试中…' : '↻ 重试' }}
        </button>
        <button
          class="gtb-fix danger"
          :disabled="!!stalledBusy"
          title="停止并删除这一条（含原文与音频，进回收站可恢复）"
          @click="onRemoveStalled"
        >
          {{ stalledBusy === 'remove' ? '清除中…' : '✕ 清除' }}
        </button>
      </span>
    </template>

    <!--
      v70i（用户 2026-11-23）：「文件数目对不上」。
      这里原来写「库中共 N 条」，容易被读成"知识库里有多少篇笔记"，
      而它实际是**采集队列的条目总数**（/api/collect/stats.total）。

      v71t（用户 2026-11-30 第二次截图）：原来还带了「（3 条待审阅）」，
      可左边已经有一个「3 待审阅」的 chip —— 同一个数一行里说两遍。
      只在空闲态（没有任何 chip）才需要这段文字，那时它已经在说明
      "总共有几条"，再加待审阅就是废话。所以只留总数。
    -->
    <span v-else class="gtb-idle"> 采集队列共 {{ total() }} 条 </span>

    <div class="spacer"></div>

    <!-- v67：去掉「⟳ 3s」读秒，改手动刷新 -->
    <!-- v73：刷新恢复字面语义（只读），重启挪到卡顿告警里的 ↻ 重试 -->
    <button
      class="gtb-refresh"
      title="只重新拉取最新状态，不改任务、不重新排队"
      @click="onRefreshClick"
    >
      ⟳ 刷新
    </button>
    <button class="gtb-more" title="打开任务状态页" @click="router.push('/status')">
      全部任务
    </button>
  </div>
</template>

<style scoped>
/* 计数区的包裹层（v69k）。
   桌面端 `display: contents` —— 让里面的 chip 直接参与 .gtb 的 flex 布局，
   与加这层之前**完全一致**（不引入额外的盒模型/间距）。
   手机端（720px 断点，见 assets/main.css）改成 `overflow-x: auto`，
   让放不下的计数横向滚动，而不是被外层裁掉。 */
.gtb-chips {
  display: contents;
}

.gtb {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  flex: none;
  padding: 6px 16px;
  min-height: 38px;
  /* v0.12：改成**卡片**并与内容区对齐。
     原来它是一条贴满宽度的细条（border-bottom 分隔），
     采集区顶部就空出一大块（用户：「顶部的采集区格子的中间空很多」）。
     现在它左右各留 20px（与 .content 的 padding 一致），
     圆角 + 边框 + 面板底色 —— 视觉上就是内容区的**第一张卡片**，
     正好填上那个空位。位置仍是全局的：所有页面共享这一条。 */
  margin: 12px 20px 0;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-panel);
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  transition: background 0.2s ease;
}

/* 有任务在跑时整条微微提亮：余光就能判断"还在动" */
.gtb--busy {
  background: color-mix(in srgb, var(--accent, #7c6cf0) 7%, var(--bg-panel));
}

.gtb-lead {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: var(--text);
  letter-spacing: 0.02em;
  flex: none;
}

.gtb-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--border);
  flex: none;
}

.gtb-dot.on {
  background: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent, #7c6cf0) 22%, transparent);
  animation: gtb-pulse 1.6s ease-in-out infinite;
}

/* 分组容器：浮层相对它定位 */
.gtb-cell {
  position: relative;
  flex: none;
}

.gtb-chip {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(11.5px * var(--fs-scale, 1));
  white-space: nowrap;
  flex: none;
}

.gtb-chip:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--text);
}

/* 计数为 0 的阶段不隐藏，只压暗 —— 让"确实没有"和"没显示"区分开。
   压到 0.42 时整条在深色主题下几乎看不见，提到 0.55 仍明显弱于有色标签。 */
.gtb-chip.zero {
  opacity: 0.55;
  cursor: default;
}

.gtb-num {
  font-variant-numeric: tabular-nums;
  font-weight: 650;
  color: var(--text);
}

.gtb-chip.is-failed:not(.zero) {
  border-color: var(--danger);
}
.gtb-chip.is-failed:not(.zero) .gtb-num {
  color: var(--danger);
}

.gtb-chip.is-todo:not(.zero),
.gtb-chip.is-pending:not(.zero),
.gtb-chip.is-review:not(.zero) {
  border-color: var(--warn);
}
.gtb-chip.is-todo:not(.zero) .gtb-num,
.gtb-chip.is-pending:not(.zero) .gtb-num,
.gtb-chip.is-review:not(.zero) .gtb-num {
  color: var(--warn);
}

.gtb-chip.is-collecting:not(.zero),
.gtb-chip.is-ai:not(.zero) {
  border-color: var(--accent);
}
.gtb-chip.is-collecting:not(.zero) .gtb-num,
.gtb-chip.is-ai:not(.zero) .gtb-num {
  color: var(--accent);
}

/* 等待组（排队等采集，v70f 由「空闲」改名）：中性蓝，不用告警色 */
.gtb-chip.is-idle:not(.zero) {
  border-color: var(--border-light);
}
.gtb-chip.is-idle:not(.zero) .gtb-num {
  color: var(--text-muted);
}

/* 正在跑的阶段：数字前的呼吸点 */
.gtb-chip.running::before {
  content: '';
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent);
  align-self: center;
  animation: gtb-pulse 1.2s ease-in-out infinite;
}

.gtb-sep {
  width: 1px;
  height: 12px;
  background: var(--border);
  flex: none;
}

.gtb-active {
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  flex: 0 1 auto;
}

.gtb-track {
  flex: 0 0 72px;
  height: 4px;
  border-radius: var(--radius-xs);
  background: var(--border);
  overflow: hidden;
}

.gtb-bar {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.5s ease;
}

.gtb-timer,
.gtb-eta {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  flex: none;
}

/* v71：卡住提示。
   用告警色而不是危险色 —— 这条**没有失败**，只是在等着，红会让人以为坏了。
   与「采集中」的强调色也区分开：那个是"在动"，这个恰恰是"没在动"。 */
/* 卡住块：独立告警区块，不是行尾散装文字。
   实测截图里原来的裸 span 与「刷新/全部任务」同色同字号，几乎看不见。 */
.gtb-stallbox {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 4px 2px 8px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--warn) 45%, transparent);
  background: color-mix(in srgb, var(--warn) 12%, transparent);
  flex: none;
  white-space: nowrap;
}
.gtb-stall {
  font-size: calc(11.5px * var(--fs-scale, 1));
  font-weight: 700;
  color: var(--warn);
  white-space: nowrap;
  flex: none;
  font-variant-numeric: tabular-nums;
}

/* 卡住时的出口按钮。
   尺寸跟着任务条走（而不是全局 .btn）：这一行是 38px 高的紧凑条，
   32px 的标准按钮会把整条顶高。 */
.gtb-fix {
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--warn);
  background: color-mix(in srgb, var(--warn) 18%, transparent);
  color: var(--warn);
  font-family: inherit;
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1.4;
  cursor: pointer;
  white-space: nowrap;
  flex: none;
}
.gtb-fix:hover:not(:disabled) {
  background: color-mix(in srgb, var(--warn) 14%, transparent);
}
.gtb-fix.danger {
  border-color: var(--danger);
  color: var(--danger);
}
.gtb-fix.danger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--danger) 14%, transparent);
}
.gtb-fix:disabled {
  opacity: 0.5;
  cursor: default;
}

.gtb-pct {
  font-variant-numeric: tabular-nums;
  opacity: 0.75;
  flex: none;
}

/* 进度算不出来时的替代文案（v71）。
   比百分比淡一档：它只是"还在跑"的确认，不是信息量。 */
.gtb-nopct {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  opacity: 0.85;
  white-space: nowrap;
  flex: none;
}

.gtb-idle {
  opacity: 0.7;
}

.gtb-tick {
  flex: none;
  font-family: var(--mono, monospace);
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  opacity: 0.85;
  margin-right: 8px;
  min-width: 38px;
  text-align: right;
}

.gtb-more {
  border: none;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 2px 4px;
  flex: none;
}

.gtb-more:hover {
  color: var(--accent);
}

/* v67：手动刷新（取代原来的「⟳ 3s」读秒） */
.gtb-refresh {
  border: none;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 2px 4px;
  flex: none;
}
.gtb-refresh:hover:not(:disabled) {
  color: var(--accent);
}
.gtb-refresh:disabled {
  opacity: 0.45;
  cursor: default;
}

.spacer {
  flex: 1;
}

@keyframes gtb-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.35;
  }
}

@media (max-width: 720px) {
  .gtb {
    padding: 5px 10px;
    gap: 6px;
  }
  .gtb-label {
    display: none; /* 手机上一行塞不下，只留数字（title 里有全称） */
  }
  .gtb-active {
    max-width: 120px;
  }
  .gtb-more {
    display: none;
  }
}
</style>
