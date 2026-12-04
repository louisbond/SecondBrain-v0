<script setup>
/**
 * 素材外壳（v66）——**包在正文框外面**，让「框 + 附件」成为同一张审阅卡的内脏。
 *
 * 用户实测反馈（原话）：
 *   「采集区，我不理解为什么带有配图的这种文本框还存在，而且还不在审阅的格子里，
 *    那怎么审核通过嘛，要统一用原创稿那种文本框。」
 *
 * 以前采集区有三张卡（采集格 / 审阅格 / 正文与配图）：待审那篇的正文在**第三张卡**，
 * 而「审阅通过」在**第二张卡** —— 审的人看不到自己在通过什么。
 *
 * 现在结构变成（全部落在审阅卡内部，上下顺序就是审的动作顺序）：
 *   转录卡（来源/字数/送原创区）→ 时间轴 → **正文框（slot）** → 配图工具栏 → 失败补救
 *
 * 正文框由父组件作为默认插槽传入，本组件只管它上下的附件。
 * 数据都读 `useWorkbench` 的 current（审阅区选中即同步，见 WorkbenchView 的 onPick）。
 */
import { inject, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useWorkbench } from '../../composables/useWorkbench'
import { requestFocusItem } from '../../composables/review/focusRequest'
import { itemsApi } from '../../api/client'
import TimelineNav from '../../components/TimelineNav.vue'
import FailureNote from '../../components/FailureNote.vue'
import ShotBar from './ShotBar.vue'

/**
 * 是否处于编辑态（v70r）。
 *
 * 用户 2026-11-24：「图中底部配图模块去掉（编辑模式中有这功能）」。
 * 配图是**写作/编辑时**才干的事，阅读态挂着一条「配图 0 / 图注 /
 * 图片地址 / 选择图片 / 插入」工具栏只会干扰阅读。
 * 所以由父组件把 ContentEditor 的编辑态透传下来，这里决定显不显示。
 */
const props = defineProps({
  editing: { type: Boolean, default: false }
})

/** 失败说明里的「手动补正文」要父组件把编辑器打开 —— 编辑态由它管。 */
const emit = defineEmits(['edit'])

const toast = inject('toast')
const router = useRouter()

const { current, retryCurrent, loadStatus, selectItem } = useWorkbench()

const mediaInput = ref(null)
const uploadingMedia = ref(false)
const actionBusy = ref('')

function pickMedia() {
  mediaInput.value?.click()
}

async function onMediaChosen(e) {
  const file = e.target.files?.[0]
  e.target.value = ''
  const id = current.value?.id
  if (!file || !id) return
  if (
    !confirm(
      `上传「${file.name}」并转写这条素材？\n\n转写会覆盖现有正文，视频越长越慢（本机 CPU，不外发）。`
    )
  ) {
    return
  }
  uploadingMedia.value = true
  try {
    const r = await itemsApi.uploadMedia(id, file)
    toast?.(r.message || '已排队转写', 'success', 6000)
    await loadStatus()
    await selectItem(id)
    // v71aq：转写期间条目不在审阅队列；用只读 peek 意图等它完成后自动回选
    requestFocusItem(id)
  } catch (err) {
    toast?.('上传失败：' + err.message, 'error')
  } finally {
    uploadingMedia.value = false
  }
}

async function doRecollect() {
  const id = current.value?.id
  if (!id) return
  actionBusy.value = 'retry'
  try {
    await itemsApi.retry(id)
    toast?.('已重新提交采集，稍等…', 'success')
    await loadStatus()
    await selectItem(id)
  } catch (e) {
    toast?.('重新采集失败：' + (e.message || e), 'error')
  } finally {
    actionBusy.value = ''
  }
}

/**
 * 重试（批次 8.2 校正语义）。
 *
 * 以前界面上有两个按钮：「重新采集」（走 `/retry` 重跑抓取）和
 * 「重试转写」（走 `retryCurrent` 只重跑 ASR）。用户根本分不清两者区别 ——
 * 而且**选错了还没提示**：转写失败的点"重新采集"会把已经转好的正文
 * 再覆盖一次。
 *
 * 现在统一成一个动作，按失败发生在哪个阶段分派：
 *   · extract_failed / 抓取类原因 → `/retry`（重新抓，链接或本地都适用）
 *   · asr_failed / asr_empty      → 只重跑转写，不动已经落盘的正文
 */
