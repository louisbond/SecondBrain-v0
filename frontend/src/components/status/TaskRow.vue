<script setup>
/**
 * 任务列表的一行（v71j 从 StatusView.vue 抽出）。
 *
 * 抽出的原因：`StatusView.vue` 到 719 行，超过仓库 700 行硬上限
 * （`backend/tests/frontend_structure_test.py`）。抽的是**行渲染**这一块：
 * 标题/徽标/进度/卡住告警/右侧按钮组/三个就地展开面板，
 * 逻辑（加载、重试、编辑、粘贴文案、上传转写）全部留在父组件，
 * 通过 props + 事件拿进拿出。
 *
 * ## 为什么按"一行"而不是按"列表"切
 *
 * 列表（`v-for` + 筛选 + 空态）只有几十行，真正占篇幅的是**一行的内容**：
 * 六个按钮、三个展开面板、四处边界注释。按行切之后父组件只剩
 * "取数 + 分发事件"，职责反而比以前清楚。
 *
 * ## props 为什么这么多
 *
 * 它是**受控组件**：所有瞬时 UI 状态（正在编辑哪条、正在听哪条、
 * 正在粘贴哪条）都归父组件管。原因是这些状态**互相排斥且跨行**：
 * 展开 A 的编辑框时要收起 B 的粘贴框，状态放在行内就做不到。
 *
 * 代价是 props 多。但比起"每个行组件自己记状态、父组件通过 ref 去
 * 挨个关"，受控写法在这个规模下更好维护 —— 判据是：多选/单选这类
 * 互斥语义本来就该由唯一的持有者决定。
 */
import { computed } from 'vue'
import AudioTranscript from '../AudioTranscript.vue'
import { isStalled, minutesSinceProgress, stallText } from '../../composables/taskStall'

const props = defineProps({
  /** 这一行的任务（/api/workbench/status 的 item） */
  item: { type: Object, required: true },
  /** 正在编辑的行 id */
  editing: { type: [Number, String], default: null },
  /** 正在听音频的行 id */
  listening: { type: [Number, String], default: null },
  /** 正在粘贴文案的行 id */
  filling: { type: [Number, String], default: null },
  /** 正在删除的行 id */
  removing: { type: [Number, String], default: null },
  /** 上传转写中 */
  uploading: { type: Boolean, default: false },
  /** 上传目标是哪一行（用来只给那一行显示"上传中…"） */
  uploadTarget: { type: [Number, String], default: null },
  /** 粘贴框的文本（受控） */
  fillText: { type: String, default: '' },
  /** 粘贴保存中 */
  fillBusy: { type: Boolean, default: false },
  /** 编辑框的标题（受控） */
  editTitle: { type: String, default: '' },
  /** 编辑框的简介（受控） */
  editSummary: { type: String, default: '' },
  /** 编辑保存中 */
  editBusy: { type: Boolean, default: false }
})

const emit = defineEmits([
  'open',
  'toggle-listen',
  'open-fill',
  'submit-fill',
  'cancel-fill',
  'pick-media',
  'retry',
  'open-edit',
  'cancel-edit',
  'save-edit',
  'remove',
  'update:fillText',
  'update:editTitle',
  'update:editSummary'
])

/**
 * 来源一行文字。
 *
 * 原来直接铺 `platform` 与 `source_url`：速记条目会显示
 * `quick_note · quicknote:2026-11-16T09:28:00:305461ee` —— 内部平台码
 * 与内部 scheme，用户既看不懂也不知道它跟"速记"是同一件事。
 * 现在只把**真实链接**显示出来，内部来源换成人话。
 */
const PLATFORM_LABEL = {
  bilibili: 'B站',
  douyin: '抖音',
  kuaishou: '快手',
  xiaohongshu: '小红书',
  web: '网页',
  quick_note: '速记',
  local: '本地文件'
}

const sourceLine = computed(() => {
  const item = props.item
  const platform = PLATFORM_LABEL[item.platform] || item.platform_label || item.platform || '未知'
  const url = String(item.source_url || '')
  if (!url || url.startsWith('quicknote:') || url.startsWith('file:')) return platform
  return `${platform} · ${url.slice(0, 60)}`
})

const stateClass = (s) => ({ run: 'accent', done: 'ok', fail: 'danger', wait: '' })[s] || ''

/**
 * 这条是不是「在跑但很久没动了」（v71）。
 *
 * 判定在 composables/taskStall.js（纯函数，读 `job.updated_at`）。
 * 用户实测：一条转写卡了 3.5 小时，页面上除了进度条什么都没有 ——
 * 因为**整个前端没有任何一处读 updated_at**。
 */
