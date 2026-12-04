<script setup>
/**
 * 采集段（v42 从 WorkbenchView.vue 拆出）。
 *
 * 状态与动作来自注入上下文，本组件只负责渲染与绑定。
 */
import { computed, inject, ref, watch } from 'vue'
import { useWorkbench } from '../../composables/useWorkbench'
import CollectSourceBar from './CollectSourceBar.vue'
import AsrPolicyPicker from '../../components/settings/AsrPolicyPicker.vue'
import GpuToggle from '../../components/settings/GpuToggle.vue'
import { useCollectSource } from '../../composables/useCollectSource.js'
import { useMediaUpload } from '../../composables/useMediaUpload'
import {
  handlePaste,
  applyPolicyToAudio,
  fileSize,
  useCollectSubmit
} from '../../composables/useCollectInput'

const {
  rawText,
  parsed,
  parsing,
  submitting,
  items,
  validItems,
  dupCount,
  noUrlCount,
  parseAndSubmit,
  collectAudio
} = useWorkbench()

const toast = inject('toast')

/**
 * v67：本地视频/音频导入回到采集区（用户要求「【导入视频/音频】应该在采集区」）。
 *
 * v70（用户 2026-11-22）改成**两阶段**：
 *   ① 选文件 → 只暂存（`pendingFiles`），不建条目、不排队转写；
 *   ② 设好识别策略/保留音频 → 点「解析」→ 才真正上传并开始采集。
 *
 * 用户原话：「实际上已经在导入时自动采集了，并且这个过程中【识别策略/
 * 保留音频】的控件好像没起到作用，逻辑还要优化，文件或链接经过设定和
 * 解析确认后再开始采集」。旧行为是一选文件就上传，策略永远来不及生效。
 */
const {
  fileInput,
  uploading,
  uploadDone,
  uploadTotal,
  uploadResults,
  pendingFiles,
  pickFiles,
  onFilesChosen,
  removePending,
  clearPending,
  commit: commitFiles
} = useMediaUpload(toast)

/** v70z：导入结果是否展开（全部上传完成后默认收起，见模板注释）。 */
// v72c：有失败时默认展开，让用户直接看到原因，不用再点一次
const uploadsExpanded = ref(false)
watch(
  uploadResults,
  (list) => {
    if (list.some((r) => r.kind === 'fail' || r.kind === 'full')) uploadsExpanded.value = true
  },
  { deep: true }
)

// ---------------- 采集来源（手动 / 剪贴板 / 浏览器扩展）----------------
// 逻辑在 useCollectSource（深链消费 + 剪贴板回填 + 批量确认），
// 主壳只保留引用，避免顶破 500 行棘轮。
const {
  origin: captureOrigin,
  entries: capturedEntries,
  skipped: capturedSkipped,
  supported: clipboardSupported,
  onCaptured,
  onConfirm: onConfirmImport
} = useCollectSource({ rawText, toast })

// 粘贴补空格 / 策略联动 / 统一提交都在 useCollectInput（v70 抽出，
// 避免本文件超 500 行棘轮）。
const {
  committing,
  submit: submitAll,
  clearAll
} = useCollectSubmit({
  rawText,
  parsed,
  parsing,
  submitting,
  parseAndSubmit,
  toast
})

/** 「解析」按钮：链接与已选文件走同一个确认点。 */
function onSubmit() {
  void submitAll({ pendingFiles, commit: commitFiles, clearPending, uploadResults })
}

/** 清空输入框与已选文件（不影响已提交的任务）。 */
function onClearInput() {
  clearAll({ pendingFiles, commit: commitFiles, clearPending, uploadResults })
}

/** 强制转写时自动勾选「保留音频」（不反向取消）。 */
function onPolicyChanged(policy) {
  applyPolicyToAudio(policy, collectAudio)
}

