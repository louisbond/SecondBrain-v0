<script setup>
/**
 * AI 工作流（v68）。
 *
 * 用户要求：「看板的【ai 参与率】改为【ai 工作流】，里面分别统计
 * api 大模型和本地大模型的工作详情」。
 *
 * 为什么换掉那个环：一个百分比说明不了任何事 —— 87% 是"AI 参与了 87%"，
 * 但用户想知道的是**谁在干活、干多少、最近一次什么时候**。
 * 尤其本项目两条链是分开的（创作走外接 API、提取走本机 ollama），
 * 混在一个数字里等于把两条完全不同的成本结构糊成一个。
 *
 * 这块分两部分：
 *   ① 两条链的对比条：条数 / 字数 / 最后一次时间
 *   ② 任务类型分布：AI 总结 / 转写 / 抓取 / 向量 各跑了多少次、失败几次
 */
import { computed } from 'vue'
import { kindLabel as jobKind } from '../../composables/stageDerive'

const props = defineProps({
  /** GET /api/stats/charts 的 ai_workflow 字段 */
  data: { type: Object, default: null }
})

const api = computed(() => props.data?.api || { count: 0, chars: 0, last_at: '' })
const local = computed(() => props.data?.local || { count: 0, chars: 0, last_at: '' })

/** 两条链的最大值（画占比条用），至少为 1 避免除零。 */
const peak = computed(() => Math.max(1, api.value.count || 0, local.value.count || 0))

/** 条宽百分比（以条数为主口径）。 */
function barPct(n) {
  return Math.round((Number(n || 0) / peak.value) * 100)
}

/** 字数友好显示：12345 → 1.2 万字。 */
function fmtChars(n) {
  const v = Number(n || 0)
  if (v >= 10000) return (v / 10000).toFixed(1) + ' 万字'
  return v + ' 字'
}

