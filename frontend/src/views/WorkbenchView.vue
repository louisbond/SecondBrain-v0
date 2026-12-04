<script setup>
/**
 * 采集区（v43 主壳瘦身为纯布局；v64 重排；v66 合并正文卡）。
 *
 * v64 用户实测反馈：「采集区-采集的格子里不该有语音转写/正文这些内容，
 * 这里只用来粘贴链接；采集到的内容统一放到审阅区看和审」。
 *
 * v66 用户实测反馈：「带有配图的这种文本框还存在，而且还不在审阅的格子里，
 * 那怎么审核通过嘛，要统一用原创稿那种文本框」。
 *
 * 所以现在只有两张卡，一屏从上到下就是「粘链接 → 看正文 → 审阅通过」：
 *   1) 采集格（CollectSection）：只负责粘贴链接 / 选识别策略 / 解析提交；
 *   2) 审阅区（ReviewSection）：本地音视频导入 + 待审阅列表 + 正文框
 *      （ContentEditor，与原创稿同款）+ 转录卡/时间轴/配图工具栏 +
 *      排版模板 + 审阅通过（唯一入口）+ 删除/重命名。
 */
import { provideWorkbench } from '../composables/useWorkbench'
import CollectSection from './workbench/CollectSection.vue'
import CollectHint from './workbench/CollectHint.vue'
import ReviewSection from './workbench/ReviewSection.vue'
import { useWorkbenchReview } from '../composables/review/useWorkbenchReview'

const { collectedItems, failedItems, pickTask } = provideWorkbench()

// v64：审阅区选中哪条，采集上下文（current）就切到哪条 ——
// 配图插入、转写视频、重新采集这些动作都作用在 current 上。
const { onPick } = useWorkbenchReview()
onPick((it) => {
  if (it && it.id) pickTask(it)
})
</script>

<template>
  <div class="wb-page">
    <div class="wb-col">
      <CollectHint :collected="collectedItems" :failed="failedItems" />

      <div class="wb-scroll">
        <!-- 采集格：只放「粘链接 → 解析」 -->
        <div class="card wb-merge">
          <CollectSection />
        </div>

        <!-- 审阅区：采集到的内容都在这看、在这审（v64）。
             v66：正文/转写框 + 转录卡 + 时间轴 + 配图工具栏全部收进这一张卡，
             不再有独立的「正文与配图」卡 —— 否则待审的正文和「审阅通过」
             分处两卡，审核时看不到自己在通过什么。 -->
        <ReviewSection />
      </div>
    </div>
  </div>
</template>

<style scoped>
.wb-page {
  height: 100%;
  min-height: 0;
}
.wb-col {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
  min-height: 0;
}

/* 可滚区域：采集格按内容高，审阅区与正文段依次往下排 */
.wb-scroll {
  flex: 1;
  min-height: 120px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow-y: auto;
  padding-right: 6px;
}

.wb-merge {
  padding: 10px 14px 12px;
  flex: 0 0 auto;
}
</style>
