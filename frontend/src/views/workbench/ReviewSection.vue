<script setup>
/**
 * 审阅区（v45 重做）。
 *
 * 用户要求：
 *   · 「审阅内容查阅改为点击详情打开弹窗，取消展开/收起」
 *   · 「审阅素材支持删除，在原文旁增加删除按钮，删除入库源文件时同步从待加工移除」
 *
 * 结构：固定两行文件名胶囊 → 点任意一篇**打开弹窗**看正文（带行号）。
 * 弹窗头部有「✕ 删除」：点一次变「确认删除」、再点才执行，
 * 与任务条浮层的二次确认同一套手势（不用阻塞式 confirm）。
 *
 * 删除语义（后端 `DELETE /api/items/{id}` 已保证）：
 *   A 层 md 源文件一并删除 → items 行删除 → 该条自动从「待加工 / 待入库」
 *   队列消失（队列不是独立表，就是 items.status），jobs 一并清理。
 *
 * 为什么不再内联渲染正文：内联框把页面撑长，翻第二篇要来回滚；
 * 弹窗能一次看全，且不会和下方加工区的总结框抢视觉。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import ContentEditor from '../../components/ContentEditor.vue'
import MaterialShell from './MaterialShell.vue'
import ReviewToolbar from '../../components/review/ReviewToolbar.vue'
import { useWorkbenchReview } from '../../composables/review/useWorkbenchReview'

// v67：本地导入（useMediaUpload）已随按钮迁回采集区 CollectSection，
// 这里不再持有上传状态。

// v47：状态与动作都抽到 composable 了（本文件只留模板与样式）
const {
  loadingDetail,
  err,
  deleting,
  approving,
  multiMode,
  checked,
  editBody,
  files,
  emptyDiag,
  loadingList,
  current,
  canAct,
  canApprove,
  allChecked,
  layoutBody,
  detailBody,
  removeCurrent,
  toggleCheck,
  toggleAll,
  onMultiToggle,
  selectOnly,
  renameCurrent,
  approve,
  saveBody,
  activate,
  deactivate
} = useWorkbenchReview()

/*
 * 审阅区总篇数的构成（v71t）。
 *
 * 用户第二次截图里看到两个打架的数字：任务栏写「3 待审阅」，
 * 审阅区标题写「6 篇」。其实两边都没错，只是统计口径不同：
 *
 *   任务栏「待审阅」= 只算 `extracted`（采集完、还没人审）= 3
 *   审阅区列表     = REVIEWABLE 全集（extracted + pending_review
 *                    + ai_failed + extract_failed）= 6
 *
 * 但界面上没有任何地方解释这件事，用户只会觉得"算错了"。
 *
 * 所以标题不再只给一个数字，而是把**待你处理的**和**出问题的**
 * 分开说清楚：`6 篇 · 3 待审 + 3 待手核`。
 * 有失败时再带上失败数 —— 那才是用户真正需要区分的一类。
 */
const fileBreakdown = computed(() => {
  const list = files.value || []
  const by = (st) => list.filter((x) => x.status === st).length
  const parts = []
  const pending = by('extracted')
  const manual = by('pending_review')
  const aiFail = by('ai_failed')
  const exFail = by('extract_failed')
  if (pending) parts.push(`${pending} 待审`)
  if (manual) parts.push(`${manual} 待手核`)
  if (aiFail + exFail) parts.push(`${aiFail + exFail} 失败`)
  return parts.join(' + ')
})

/*
 * 生命周期必须由**本组件**驱动（v71r，2026-11-30）。
 *
 * useWorkbenchReview 是模块级单例，它内部的 onMounted 只对**第一个**
 * 宿主生效。切走再切回来时，那个钩子不会再跑，轮询就永久停了 ——
 * 这正是用户报的「非得重启才能刷新」。
 *
 * 现在本组件每次挂载都亲自调 activate()，卸载时调 deactivate()。
 */
onMounted(() => {
  void activate()
})
onUnmounted(() => {
  deactivate()
})
/**
 * 正文框的空态文案（v70p）。
 *
 * 正文框现在恒显（用户要求「核准有文本框，审阅也该有」），
 * 所以必须区分两种"空"：
 *   · 列表里根本没有素材 → 告诉用户去采集
 *   · 有素材但正文还没出来 → 按状态说清在等什么
 * 混成一句"还没有正文"会让第一种情况看起来像功能坏了。
 */