/**
 * 「保留音频」什么时候真的有用（v70ba，用户 2026-11-27：
 * 「当粘贴的是链接，是否无法保留音频，如是则禁用【保留音频】」）。
 *
 * ## 结论：不是完全没用，但确实有明确的不适用场景
 *
 * 后端判定（`core/recognition.py`）：
 *
 * ```python
 * if collect_audio and media_available:   # 有媒体直链才走
 *     return True
 * ```
 *
 * 所以：
 *   · 本地文件             → 有音频，能归档 ✅
 *   · B站/抖音等视频链接    → 能拿到直链，能归档 ✅
 *   · **纯文章链接**（公众号/知乎/普通网页）→ 没有音频可归档 ❌
 *
 * 第三类勾了也什么都不会发生 —— 用户说得对，那就该禁用，
 * 而不是让人勾完等一个永远不来的 MP3。
 *
 * 判据：有本地待上传文件 → 可用；否则看链接里有没有视频站域名。
 * 这里只是**界面提示**，真正生效的判定在后端 `should_transcribe()`。
 */
const VIDEO_HOSTS = [
  'bilibili.com',
  'b23.tv',
  'douyin.com',
  'v.douyin.com',
  'kuaishou.com',
  'xiaohongshu.com',
  'xhslink.com',
  'youtube.com',
  'youtu.be'
]

const audioUsable = computed(() => {
  if (pendingFiles.value.length > 0) return true
  const text = String(rawText.value || '')
  if (!text.trim()) return true // 还没输入，不预判（保持可点）
  const lower = text.toLowerCase()
  return VIDEO_HOSTS.some((h) => lower.includes(h))
})

/** 禁用时的原因（同时用作 title）。 */
const audioHint = computed(() =>
  audioUsable.value
    ? '除文本外，把音频归档到笔记库（审阅通过后随素材进入 A 层 01_Inbox/assets/audio/）'
    : '当前输入里没有视频链接（也没有待上传文件）—— 纯文章没有音频可归档，这个开关不起作用'
)
</script>