const stalled = computed(() => isStalled(props.item))

/** 卡住时的提示文案（「已 34 分钟没有进展」）。 */
const stalledTxt = computed(() =>
  stalled.value ? `已 ${stallText(minutesSinceProgress(props.item))}没有进展` : ''
)

const VIDEO_PLATFORMS = new Set(['douyin', 'kuaishou', 'xiaohongshu', 'bilibili'])

/**
 * 这条能不能"手动粘贴文案"（v70bd）。
 *
 * 两个入口条件合成**一个** computed：
 *   ① 失败态（state=fail）→ 一定要能补，否则用户没有任何办法救这条
 *   ② 正文太薄（< 200 字）→ 链接只抓到标题/简介、纯音乐视频字幕被过滤、
 *      转写成功但内容只有几十字，这些**都不是失败态**，但同样需要人贴一份
 *
 * 为什么按钮和面板都用这一个：上一轮踩过"按钮放宽了、`fill-box` 面板没放宽"
 * —— 点了什么都不出现。只要两个地方各写一遍条件就可能再分一次家。
 * `tests/test_v70bd_parity.py` 的断言盯的就是这件事。
 */
const canFillBody = computed(() => {
  const item = props.item
  if (!item) return false
  const st = String(item.status || '')
  if (st === 'queued' || st === 'extracting' || st === 'ai_processing') return false
  if (item.state === 'fail') return true
  const len = Number(item.raw_len ?? item.raw_length ?? 0)
  return len < 200
})

/** 是否显示「上传视频转写」（判据与父组件原实现一致，见 StatusView 注释）。 */
const canTranscribe = computed(() => {
  const item = props.item
  if (item.job && item.job.state === 'running') return false
  if (item.asr) return false
  if (!VIDEO_PLATFORMS.has(item.platform)) return false
  const bodyLen = Number(item.raw_len ?? item.raw_length ?? 0)
  return bodyLen < 200
})

/**
 * 「重试」按钮该不该出现（v71）。
 *
 * 旧条件 `state === 'fail'` 漏掉了最需要重试的那一类：一直在跑、
 * 永远跑不完的条目（`state === 'run'`）—— 那种以前一个按钮都没有。
 */
const canRetry = computed(() => props.item.state === 'fail' || stalled.value)
</script>