/*
 * 正文框标题（v70q）：用户要求「不管是语音转写还是字幕，文本统一放到
 * 【原文】」——不再按来源起名字。只保留三种影响操作的状态提示：
 * 排队中 / 转写中 / 已排版。
 */
const bodyLabel = computed(() => {
  const it = current.value
  if (it?.status === 'queued') return '⏳ 排队中'
  if (it?.status === 'extracting') return '⏳ 转写中'
  if (layoutBody.value) return '▤ 原文（已排版）'
  return '▤ 原文'
})

/**
 * 元信息里那一处字数（v70bb，用户 2026-11-27：
 * 「字幕取到了但内容为空怎么还有这么多字数，而且比【原文】的多的多」）。
 *
 * ## 为什么不能直接用 `current.raw_length`
 *
 * 那两个数字走**两条独立的异步链路**：
 *
 * | 位置 | 取值 | 来源 |
 * |---|---|---|
 * | 元信息「2911 字」 | `current.raw_length` | 列表接口（3 秒轮询） |
 * | 原文框「473 字」 | `ContentEditor` 自己算 | `/items/{id}/content` |
 *
 * 只要有一次"列表已切到新条目、详情还是旧的"（或反过来），
 * 两个数字就属于**不同条目**。用户看到 2911 vs 473 会直接怀疑软件坏了。
 *
 * ## 修法：原文有内容时，以正文为准
 *
 * `detailBody` 与原文框显示的是**同一个字符串**，所以用它的长度
 * 就保证"元信息字数 = 原文框字数"。详情还没加载完时回退到
 * `raw_length`（此时原文框显示"加载中"，不会同时出现两个数字）。
 *
 * 注意 `detailBody` 比 `raw_text` 多几十字（md 里的标题行、
 * `## 字幕/正文全文` 这类结构行），所以数字会比列表里略大 ——
 * 这没关系，**同源一致**比"和数据库字段严格相等"更重要。
 */
const shownCharCount = computed(() => {
  // 详情还没到 → **不给数字**（返回 null），让模板整块不渲染。
  //
  // v70bc（用户 2026-11-27 截图）：我上一版在这里回退到
  // `current.raw_length`，于是加载中的那一瞬显示「元信息 819 字 /
  // 原文 0 字」—— 把"两个数字串条"换成了"一个有数字一个没有"，
  // 仍然是种不一致，而且看起来更像坏了（有字数却没正文）。
  //
  // 原文框在加载时显示「加载中…」，元信息也一起不显示数字，
  // 两者同步：要么都有，要么都没有。
  if (loadingDetail.value) return null
  const body = String(detailBody.value || '')
  if (body.trim()) return body.trim().length
  // 详情已到但正文确实是空（转写还没跑完等）—— 这时显示 0 是对的，
  // 与原文框的空态文案一致。
  return 0
})

/** 正文框是否在编辑态（配图工具栏只在编辑时显示，v70r）。 */
const editorEditing = ref(false)

/** 正文框实例：失败说明的「手动补正文」要让它进入编辑态（批次 8.2）。 */
const bodyRef = ref(null)

const emptyHint = computed(() => {
  const it = current.value
  if (!it) {
    return '还没有待审阅的素材 —— 采集（链接或本地文件）完成后会出现在上方列表里，选中后正文显示在这里'
  }
  if (it.status === 'queued') {
    return '文件已收下，正在排队等采集，抓完正文会自动出现在这里'
  }
  if (it.status === 'extracting') {
    return '正在语音转写，完成后正文会自动出现在这里（不必刷新页面）'
  }
  if (it.status === 'extract_failed') {
    // 批次 8.2：失败说明已经在正文框上方那块（FailureNote）说清楚了，
    // 这里不再重复贴 error_detail（那是 Python 异常原文）。空态只说
    // "没有正文 + 下一步可以做什么"，两处分工不重叠。
    const what = it.failure?.title || '采集失败'
    return `${what}，所以这里没有正文。\n——用上方提示里的按钮处理，或点右上「✎ 编辑」自己写`
  }
  if (it.status === 'ai_failed') {
    return `${it.failure?.title || 'AI 总结失败'} —— 可直接在这里手写，或按上方提示重试`
  }
  return '（还没有正文 —— 点右上「✎ 编辑」可以自己写字）'
})
</script>