<template>
  <div class="collect-section">
    <div class="mb-head">
      <span class="mb-icon">⇪</span>
      <span class="mb-title">采集</span>
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); font-weight: 400">
        粘链接就行；本地视频/音频导入和内容审核都在下面的「审阅」里
      </span>
    </div>

    <textarea
      v-model="rawText"
      rows="2"
      placeholder="把分享文案整段粘进来（链接 / 标题 / 简介一起），自动识别平台"
      @paste="handlePaste"
    ></textarea>

    <CollectSourceBar
      :origin="captureOrigin"
      :entries="capturedEntries"
      :skipped="capturedSkipped"
      :supported="clipboardSupported"
      @captured="onCaptured"
      @confirm="onConfirmImport"
    />

    <div class="row mb-actions">
      <!-- v60（用户要求把「优先取字幕 / 强制转写」的选择栏加回原位置）：
           只放识别策略这一个紧凑控件，转写模型与排版模板仍在审阅区/设置页，
           采集格的主职还是「粘贴链接 → 解析」。 -->
      <span v-if="parsed" class="dim mb-count">
        识别到 {{ items.length }} 条{{ submitting ? '，正在提交…' : '' }}
        <template v-if="items.length">
          · 待提交 {{ validItems.length }}
          <template v-if="dupCount">· 已存在 {{ dupCount }}</template>
          <template v-if="noUrlCount">· 无链接 {{ noUrlCount }}</template>
        </template>
      </span>
      <div class="spacer" style="flex: 1"></div>

      <!--
        v67：本地视频/音频导入**回到采集区**。
        v70：改成"只暂存"—— 选中文件后列在下方，等用户点「解析」才真正导入。
        用户要求「文件或链接经过设定和解析确认后再开始采集」，
        所以它现在和粘贴链接共用同一个提交按钮。
      -->
      <button
        class="btn ghost sm"
        :disabled="uploading"
        title="选择本地视频/音频：选好后列在下方，设好策略再点「开始采集」才开始导入"
        @click="pickFiles"
      >
        {{ uploading ? `导入中 ${uploadDone}/${uploadTotal}` : '⊞ 导入视频/音频' }}
      </button>
      <input
        ref="fileInput"
        type="file"
        multiple
        accept="video/*,audio/*,.mp4,.m4a,.mp3,.webm,.mov,.wav,.flv,.mkv,.aac"
        style="display: none"
        @change="onFilesChosen"
      />

      <!-- v60：加回「优先读字幕 / 强制转写」的选择栏（写 asr.recognition_policy） -->
      <!-- v66：强制转写时自动勾选保留音频 -->
      <AsrPolicyPicker compact @changed="onPolicyChanged" />
      <!-- v60：这个开关只管「把音频文件下载归档」，与识别策略无关。
           音频按用户要求存 A 层：<库>/01_Inbox/assets/audio/<hash>.mp3，
           A 层 md 的 audio_file 字段指向同一个文件 —— 音频与文本一一对应。 -->
      <label class="audio-toggle" :class="{ disabled: !audioUsable }" :title="audioHint">
        <input v-model="collectAudio" type="checkbox" :disabled="!audioUsable" />
        保留音频
      </label>
      <!--
        v70（用户要求）：「【保留音频】右边再加个【启用 NVIDIA GPU 加速】
        （不破坏现有布局），实现加速功能」。
        组件内部沿用 .audio-toggle 的同一套尺寸（26px 紧凑带），
        所以并排不会把这一行撑高、也不会高低不齐。
      -->
      <GpuToggle />
      <!-- v70：清除入口。用户选错文件/贴错链接时不用一个个删。 -->
      <button
        v-if="rawText.trim() || pendingFiles.length"
        class="btn ghost sm"
        :disabled="committing"
        title="清空输入框与已选文件（不影响已提交的任务）"
        @click="onClearInput"
      >
        清空
      </button>
      <button
        class="btn primary"
        :disabled="committing || (!rawText.trim() && !pendingFiles.length)"
        :title="
          !rawText.trim() && !pendingFiles.length
            ? '先粘链接，或用「导入视频/音频」选文件'
            : '确认采集：识别链接并导入已选文件（入库在审阅通过后才发生）'
        "
        @click="onSubmit"
      >
        {{
          submitting
            ? '提交中…'
            : uploading
              ? `导入 ${uploadDone}/${uploadTotal}…`
              : parsing
                ? '采集中…'
                : '开始采集'
        }}
      </button>
    </div>

    <!-- v70：待提交的本地文件（选中但还没点「解析」）。
         这里是"待确认"状态 —— 让用户看清自己要导入什么，再决定策略。 -->
    <div v-if="pendingFiles.length" class="mb-pending">
      <div class="mb-pending-head">
        <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">
          待导入 {{ pendingFiles.length }} 个文件 · 点「开始采集」后才开始采集与转写
        </span>
        <div class="spacer" style="flex: 1"></div>
        <button class="btn ghost sm" :disabled="uploading" @click="clearPending">全部移除</button>
      </div>
      <div v-for="(f, i) in pendingFiles" :key="`${f.name}-${f.size}-${i}`" class="mb-pending-row">
        <span class="up-dot wait" />
        <span class="up-name" :title="f.name">{{ f.name }}</span>
        <span class="dim up-detail">{{ fileSize(f.size) }}</span>
        <button
          class="mb-pending-x"
          :disabled="uploading"
          title="移除这个文件"
          @click="removePending(i)"
        >
          ✕
        </button>
      </div>
    </div>

    <!--
      v70z（用户 2026-11-24）：「视频采集完成后这一块就收起来」。

      原来导入结果列表一直挂着（「任务 #1 已排队」「任务 #2 已排队」…），
      采集完也不消失，占掉半屏且没有任何新信息 —— 后续进度在任务栏
      和审阅区都能看到，这里留着纯噪音。

      现在：
        · 还在上传中 → 展开（要看进度）
        · 全部完成后 → 自动收起成一行「已导入 N 个文件（点开查看）」
        · 点那一行可以再展开，想核对时仍看得到
    -->
    <div v-if="uploadResults.length" class="mb-uploads">
      <button
        v-if="!uploading && !uploadsExpanded"
        class="up-collapsed"
        @click="uploadsExpanded = true"
      >
        <!-- v72c：全部失败时不能还写「已导入 N 个」—— 实话实说并默认展开 -->
        {{
          uploadResults.some((r) => r.kind === 'fail' || r.kind === 'full')
            ? `⚠ ${uploadResults.filter((r) => r.kind === 'fail').length} 个失败（点开看原因）`
            : `✓ 已导入 ${uploadResults.filter((r) => r.kind === 'ok' || r.kind === 'dup').length} 个文件`
        }}
        <span class="dim">（点开查看明细）</span>
      </button>
      <template v-else>
        <div v-for="(r, i) in uploadResults" :key="i" class="mb-upload-row">
          <span :class="['up-dot', r.kind]" />
          <span class="up-name" :title="r.name">{{ r.name }}</span>
          <span class="dim up-detail">{{ r.detail }}</span>
        </div>
        <button
          v-if="!uploading && uploadResults.length > 1"
          class="up-collapsed up-hide"
          @click="uploadsExpanded = false"
        >
          收起
        </button>
      </template>
    </div>
  </div>
