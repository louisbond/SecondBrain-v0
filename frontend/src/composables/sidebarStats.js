/**
 * 侧边栏四项统计的派生（纯函数，v71t）。
 *
 * ## 为什么单独成文件
 *
 * 它本来是写在 `App.vue` 里的一段 computed。加进去之后
 * `src/` 根目录（App.vue + main.js）总行数 515 > 500 额度，
 * `frontend_structure_test.py` 的目录预算闸直接红。
 *
 * 那条闸的存在意义就是"该拆目录分层了，不是删注释"——
 * 所以按它的指引把这段**纯派生逻辑**挪出来，而不是把注释删薄。
 *
 * 顺带好处：node 直跑的测试可以 import 它（不依赖 Vue 运行时）。
 *
 * ## 业务规则
 *
 * 只返回**计数大于 0** 的项。用户 2026-11-30 第二次截图指出
 * 「你改的不够吧」——说的就是左边栏「失败任务 0」这类纯噪音还挂着。
 *
 * 失败也不留例外：0 失败是常态，天天挂个 0 只会训练用户忽略这块区域；
 * 真出问题时它会带着数字出现，那时才值得占位。这与任务栏隐藏 0 值
 * 分组的判断保持一致 —— **同一界面里两个地方对 0 值的态度必须相同**。
 */

/**
 * 构造侧边栏统计行。
 *
 * @param {object} opts
 * @param {object} opts.week  本周统计（`/api/recap/week` 之类），可能为 {}
 * @param {object} opts.stats 全局统计（`useGlobalTasks` 的 stats）
 * @param {number} opts.failedCount 失败任务数（ai_failed + extract_failed）
 * @returns {Array<{key:string,label:string,count:number,to:string,filter?:string,tone?:string}>}
 */
export function buildSidebarStats({ week, stats, failedCount }) {
  const w = week || {}
  const st = stats || {}

  const rows = [
    {
      key: 'week',
      label: '本周采集',
      count: Number(w.collected_week ?? st.week ?? 0),
      to: '/workbench'
    },
    {
      key: 'pending',
      label: '库中待核准',
      count: Number(w.pending_review ?? st.pending_review ?? 0),
      to: '/process',
      tone: 'accent'
    },
    {
      key: 'created',
      label: '本周创作',
      count: Number(w.created_notes_week ?? 0),
      to: '/original'
    },
    {
      key: 'failed',
      label: '失败任务',
      count: Number(failedCount || 0),
      to: '/status',
      filter: 'fail',
      tone: 'danger'
    }
  ]

  // 计数为 0 的整行不渲染（含失败）—— 见文件头说明
  return rows.filter((r) => r.count > 0)
}