<template>
  <div class="card review-card">
    <!-- 标题行：删除放在最右、与核准卡同一位置与样式（v47 用户要求） -->
    <div class="card-title">
      <span>▤</span> 审阅
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); font-weight: 400; text-transform: none">
        采集完成待确认 · 原文暂存在缓存区，通过后才写入 A 层
      </span>
      <div class="spacer" style="flex: 1"></div>
      <!-- v71t：不再只给总数，把构成写出来，免得和任务栏「N 待审阅」对不上 -->
      <span v-if="files.length" class="badge" :title="`共 ${files.length} 篇：${fileBreakdown}`">
        {{ files.length }} 篇
        <span v-if="fileBreakdown" class="dim" style="font-weight: 400">· {{ fileBreakdown }}</span>
      </span>
      <!--
        v67：本地导入按钮已移回采集区（用户：「【导入视频/音频】应该在采集区，
        怎么到审核区了」）。审阅区的职责是"审已经采集到的东西"，
        不应该再放采集入口。
      -->
      <!--
        v70（用户 2026-11-22）：「多选全选在删除时不起作用，只能一个个删减」。
        以前这个按钮只看 current，勾选完全是装饰。现在多选态下它删的是
        **所有勾选项**，所以按钮文案必须跟着变（「删除 3 条」），
        否则用户点下去不知道会删掉几条。
      -->
      <button
        v-if="current || (multiMode && checked.size)"
        class="btn ghost sm"
        style="color: var(--danger)"
        :disabled="deleting || approving"
        :title="
          multiMode && checked.size
            ? `删除勾选的 ${checked.size} 条素材（含原文文件），不可恢复`
            : '删除这条素材（含原文文件），不可恢复'
        "
        @click="removeCurrent"
      >
        {{
          deleting ? '删除中…' : multiMode && checked.size ? `✕ 删除 ${checked.size} 条` : '✕ 删除'
        }}
      </button>
    </div>

    <!--
      v70z（用户 2026-11-24）：「文件名……放在【审核通过（A层）】的下一行」。

      原来文件名和操作按钮挤在**同一行**（左右两栏），文件名只剩很窄的
      横向空间，稍长就截成「22岁中国小伙大三措学,平常拿到…」。
      现在拆成两行：
        第 1 行：多选 / 全选 / 重命名 / 审阅通过
        第 2 行：文件名（两行高度，能显示更完整的标题）
      核准区（ReviewCard）同步改成这个结构。
    -->
    <!--
      批次 7：文件名 + 操作行抽成共享组件（`components/review/ReviewToolbar.vue`）。
      以前这里与加工区核准（ReviewCard）各写一份完全相同的模板与样式，
      改一处漏一处 —— 这个批次的起因就是改了这里忘了那里。

      结构（v70z 用户要求）：操作行在上、文件名行在下（两行高度）。
      重命名 + 审阅通过走 `#right`（v71i 去掉排版模板后 #left 已空）。
    -->
    <ReviewToolbar
      :items="files"
      :current-id="current?.id ?? null"
      :multi="multiMode"
      :checked="checked"
      :all-checked="allChecked"
      :multi-title="'勾选多条后可批量审阅通过'"
      empty-text="还没有待审阅的素材 —— 采集（链接或本地文件）完成后会出现在这里"
      :empty-diag="emptyDiag"
      :error="err"
      :loading="loadingList"
      @pick="selectOnly"
      @toggle="toggleCheck"
      @update:multi="multiMode = $event"
      @toggle-all="toggleAll"
      @multi-toggle="onMultiToggle"
    >
      <template #right>
        <button class="btn ghost sm" :disabled="!canAct" @click="renameCurrent">重命名</button>
        <button
          class="btn primary sm"
          :disabled="!canApprove || approving"
          :title="
            canApprove
              ? '写入 A 层（01_Inbox）并送入「AI 总结」候选'
              : '只有「待审阅」的素材可以通过'
          "
          @click="approve"
        >
          {{ approving ? '处理中…' : '审阅通过（A 层）' }}
        </button>
      </template>
    </ReviewToolbar>

    <!--
      v70j（用户 2026-11-23）：「采集完还是到不了这，而你的测试时能在这显示」。

      排查到三个会让审阅区**看起来是空的**、且全部静默的隐患：
        ① 列表有条目，但 `current` 为 null（选中 id 已不在列表里）→
           下面所有 `v-if="current"` 的块（徽标/正文框）整块不渲染，
           界面只剩「多选/重命名/审阅通过」几个按钮，看着就是"空的"；
        ② 接口报错写进 `err`，而 `err` 只渲染在 `v-if="current"` 的块里 →
           列表为空 + 请求失败时完全没有提示；
        ③ 只拉 100 条，超出部分永远看不到。
      这段在 current 为空时**明确给出原因**，不再让用户对着空白猜。
    -->
    <div v-if="!current && files.length" class="rv-meta">
      <span class="badge danger">列表有 {{ files.length }} 条，但没能选中任何一条</span>
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">点下面的文件名即可打开</span>
    </div>
    <div v-if="err && !files.length" class="rv-meta">
      <span class="badge danger">读取审阅列表失败：{{ err }}</span>
    </div>

    <!-- 元信息：状态 · 来源 · 字数。
         v60：这里不再放「详情 / 编辑」—— 内容框自带这两个按钮，
         用户说「有两组详情和编辑，去掉一组」。 -->
    <div v-if="current" class="rv-meta">
      <!--
        v70c/v70f（用户 2026-11-23 两次）：还没入库的素材都要能在审阅区看到。
        · queued     刚点开始采集、还没开始 → 「排队中」
        · extracting 正在抓/转写        → 「转写中」
        以前这两类根本不在列表里，用户导入 5 个视频后看到审阅区一片空白，
        以为文件丢了。现在明确标状态，用户知道"东西在，正在处理"。
      -->
      <span v-if="current.status === 'queued'" class="badge">排队中 · 马上开始</span>
      <span v-else-if="current.status === 'extracting'" class="badge accent">
        转写中 · 完成后自动刷新
      </span>
      <!--
        v70g（用户 2026-11-23）：失败条目以前**根本不进审阅区** ——
        素材采集失败后彻底消失，任务栏「失败 4」有数字，这里一条都看不到。
        现在显示出来，并把失败原因摆明（否则用户不知道发生了什么、
        也不知道该怎么办）。
      -->
      <span v-else-if="current.status === 'extract_failed'" class="badge danger">
        <!-- 批次 8.2：以前这里贴的是机器码（`采集失败 · asr_failed`），
             用户看不懂；现在用人话标题，细节在上方 FailureNote 里。 -->
        {{ current.failure?.title || '采集失败' }}
      </span>
      <span v-else-if="current.status === 'ai_failed'" class="badge danger">
        {{ current.failure?.title || 'AI 总结失败' }}
      </span>
      <!-- v70：采集完成后原文在缓存区等审阅，还没进 A 层 —— 徽标必须说清。 -->
      <span v-else-if="current.staged !== false" class="badge accent">待审阅 · 未入 A 层</span>
      <span v-else class="badge ok">已入 A 层</span>
      <!-- v70z（用户 2026-11-24）：「【本地导入】那一行没啥作用，感觉会误导，去掉吧」。
           以前这里显示「本地导入 · 305 字」，只留字数。 -->
      <!--
        v71t（用户 2026-11-30 第二次截图）：字数现在只在一个地方显示。

        截图里头部写着「待审阅 · 未入 A 层 5141 字」，紧接着正文框标题行
        又写「📄 原文 5141 字」—— 上下两行同一个数字，多余。
        正文框那处离内容更近、更常被读到，所以留它、去掉这里。

        注意 `shownCharCount` 本身**不能删**：下面「内容较短」那条提示
        还要用它判断阈值。
      -->
      <!--
        v70w（用户 2026-11-24）：「5 个待审阅，实际只有两个采集成功了」。

        实测：5 条都有完整正文，只是其中几条**视频本身就短**
        （最短那条 305 字，是一首诗的口播）。用户看到 305 字会以为
        "没采全"，但软件没有任何提示区分"短"和"失败"。

        所以字数偏少时主动说明，让用户自己判断要不要采信，
        而不是让他去猜是采集成功还是失败。
      -->
      <span
        v-if="shownCharCount !== null && shownCharCount > 0 && shownCharCount < 500"
        class="badge warn"
        style="font-size: calc(10px * var(--fs-scale, 1))"
        title="正文较少，可能视频本身较短，或转写被截断 —— 请点开正文自行确认"
      >
        内容较短
      </span>
      <div class="spacer" style="flex: 1"></div>
      <span v-if="err" class="badge danger">{{ err }}</span>
      <span v-if="loadingDetail" class="dim" style="font-size: calc(11px * var(--fs-scale, 1))">加载中…</span>
    </div>

    <!--
      v58：**只留一个内容框**。
      用户要求「原文详情 / 语音转写 / 排版结果只应存在一个」，所以：
        · 排过版 → 显示排版稿（入库也只用它）
        · 没排版 → 显示转写（有 ASR）或原文
      排版控件就在框上方一行，不再需要在别处找提示词。
    -->
    <!-- v64：本地导入进度（v67 已随按钮迁回采集区，这里不再展示） -->

    <!--
      v60：**唯一的内容框**（ContentEditor：阅读态带行号、编辑态富文本）。
      用户要求「所有编辑时的文本框统一改为原创稿这版，未编辑时统一改为行号那版，
      其他版本都可以去掉」——所以不再自造 textarea，也不再有两个框。
    -->
    <!-- v70p：正文框恒显（原来挂 v-if="current"，列表空时整块消失，
         与核准区不一致）。下方所有 current.xxx 都带 ?. 兜底。 -->
    <div class="rv-box">
      <!-- v66：正文框 + 转录卡 + 时间轴 + 配图工具栏 全在这一处，
           审阅通过时看到的就是这份内容。以前它们分散在另一张
           「正文与配图」卡里，审的人看不到自己在通过什么。 -->
      <!--
        v71e（用户 2026-11-28）：「内容提取不完整的要有记号作为提示」。
        正文明显少于音频时长应有的字数时（判据在后端 incomplete_reason），
        在这里给一条**醒目的窄条**。放在正文框**之前**而不是页面顶部：
        用户是在看这一段内容时判断"够不够"的，提示要挨着它。
      -->
      <div v-if="current?.content_warning" class="rv-warn" role="status">
        <span class="rv-warn-icon">⚠</span>
        <span class="rv-warn-text">{{ current.content_warning }}</span>
      </div>

      <MaterialShell :editing="editorEditing" @edit="bodyRef?.startEdit?.()">
        <ContentEditor
          v-model="editBody"
          ref="bodyRef"
          :label="bodyLabel"
          min-height="260px"
          max-height="48vh"
          :loading="loadingDetail"
          :empty-text="emptyHint"
          render-inline-images
          @save="saveBody"
          @editing-change="editorEditing = $event"
        />
      </MaterialShell>
    </div>
  </div>
