<script setup>
/**
 * 加工区 · 核准页（v41 拆成主壳 + 子组件；v0.12 去掉加工队列条）。
 *
 * 这里只做两件事：选条目、决定空态还是核准卡片。
 * 全部表单状态与业务逻辑在 `composables/useReview.js`，
 * 核准界面在 `views/process/` 下三个组件。
 *
 * v0.12（2026-11-18）：去掉「加工队列」横条 —— 有全局任务状态栏就够了。
 * 但**保留队列加载**：条目列表仍要跟着后台任务刷新
 * （采集提交后 worker 会把条目推进到 raw_ready / extract_failed，
 * 不刷新就一直显示「共 0 条」）。加载结果供 ReviewCard 之外的选择器使用。
 *
 * v0.13（2026-11-18）：「① AI 总结」区块从核准卡里**提出来**，
 * 放到核准区域之前 —— 生成与核准分成两块，生成区不再被核准卡的
 * 上下文（标题/手稿/入库按钮）挤在一起。
 */
import { onMounted, onUnmounted } from 'vue'
import ReviewCard from './process/ReviewCard.vue'
import ParseSection from './process/ParseSection.vue'
import { provideReview } from '../composables/useReview'

// v69i：`current` / `hasSummary` 不再在这里用 —— 核准卡改成始终渲染，
// 空态判断挪进了 ReviewCard 内部（见那个文件顶部的注释）。
const { loadQueue } = provideReview()

// 加工队列要跟着后台任务走：以前只有 onMounted 拉一次，
// 用户开着页面时新素材一直显示「共 0 条」，必须手动刷新才看得见。
// 顶栏任务条虽然 2s 轮询，但它只更新全局计数，不刷这个列表。
// loadQueue 在已有 current 时不会重选条目（selectItem 只在 !current 时调），
// 因此不会清掉用户正在写的手稿。
let queueTimer = null
onMounted(() => {
  queueTimer = setInterval(() => {
    // 页面在后台标签页时跳过，省得空转
    if (document.visibilityState === 'visible') loadQueue()
  }, 5000)
})
onUnmounted(() => {
  if (queueTimer) clearInterval(queueTimer)
})
</script>

<template>
  <div class="proc-page">
    <div class="proc-col">
      <!-- 核准区：内容自己滚，页面框架不滚 -->
      <div class="scroll-col">
        <!-- ① AI 总结：单独一块，**始终显示**（排在核准区域之前）。
             它不依赖「已选中条目」——选文件/粘文字都能独立用；
             而核准区需要一条素材才能填标题、手稿、标签。 -->
        <ParseSection />

        <!-- v69i（用户要求）：「图中的审阅和核准区域默认展开，就和有任务时的一样」。
             以前这里是 `ReviewCard v-if="current && hasSummary"` + 一个居中空态块 ——
             没选中素材时整块变成一行提示，用户看不出核准区该有哪些字段，
             也不知道自己缺什么。

             现在**始终渲染完整核准卡**（标题/摘要/手稿/标签/分区/入库按钮都在），
             只是内容为空、按钮禁用，并在顶部给一行说明。
             空态由 ReviewCard 内部用 `empty` 状态处理，不再在外层分叉。 -->
        <ReviewCard />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 加工区：纵向排（核准区） */
.proc-page {
  height: 100%;
  min-height: 0;
}
.proc-col {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
  min-height: 0;
}

/* 内容区自己滚：页面框架（顶栏/导航）不动，右侧长内容独立滚动。
   高度由 flex 自适应 —— 原来写死 calc(100vh - 300px)，比实际可用高度
   少了两百多像素，白白浪费屏幕。 */
.scroll-col {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding-right: 6px;
}
</style>
