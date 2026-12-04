/**
 * 审阅区的状态白名单（v70c 从 useWorkbenchReview.js 抽出）。
 *
 * 抽出的原因：本文件有 500 行棘轮。
 *
 * ## 两张白名单为什么必须分开
 *
 * 用户第一次反馈（v68）：「语音转写的内容并没有进审阅区」——
 * 那时只收 `extracted`，被误推进到 `pending_review` 的条目就消失了。
 *
 * 用户第二次反馈（2026-11-23）：「采集完了，审阅中根本显示不出内容」——
 * 采集当时条目还在 `extracting`（ASR 串行，5 个视频要依次转），
 * 而列表只收 `extracted` → 审阅区一片空白，用户以为文件丢了。
 *
 * 所以**展示**要把 `extracting` 也收进来（让人看到"东西在，正在处理"），
 * 但**审阅通过**不能放它过闸 —— 那时正文还是占位
 * `（等待本地视频转写）`，通过等于把占位写进 A 层。
 *
 * 这就是两张表：
 *   · REVIEWABLE     看得到（含转写中）
 *   · APPROVE_READY  点得动「审阅通过」（不含转写中）
 */

/**
 * 能在审阅区列表里显示的状态。
 *
 * v70f（用户 2026-11-23 第三次）：「5 个待审阅的，在审阅区域却找不到，
 * 文件入库前在前端应该显示在审阅区域」。
 *
 * ## v71u（用户 2026-11-30）：「你全放审阅区，那核准区是干什么用的」
 *
 * `pending_review` / `ai_failed` 移出。理由不是"看不见"，而是**职责越界**：
 *
 *   | 区域 | 数据身份 | 状态 | 动作 |
 *   |---|---|---|---|
 *   | 采集区·审阅 | 缓存区草稿，**未入 A 层** | extracted / extract_failed | 审阅通过 → 写 **A 层** |
 *   | 加工区·核准 | 已在 A 层、AI 已总结 | pending_review / ai_failed | 核准 → 写 **B 层** |
 *
 * 之前两边都收 `pending_review`，同一条素材在两个区域同时出现，
 * 而审阅区的按钮还写着「审阅通过（A 层）」—— 可它早就在 A 层了，
 * 按下去是空操作。用户截图里「6 篇」列在审阅区、核准区只有 3 条，就是这么来的。
 *
 * 保留 `extract_failed`：它同样停在缓存区、同样需要就地重试/补正文/删除。
 *
 * 判据现在是**单一的**：「还没写入 A 层」。与后端
 * `_REVIEW_QUEUE_STATUSES` 必须一致（`test_v71o_status_single_source` 守着）。
 */
export const REVIEWABLE = [
  // v71d（用户 2026-11-28）：queued/extracting 移出 —— 「采集中完毕再到
  // 审阅区显示」。还没采完的没有内容可审，进度看任务栏「N 采集中」。
  'extracted',
  // v70g（用户 2026-11-23）：「采集的文字还是没显示」的真正原因之一。
  //
  // `extract_failed`（抓取/转写失败）**以前不在这个列表里** ——
  // 素材采集失败后从审阅区彻底消失：任务栏「失败 4」有数字，
  // 但审阅区一条都看不到，用户完全不知道哪 4 条出了问题、为什么。
  //
  // 失败条目恰恰是最需要被看到的（要重试/补正文/删除）。
  'extract_failed'
]

/**
 * 允许「审阅通过」的状态（比 REVIEWABLE 窄）。
 *
 * ## v71u（2026-11-30）：`pending_review` / `ai_failed` 移出
 *
 * 它们本来在两张表里都有，所以「准入 ⊆ 展示」这条不变式一直成立。
 * 但本轮把它们从 REVIEWABLE 移出去之后，如果准入表还留着，
 * 就会指向**审阅区根本不会显示的状态** —— 不变式被打破，
 * `review-visibility.test.mjs` 当场报红（这正是它存在的意义）。
 *
 * 而且语义上也不该留：那两个状态已经在 A 层、跑过 AI，
 * 剩下的动作是核准区的事（核准 → 写 B 层），不是"审阅通过 → 写 A 层"。
 *
 * `extract_failed` 仍然不可通过（没有可入库的正文），所以准入只有
 * `extracted` 一个。
 */
export const APPROVE_READY = ['extracted']

/** 该条目是否要在审阅区显示。 */
export function isReviewable(item) {
  return Boolean(item) && REVIEWABLE.includes(item.status)
}

/** 该条目是否可以通过审阅（正文已就绪）。 */
export function isApproveReady(item) {
  return Boolean(item) && APPROVE_READY.includes(item.status)
}
