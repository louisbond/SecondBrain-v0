/**
 * 审阅区的「激活 / 停用」生命周期（v71r，2026-11-30）。
 *
 * ## 为什么单独一个文件
 *
 * ① `useWorkbenchReview.js` 已贴着 700 行棘轮，加不进去；
 * ② 更重要：这段逻辑解决的是一个**独立的结构性缺陷**，值得单独说清。
 *
 * ## 它解决什么
 *
 * `useWorkbenchReview` 是**模块级单例**（`_ctx` 缓存），
 * 而 `onMounted` / `onUnmounted` 注册到的是**调用 createReviewContext 时
 * 的那个组件实例** —— 也就是第一次进入采集区的 `ReviewSection`。
 *
 * 于是出现这个致命的生命周期断链：
 *
 *   ① 首次进入采集区 → _ctx 创建 → onMounted 注册 → 轮询启动 ✅
 *   ② 切到别的页 → ReviewSection 卸载 → onUnmounted 停掉轮询
 *   ③ 再切回采集区 → ReviewSection 重新挂载，
 *      但 **onMounted 不会再执行**（钩子绑在已销毁的实例上）
 *   ④ → **轮询永久停止**，此后只有手工操作才会刷新列表
 *
 * ## 实测症状（用户 2026-11-30 截图 + 日志）
 *
 *   · 任务栏「5 待审阅」（它的轮询在 useGlobalTasks，不受影响）
 *   · 审阅区列表为空，14 分钟里 `review-queue` 一次请求都没有
 *   · 用户感受是「非得重启才能刷新」
 *
 * ## 修法
 *
 * 把启动/停止暴露成 `activate()` / `deactivate()`，
 * 由宿主组件在**自己的** onMounted / onUnmounted 里调用 ——
 * 每次挂载都重新启动，生命周期与组件对齐。
 */

/**
 * 创建一组「激活 / 停用」控制器。
 *
 * @param {object} ctx 审阅区上下文（需要 loadLayoutPrompts / loadList /
 *   selectedId / current / loadDetail）
 * @param {Function} startPoll `startReviewPoll`，注入是为了便于测试
 * @returns {{activate: Function, deactivate: Function}}
 */
export function createReviewLifecycle(ctx, startPoll) {
  let stopPoll = null

  /**
   * 宿主组件挂载时调用：首屏加载 + 启动轮询。
   *
   * 幂等：重复调用不会启两份轮询（先 stop 再 start）。
   */
  async function activate() {
    await ctx.loadLayoutPrompts()
    await ctx.loadList()
    if (ctx.current.value) {
      ctx.selectedId.value = ctx.current.value.id
      await ctx.loadDetail(ctx.selectedId.value)
    }
    // 轮询（兜底）+ 数据变化订阅（精确，别处删了立刻刷新）。
    // 合并在 startReviewPoll 里，自己发的事件跳过，避免重复请求。
    stopPoll?.()
    stopPoll = startPoll(ctx.loadList, ({ source }) => source === 'review')
  }

  /** 宿主组件卸载时调用：停轮询，避免泄漏。 */
  function deactivate() {
    stopPoll?.()
    stopPoll = null
  }

  return { activate, deactivate }
}