</template>

<style scoped>
/* v70z：收起来的那一行（点击展开明细） */
.up-collapsed {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: none;
  border: 1px dashed var(--border);
  border-radius: 999px;
  padding: 3px 10px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  cursor: pointer;
}
.up-collapsed:hover {
  border-color: var(--accent);
  color: var(--accent);
}
.up-hide {
  margin-top: 4px;
}

.mb-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  min-height: 24px;
}
.mb-icon {
  font-size: calc(13px * var(--fs-scale, 1));
  color: var(--text-dim);
  flex: none;
}
.mb-title {
  font-size: calc(13.5px * var(--fs-scale, 1));
  font-weight: 600;
  flex: none;
}
.audio-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-right: 10px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim, #9a9daa);
  cursor: pointer;
  user-select: none;
}
.audio-toggle input {
  margin: 0;
}
/* v70ba：不可用时（纯文章链接）变灰 + 禁止点，光标改 not-allowed —— 
   用户报「粘贴链接是否无法保留音频，如是则禁用」，这是那个禁用的观感。 */
.audio-toggle.disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.audio-toggle.disabled input {
  cursor: not-allowed;
}
.mb-actions {
  margin-top: 10px;
  /* v54：14→10px，与加工区创作模型行（.parse-row 8px）节奏接近，
     两行视觉密度一致；上下仍由 align-items:center 居中 */
  gap: 10px;
  align-items: center;
  /* 允许整行折行：模型控件本身不可收缩（组件内已锁死），
     空间不够时让后面的按钮换到下一行，而不是把控件压变形。 */
  flex-wrap: wrap;
}

/* v54：锁 26px 紧凑带，与同一行的下拉/按钮垂直居中对齐
   （以前只 19px 高，比旁边的 32px 控件矮一截、看起来掉下去） */
.audio-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: var(--ctrl-h-sm, 26px);
  padding-right: 4px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim, #9a9daa);
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
}