<template>
  <div class="task-item" @click="emit('open', item)">
    <div class="grow">
      <div class="title">
        {{ item.title || '未命名' }}
        <span class="badge" :class="stateClass(item.state)" style="margin-left: 6px">
          {{ item.stage || item.status }}
        </span>
      </div>
      <div v-if="item.error_detail" class="sub danger-text">
        {{ item.error_detail }}
      </div>
      <div class="sub dim mono" style="font-size: calc(11px * var(--fs-scale, 1))">
        {{ sourceLine }}
      </div>
      <div class="progress-track" style="margin-top: 6px">
        <div
          class="progress-bar"
          :class="{ fail: item.state === 'fail' }"
          :style="{ width: Math.round((item.progress || 0) * 100) + '%' }"
        ></div>
      </div>
      <!-- 进度条旁边的人话：光有百分比时，卡在 45% 两分钟完全不知道在干嘛 -->
      <div v-if="item.stage_text" class="sub dim stage-text">
        {{ item.stage_text }}
      </div>
      <!--
        v71（用户实测 2026-11-27）：一条转写卡了 3.5 小时，这页上
        除了进度条与不断增长的耗时之外**没有任何提示**。

        原因：`elapsed_s` 是从 `job.created_at` 算的"这个 job 一共被
        养了多久"，reclaim 重试时不会归零；而"上一次进展是多久前"
        要看 `job.updated_at` —— 前端从来没读过它。

        现在单独给一行告警（>=10 分钟没进展才出现），右侧给出「重试」。
      -->
      <div v-if="stalled" class="sub stall-text">⚠ {{ stalledTxt }} —— 右侧可重试或删除</div>
    </div>

    <div class="row wrap" style="align-self: center; gap: 6px">
      <button
        v-if="item.has_audio"
        class="btn ghost sm"
        @click.stop="emit('toggle-listen', item.id)"
      >
        {{ listening === item.id ? '收起' : '听音频' }}
      </button>
      <!--
        v70bd（用户 2026-11-27）：「链接和本地文件的各功能要差不多」。
        原来是 `state === 'fail'` —— 只有失败才能补文案；而"正文太薄"
        不是失败态，用户却同样需要自己贴一份。现在由 canFillBody 统一判。
      -->
      <button
        v-if="canFillBody"
        class="btn ghost sm"
        title="手动粘贴一份文案作为这条的正文（适合平台只给了简介/字幕没取到的情况）"
        @click.stop="emit('open-fill', item)"
      >
        粘贴文案
      </button>
      <button
        v-if="canTranscribe"
        class="btn ghost sm"
        :disabled="uploading"
        title="这条的正文太短（只有标题/简介）。选一个本地视频文件，程序会转写口播补全正文"
        @click.stop="emit('pick-media', item.id)"
      >
        {{
          uploading && uploadTarget === item.id ? '上传中…' : item.asr ? '重新转写' : '上传视频转写'
        }}
      </button>
      <button
        v-if="canRetry"
        class="btn ghost sm"
        :class="{ 'stall-btn': stalled }"
        :title="stalled ? '停掉当前这次并重新排队（会从抓取/转写重新开始）' : '重新提交这条'"
        @click.stop="emit('retry', item)"
      >
        {{ stalled ? '↻ 重试' : '重试' }}
      </button>
      <button class="btn ghost sm" @click.stop="emit('open-edit', item)">
        {{ editing === item.id ? '收起' : '编辑' }}
      </button>
      <button
        class="btn ghost sm danger-text"
        :disabled="removing === item.id"
        @click.stop="emit('remove', item)"
      >
        {{ removing === item.id ? '删除中…' : '删除' }}
      </button>
    </div>

    <div v-if="editing === item.id" class="edit-box" @click.stop>
      <label class="dim">标题</label>
      <input
        :value="editTitle"
        type="text"
        placeholder="标题"
        @input="emit('update:editTitle', $event.target.value)"
      />
      <label class="dim" style="margin-top: 8px">简介</label>
      <textarea
        :value="editSummary"
        rows="3"
        placeholder="一句话简介 / AI 摘要"
        @input="emit('update:editSummary', $event.target.value)"
      ></textarea>
      <div class="row" style="margin-top: 8px">
        <button
          class="btn primary sm"
          :disabled="editBusy"
          @click.stop="emit('save-edit', item.id)"
        >
          {{ editBusy ? '保存中…' : '保存' }}
        </button>
        <button class="btn ghost sm" @click.stop="emit('cancel-edit')">取消</button>
      </div>
    </div>

    <div v-if="listening === item.id" class="listen-box" @click.stop>
      <AudioTranscript
        :item-id="item.id"
        :has-audio="item.has_audio"
        :duration-ms="item.duration_ms || 0"
      />
    </div>

    <div v-if="canFillBody && filling === item.id" class="fill-box" @click.stop>
      <textarea
        :value="fillText"
        rows="4"
        placeholder="粘贴作品文案 / 正文…"
        @input="emit('update:fillText', $event.target.value)"
      ></textarea>
      <div class="row wrap" style="margin-top: 8px">
        <button class="btn" :disabled="fillBusy" @click.stop="emit('submit-fill', item.id)">
          {{ fillBusy ? '保存中…' : '保存并入库' }}
        </button>
        <button class="btn ghost sm" @click.stop="emit('cancel-fill')">取消</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
/*
 * v71j：样式从 StatusView 搬过来（原本是 scoped，但那是父组件的
 * scoped —— 抽成子组件后必须自己带一份，否则整行退回默认样式）。
 * 数值与原文件一致，不借机重调（纯重构不做视觉改动）。
 */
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
/* 卡住时的重试按钮：描边用告警色，与普通「重试」区分 ——
   一条是"重新来一次"，一条是"它可能根本没在动"。 */
.stall-btn {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 45%, transparent);
}
.stall-btn:hover:not(:disabled) {
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 12%, transparent);
}
/* 三个就地展开面板同一套视觉 */
.fill-box,
.edit-box,
.listen-box {
  padding: 10px 12px 12px;
  margin: 0 0 8px;
  border-radius: var(--radius-md);
  background: var(--bg-elevated, rgba(255, 255, 255, 0.03));
  border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
  flex-basis: 100%;
}
.fill-box textarea,
.edit-box input,
.edit-box textarea {
  width: 100%;
  box-sizing: border-box;
  line-height: 1.6;
}
.edit-box label {
  display: block;
  font-size: calc(11.5px * var(--fs-scale, 1));
  margin-bottom: 4px;
}
.edit-box textarea {
  resize: vertical;
}
/* 手机上按钮挤在右侧会把标题压成两三行，改到正文下方整行排开 */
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