async function onFailureAction(key) {
  const it = current.value
  if (key === 'retry') {
    const reason = String(it?.error_reason || '')
    const transcribeOnly =
      reason === 'asr_failed' ||
      reason === 'asr_empty' ||
      /\+asr_failed/.test(String(it?.extractor || ''))
    if (transcribeOnly) {
      await retryCurrent()
      return
    }
    await doRecollect()
    return
  }
  if (key === 'upload_media') {
    if (uploadingMedia.value) return
    pickMedia()
    return
  }
  if (key === 'manual') {
    // 编辑态由 ContentEditor 自己管，这里通知父组件打开编辑器。
    emit('edit')
    return
  }
  if (key === 'check_settings') {
    router.push('/manage')
    return
  }
  if (key === 'open_log') {
    toast?.('日志在「管理 → 常规设置 → 运行日志」，或 data/logs/app.log', 'info', 7000)
    return
  }
  if (key === 'reimport') {
    toast?.('把视频存到本地后用「转写本地视频」导入，比重新贴链接稳', 'info', 7000)
  }
}
</script>

<template>
  <div class="material-shell">
    <!--
      批次 8.2：失败原因挂在素材卡上（用户原话：「用户看到
      PermissionError [WinError 5] 拒绝访问只会一头雾水」）。

      以前这里是一行 `alert warn` 直接贴 `error_detail` —— 也就是把
      Python 的异常原文丢给用户，既不知道发生了什么也不知道该点哪。
      现在换成人话（标题 + 定位 + 建议 + 按钮），翻译在
      `core/failure_reason.py`，前端不判断原因。
    -->
    <FailureNote v-if="current?.failure" :failure="current.failure" @action="onFailureAction" />

    <!--
      v70q（用户 2026-11-24）：「不要给【asr转写】一个专门的区域，
      以后无论是语音转写还是拿的字幕，文本统一放到【原文】（可阅读，可编辑），
      文件名则在多选下的两行区域」。

      所以这里**不再渲染 TranscriptCard** —— 它那排「ASR 转写 / 3805 字 /
      送原创区」是独立区域，和下面的原文框重复表达同一件事。
      字数这类元信息挪到原文框自己的标题行（ContentEditor 的 label 里）。
      文件名本来就在上方 `.rv-names`（多选那两行），不需要在这里再出现。
    -->

    <!-- 时间轴：有带时间轴的段落时才出现（当目录用，放在正文前） -->
    <TimelineNav
      v-if="current?.segments?.length"
      :segments="current.segments"
      :source-url="current.source_url || ''"
    />

    <!-- 正文框由父组件传入（审阅区唯一的那个 ContentEditor） -->
    <slot />

    <!-- 配图工具栏：插进上面这份正文，所以贴在框下面 -->
    <ShotBar v-if="current && props.editing" />

    <!--
      失败补救按钮（批次 8.2）。

      以前这里固定摆三个「转写视频 / 重新采集 / 重试转写」。现在这些动作
      **跟着失败原因走**：`asr_failed`（没读到人声）重试转写没意义、
      `thin_content` 该手动补正文、网络类错误才该"重新采集"。
      所以按钮挪进上方的 FailureNote，由后端给出的 `actions` 决定摆哪几个。
      这里只留一个例外：上传本地视频需要文件选择器，属于组件内部状态，
      在 FailureNote 里点「转写本地视频」时由 onFailureAction 转到这里。

      `retryCurrent`（重试转写）也不再单独摆 —— 它是 asr_failed 的
      候选动作之一，已在 actions 里。
    -->

    <!-- 文件选择器：不渲染成可见控件，只作为「转写本地视频」的落点 -->
    <input
      ref="mediaInput"
      type="file"
      accept=".mp4,.m4a,.mp3,.webm,.mov,.wav,.flv,.mkv,.aac"
      style="display: none"
      @change="onMediaChosen"
    />
  </div>
</template>

<style scoped>
.material-shell {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
</style>