</template>

<style scoped>
/* 通用：两行容器的默认（左右两栏）布局 */
.review-card {
  padding: 14px 16px 16px;
}

/*
  文件名区：**固定两行**高度。
  用户明确说「留两行区域显示文件名」——所以行数是死的，
  多了的文件横向滚动，不把整块撑高。
*/
.rv-box {
  margin-top: 8px;
}

.rv-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
  flex-wrap: wrap;
}

/* v67：上传进度样式已随按钮迁回采集区（CollectSection 的 .mb-uploads） */

/* 内容不完整提示条（v71e）。用告警色但**不用红**：这条不是错误，
   是"可能漏了内容"的提醒，红色会让人以为采集失败了。
   单行紧凑，不占正文空间（原来那条诊断横幅就是因为占三行被投诉的）。 */
.rv-warn {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 10px;
  margin-bottom: 8px;
  border-radius: var(--radius);
  border: 1px solid color-mix(in srgb, var(--warn) 40%, transparent);
  background: color-mix(in srgb, var(--warn) 10%, transparent);
  color: var(--warn);
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.5;
}
.rv-warn-icon {
  flex: none;
  font-size: calc(13px * var(--fs-scale, 1));
  line-height: 1.4;
}
.rv-warn-text {
  min-width: 0;
}
</style>