.audio-toggle input {
  margin: 0;
  width: 14px;
  height: 14px;
  accent-color: var(--accent, #6c8cff);
}
.mb-count {
  font-size: calc(11.5px * var(--fs-scale, 1));
  margin-left: 2px;
}

/* v67：本地导入结果（按钮已移回采集区，结果跟着一起回来）。
   每个文件一行，失败/重复/成功用左侧圆点区分 —— 批量导入 20 个时
   不能只给一句"3 失败"，得让人看出是哪个文件。 */
.mb-uploads {
  margin-top: 8px;
  max-height: 132px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 4px 8px;
  /*
    v70aa（用户 2026-11-25）：「这个居右」—— 圈的是「✓ 已导入 N 个文件」。

    收起态只有一颗按钮，靠右放，与上面那行操作按钮（导入视频/音频、
    识别、解析…）的右对齐观感一致；展开态是明细列表，仍从左边开始排。
  */
  display: flex;
  flex-direction: column;
  align-items: stretch;
}
/* 收起态那颗按钮：整行靠右（不铺满，保持胶囊形状） */
.mb-uploads > .up-collapsed {
  align-self: flex-end;
}
.mb-upload-row {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 3px 0;
}

/* v70：待提交文件区（选中但还没点「解析」）。
   与上方的"导入结果"视觉区分开：这里是虚线框（还没发生的事），
   结果是实线框（已经发生的事）。 */
.mb-pending {
  margin-top: 8px;
  max-height: 148px;
  overflow-y: auto;
  border: 1px dashed var(--border);
  border-radius: var(--radius-md);
  padding: 6px 8px 4px;
}
.mb-pending-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-bottom: 4px;
  margin-bottom: 2px;
  border-bottom: 1px dashed var(--line);
}
.mb-pending-row {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 3px 0;
}
.mb-pending-x {
  flex: 0 0 auto;
  margin-left: 4px;
  width: 18px;
  height: 18px;
  line-height: 1;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(11px * var(--fs-scale, 1));
}
.mb-pending-x:hover:not(:disabled) {
  background: var(--bg-elevated);
  color: var(--danger);
}
.mb-pending-x:disabled {
  opacity: 0.4;
  cursor: default;
}
.up-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ok);
}
.up-dot.dup {
  background: var(--warn);
}
.up-dot.fail {
  background: var(--danger);
}
/* 批次 4：队列满（没排上，但文件没问题）—— 用告警黄，与真失败的红区分开，
   否则用户会以为文件坏了要去重下。 */
.up-dot.full {
  background: var(--warn);
}
/* v70：待提交（还没开始）—— 空心点，与"已完成"的实心点区分 */
.up-dot.wait {
  background: transparent;
  border: 1.5px solid var(--text-dim, #9a9daa);
}
.up-name {
  max-width: 45%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.up-detail {
  margin-left: auto;
  white-space: nowrap;
}
/* 原来由主壳的 `.wb-merge textarea` 提供。拆成子组件后 scoped 选择器
   跨不过组件边界（只有子组件**根元素**带父 scope id），所以移到这里。 */
textarea {
  min-height: 46px;
}
.collect-section {
  flex: 0 0 auto;
}

/* 手机端（v69k）：`.mb-actions` 一行里有「导入视频/音频 + 识别策略(两个按钮)
   + 保留音频 + 解析」，390px 下折行后**顺序错乱**：
   截图实测出现「导入视频/音频」独占一行、「识别」被挤到行首、
   「优先读字幕」和「强制转写」夹在中间、"保留音频"和"解析"又散开。

   原因：这行是 flex-wrap: wrap，各个子元素宽度不一，
   折行位置由剩余空间决定 —— 在窄屏上恰好切在最难看的地方。

   处理：让每个控件在自己的"语义组"里成块，
   并把主按钮（解析）单独占一行靠右，符合"填完再提交"的操作顺序。 */
@media (max-width: 720px) {
  .mb-actions {
    gap: 8px;
  }
  /* spacer 在窄屏没有意义（本来是用来把按钮顶到右边的） */
  .mb-actions > .spacer {
    display: none;
  }
  /* 解析：主操作，单独一整行 */
  .mb-actions > .btn.primary {
    flex: 1 1 100%;
    order: 99;
  }
  /* 识别策略（AsrPolicyPicker 的根类 .policy-row，内含「识别 + 两段按钮」）
     整体成一个块，不要被 flex 折行拆到两行去 */
  .mb-actions :deep(.policy-row) {
    flex: 0 0 auto;
  }
  /* 保留音频紧跟策略，不要飘到别的地方 */
  .audio-toggle {
    flex: 0 0 auto;
    margin-left: 0;
  }
}
</style>