/** 相对时间：最近一次干活是多久前。 */
function ago(iso) {
  if (!iso) return '还没干过'
  const t = Date.parse(String(iso).replace(' ', 'T'))
  if (Number.isNaN(t)) return iso.slice(0, 16)
  const mins = Math.floor((Date.now() - t) / 60000)
  if (mins < 1) return '刚刚'
  if (mins < 60) return `${mins} 分钟前`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.floor(hours / 24)} 天前`
}

/*
 * 任务类型的中文名：v71 起统一到 composables/stageDerive.js 的 KIND_LABEL，
 * 本文件不再自带一份。
 *
 * 原本这里抄了一份，措辞已经和任务条分家 —— 本文件写「向量编码」「画面识字」，
 * 任务条写「生成向量」「识别画面文字」。同一批 job，两个页面两种叫法，
 * 用户不知道该信哪个。现在两处 import 同一个函数，想改只改一处。
 */

const jobs = computed(() => (props.data?.jobs || []).slice(0, 6))

/** 任务总量的最大值（画任务条用）。 */
const jobPeak = computed(() => Math.max(1, ...jobs.value.map((j) => Number(j.total || 0))))

const totalRuns = computed(() => {
  const d = props.data
  if (!d) return 0
  return (d.jobs || []).reduce((s, j) => s + Number(j.total || 0), 0)
})
</script>

<template>
  <div class="card aw">
    <div class="card-title">
      <span>✦</span> AI 工作流
      <div class="spacer" style="flex: 1"></div>
      <span class="dim aw-total">累计 {{ totalRuns }} 次任务</span>
    </div>

    <!-- ① 两条链对比 -->
    <div class="aw-chains">
      <div class="aw-chain">
        <div class="aw-chain-h">
          <span class="aw-dot api"></span>
          <span class="aw-chain-name">API 大模型</span>
          <span class="dim aw-chain-sub">{{ ago(api.last_at) }}</span>
        </div>
        <div class="aw-bar-wrap">
          <div class="aw-bar api" :style="{ width: barPct(api.count) + '%' }"></div>
        </div>
        <div class="aw-nums">
          <span class="aw-num">{{ api.count || 0 }}<i>篇</i></span>
          <span class="dim">{{ fmtChars(api.chars) }}</span>
        </div>
      </div>

      <div class="aw-chain">
        <div class="aw-chain-h">
          <span class="aw-dot local"></span>
          <span class="aw-chain-name">本地大模型</span>
          <span class="dim aw-chain-sub">{{ ago(local.last_at) }}</span>
        </div>
        <div class="aw-bar-wrap">
          <div class="aw-bar local" :style="{ width: barPct(local.count) + '%' }"></div>
        </div>
        <div class="aw-nums">
          <span class="aw-num">{{ local.count || 0 }}<i>篇</i></span>
          <span class="dim">{{ fmtChars(local.chars) }}</span>
        </div>
      </div>
    </div>

    <!-- ② 任务类型分布 -->
    <div class="aw-jobs">
      <div v-if="!jobs.length" class="dim aw-empty">还没有跑过任何任务</div>
      <div v-for="j in jobs" :key="j.kind" class="aw-job">
        <span class="aw-job-name">{{ jobKind(j.kind) }}</span>
        <span class="aw-job-track">
          <span class="aw-job-fill" :style="{ width: (j.total / jobPeak) * 100 + '%' }"></span>
        </span>
        <span class="aw-job-n">{{ j.total }}</span>
        <span v-if="j.failed" class="aw-job-fail" :title="`失败 ${j.failed} 次`">
          ✕{{ j.failed }}
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.aw {
  padding: 12px 14px 14px;
  min-height: 168px;
}
.aw-total {
  font-size: calc(11px * var(--fs-scale, 1));
}

/* ① 两条链 */
/* v68：两条链**纵向排列**而不是并排。
   并排时每边只有 ~360px，右侧的"1 小时前"和左边的"本地大模型"标签会挤在
   一起（实测截图里挨得太近）。纵向后每行都是一整条，条形对比也更直观。 */
.aw-chains {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 6px 0 10px;
}
.aw-chain {
  width: 100%;
  min-width: 0;
}
.aw-chain-h {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: calc(12px * var(--fs-scale, 1));
  margin-bottom: 5px;
}
.aw-chain-name {
  font-weight: 600;
  /* v72c：窄卡里不加 nowrap 会把「大模型」拆成单字竖排 */
  white-space: nowrap;
}
.aw-chain-sub {
  font-size: calc(10.5px * var(--fs-scale, 1));
  margin-left: auto;
  white-space: nowrap;
  /* v72c：nowrap 的子项必须有收缩能力，否则撑破卡片造成横向滚动 */
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.aw-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}
.aw-dot.api {
  background: #6aa9e0;
  box-shadow: 0 0 6px rgba(106, 169, 224, 0.5);
}
.aw-dot.local {
  background: #8bbf6a;
  box-shadow: 0 0 6px rgba(139, 191, 106, 0.5);
}

.aw-bar-wrap {
  height: 6px;
  border-radius: 3px;
  background: var(--bg-input);
  overflow: hidden;
}
.aw-bar {
  height: 100%;
  border-radius: 3px;
  transition: width 0.6s cubic-bezier(0.22, 1, 0.36, 1);
}
.aw-bar.api {
  background: linear-gradient(90deg, #4a86c0, #6aa9e0);
}
.aw-bar.local {
  background: linear-gradient(90deg, #6a9c4c, #8bbf6a);
}

.aw-nums {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-top: 4px;
  font-size: calc(11px * var(--fs-scale, 1));
}
.aw-num {
  font-size: calc(15px * var(--fs-scale, 1));
  font-weight: 600;
  line-height: 1;
}
.aw-num i {
  font-size: calc(10.5px * var(--fs-scale, 1));
  font-style: normal;
  font-weight: 400;
  color: var(--text-dim);
  margin-left: 2px;
}

/* ② 任务分布 */
.aw-jobs {
  border-top: 1px dashed var(--border);
  padding-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.aw-empty {
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 6px 0;
}
.aw-job {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.aw-job-name {
  flex: 0 0 62px;
  color: var(--text-dim);
}
.aw-job-track {
  flex: 1;
  /* v72c：flex:1 默认 min-width:auto，窄屏被固定宽兄弟项挤爆 */
  min-width: 0;
  height: 4px;
  border-radius: 2px;
  background: var(--bg-input);
  overflow: hidden;
}
.aw-job-fill {
  display: block;
  height: 100%;
  border-radius: 2px;
  background: var(--accent);
  opacity: 0.65;
  transition: width 0.5s ease;
}
.aw-job-n {
  flex: none;
  font-variant-numeric: tabular-nums;
  min-width: 26px;
  text-align: right;
}
.aw-job-fail {
  flex: none;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--danger);
}
</style>
