/**
 * 排队位置与预计等待的文案（批次 4）。
 *
 * 为什么抽出来：任务栏浮层（TaskGroupPop）和队列页（QueueView）都要显示
 * 同一件事。各写一份的结果是"改了一处忘了另一处"，用户在两个地方看到
 * 两种说法 —— 这个项目已经因为同类问题踩过（状态口径两套）。
 *
 * 数据来源：`/api/workbench/status` 每条 item 的 `queue_position` /
 * `queue_eta_s`（后端按调度器同一套排序算，见 `JobQueue.pending_items`）。
 */

/** 秒 → 「约 2 分钟」。0 / 无效值返回空串（队首不显示等待）。 */
export function etaText(seconds) {
  const s = Number(seconds || 0)
  if (!Number.isFinite(s) || s <= 0) return ''
  if (s < 60) return `约 ${Math.max(1, Math.round(s))} 秒`
  const m = Math.round(s / 60)
  if (m < 60) return `约 ${m} 分钟`
  const h = Math.floor(m / 60)
  const rest = m % 60
  return rest ? `约 ${h} 小时 ${rest} 分` : `约 ${h} 小时`
}

/**
 * 一行的位置文案。
 *
 * 队首特殊处理：正在跑的说「进行中」，还没开跑的说「下一个」——
 * 显示「#1 · 约 0 秒」既没信息量又像卡住了。
 */
export function queueText(item) {
  const pos = Number(item?.queue_position || 0)
  if (!pos) return ''
  if (pos === 1) return item?.state === 'run' ? '进行中' : '下一个'
  const eta = etaText(item?.queue_eta_s)
  return eta ? `#${pos} · ${eta}` : `#${pos}`
}

/** hover 提示用的完整说明。 */
export function queueTitle(item) {
  const pos = Number(item?.queue_position || 0)
  if (!pos) return ''
  const eta = etaText(item?.queue_eta_s)
  const head = `队列里排第 ${pos} 个`
  return eta ? `${head}；前面还有${eta.replace('约 ', '约 ')}` : head
}
