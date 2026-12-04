/**
 * 「这条任务是不是卡住了」的判定（纯函数）。
 *
 * ## 用户看到的现象（2026-11-27 交付总监实测）
 *
 * 采集区/任务栏上一条语音转写显示「50% ⏱ 3:29:10」，之后三个半小时里
 * 除了秒数在涨，**没有任何"可能卡住了"的提示，也没有可点的出口**。
 * 用户能做的只有一直盯着那个计时器。
 *
 * ## 根因
 *
 * 界面拿 `jobs.created_at` 算「已用时」，而这条 job 行被 reclaim 重试了
 * 11 次（attempts=11）—— 同一个 job id 反复跑，计时和进度都**从上一次
 * 尝试继承**，所以它既不准也不会停。更要紧的是：**没有任何一处读
 * `jobs.updated_at`**。它一直在库里更新（worker 每次报进度都写），
 * 后端也早就通过 `/api/workbench/status` 的 `item.job.updated_at` 透出来了，
 * 但前端没有一个人用它判断"多久没动了"。
 *
 * ## 所以这里只做一件事
 *
 * 用 `updated_at` 与当前时间的差判断"多久没有进展"，不猜、不换算，
 * 也不去动 elapsed_s（那是"这个 job 一共被养了多久"，与"本次尝试跑了多久"
 * 是两件事，后者要后端在 reclaim 时重置 —— 见交给后端的字段需求）。
 *
 * ## 为什么放在 composables/ 而不是 utils/
 *
 * `frontend_structure_test.py` 给每个目录定了总行数额度，utils/ 只剩 24 行
 * 余量（526/550），放不下一整个文件；composables/ 有余量。
 * 目录分层该动的时候再动，不为这一条纯函数去调额度表。
 */

/**
 * 多久没进展就算「可能卡住」（分钟）。
 *
 * 取 10 而不是 3：转写的进度回调是**按音频分段**报的
 * （`识别语音 N 段 · x/y s`），一段几分钟的长音频天然会安静几分钟；
 * 而"下载并抽取音频"这一段完全没有中间进度，慢网下同样安静很久。
 * 3 分钟会天天误报，10 分钟才开始有诊断价值（用户实测那条 34 分钟）。
 */
export const STALL_MINUTES = 10

/**
 * 解析后端给的时间戳。
 *
 * 后端 `now_iso()` 是**本地时间且不带时区**（`2026-11-27T20:06:23`），
 * 所以不能 `new Date(str)` 一把梭：Safari/WebView2 对无时区 ISO 的解析
 * 不一致，有的当 UTC 有的当本地 —— 差 8 小时会得出"未来时间"。
 * 这里显式按本地时间拼。
 *
 * @param {unknown} iso
 * @returns {number|null} 毫秒时间戳；解析不了返回 null
 */
export function parseLocalStamp(iso) {
  const s = String(iso || '').trim()
  if (!s) return null
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?$/)
  if (!m) return null
  const [, y, mo, d, h, mi, sec, frac] = m
  const ms = frac ? Number(`0.${frac}`) * 1000 : 0
  const t = new Date(
    Number(y),
    Number(mo) - 1,
    Number(d),
    Number(h),
    Number(mi),
    Number(sec || 0),
    Math.round(ms)
  ).getTime()
  return Number.isFinite(t) ? t : null
}

/**
 * 这条任务已经多久没有进展（分钟）。拿不到时间戳返回 null。
 *
 * 优先用 `job.updated_at`；没有 job 时退回条目自己的 `created_at`
 * （排队中、还没有 job 的条目用它，此时"多久没动"就是"排了多久"）。
 *
 * ## v71b：上限压在「本次尝试已跑多久」之内
 *
 * 后端 v71 把 `elapsed_s` 改成**本次尝试**时长（`attempt_started_at`），
 * 而这里算的是"上次进展是多久前"。两者并排显示在任务条上：
 *
 *     ⏱ 01:42        ⚠ 已 12 分钟没有进展
 *
 * 这行字**自相矛盾** —— 一次才跑了 1 分 42 秒的任务，不可能 12 分钟没动静。
 * 正常路径不会出现（`_claim_next` 领取时 `attempt_started_at` 与
 * `updated_at` 一次性写成同一个值），但下面三种情况会出现：
 *   · 迁移回填的老数据：`attempt_started_at` 用 `updated_at` 反推，
 *     而 `updated_at` 之后又被 reclaim 刷过；
 *   · `attempt_started_at` 为空、`_elapsed_of` 退回 `created_at`；
 *   · 机器时钟回拨。
 *
 * 不能靠"后端保证"来回避：界面一旦把两个矛盾数字并排摆出来，用户
 * 就会认为软件坏了（这正是本轮要消灭的那类 bug）。
 * 所以这里做**硬夹取**：没进展时长不可能超过本次尝试时长。
 * 夹取之后矛盾消失；真卡住时（本次尝试确实跑很久且没进展）照常报警。
 *
 * @param {object|null|undefined} item
 * @param {number} [nowMs]
 * @returns {number|null}
 */
export function minutesSinceProgress(item, nowMs = Date.now()) {
  if (!item) return null
  const stamp = parseLocalStamp(item.job?.updated_at) ?? parseLocalStamp(item.created_at)
  if (stamp === null) return null
  const diff = nowMs - stamp
  // 时间戳在未来（机器时钟回拨/时区错位）→ 当作 0，绝不显示负数分钟
  if (!Number.isFinite(diff)) return null
  const idle = Math.max(0, Math.floor(diff / 60000))

  // 本次尝试已跑多久（后端 elapsed_s；拿不到就不夹）
  const attempt = Number(item.elapsed_s)
  if (Number.isFinite(attempt) && attempt >= 0) {
    const capMin = Math.floor(attempt / 60)
    // 允许 1 分钟的粒度误差：两个时间戳来自同一次写入，跨整分钟边界时
    // 会差 1 分钟（例如 attempt=95s 而 idle 被算成 2 分钟）。
    return Math.min(idle, capMin + 1)
  }
  return idle
}

/**
 * 这条是不是「可能在跑但已经不动了」。
 *
 * ## 只判 `state === 'run'`
 *
 * `state` 是后端给的四分类（run / wait / done / fail）。只有 `run` 的条目
 * 才承诺"现在应该有人在动它"；`wait`（排队）本来就不动，`done`/`fail`
 * 已经结束 —— 对它们报"卡住"是误报。
 *
 * 另外要求**有 job 在 running**：`state=run` 也可能是残留（后端把
 * `extracting` 恒标 run），没有 job 就没有"上一次进展"可言。
 *
 * @param {object|null|undefined} item
 * @param {number} [nowMs]
 * @returns {boolean}
 */
export function isStalled(item, nowMs = Date.now()) {
  if (!item) return false
  if (String(item.state || '') !== 'run') return false
  const jobState = String(item.job?.state || '')
  if (jobState && jobState !== 'running') return false
  const mins = minutesSinceProgress(item, nowMs)
  return mins !== null && mins >= STALL_MINUTES
}

/**
 * 「已 N 分钟没有进展」里的 N 文案。
 *
 * 超过 2 小时按小时说 —— 「已 195 分钟没有进展」既长又要数一遍。
 *
 * @param {number|null} mins
 * @returns {string} 没有值返回空串（调用方据此不渲染）
 */
export function stallText(mins) {
  if (mins === null || mins === undefined) return ''
  if (mins < 60) return `${mins} 分钟`
  const h = Math.floor(mins / 60)
  const m = mins % 60
  return m ? `${h} 小时 ${m} 分钟` : `${h} 小时`
}
