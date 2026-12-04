/**
 * taskStall 纯函数测试（v71）。
 *
 * 这个函数决定"要不要告诉用户任务卡住了" —— 误报会让用户以为软件坏了
 * 去重跑好任务，漏报就是他盯着一个永远不动的计时器等三个小时。
 * 两个方向都必须断言。
 *
 * 用法：node tests/task-stall.test.mjs
 */
import assert from 'node:assert'

import {
  STALL_MINUTES,
  isStalled,
  minutesSinceProgress,
  parseLocalStamp,
  stallText
} from '../src/composables/taskStall.js'

/** 固定"现在"，避免测试随时间漂移。 */
const NOW = new Date(2026, 10, 27, 20, 41, 0).getTime()
const at = (h, m) => new Date(2026, 10, 27, h, m, 0).getTime()

// ---- 时间戳解析：后端给的是**无时区本地时间** ----
assert.equal(parseLocalStamp('2026-11-27T20:06:23'), at(20, 6) + 23 * 1000)
assert.equal(parseLocalStamp('2026-11-27 20:06:23'), at(20, 6) + 23 * 1000, '空格分隔也要认')
assert.equal(parseLocalStamp(''), null)
assert.equal(parseLocalStamp(null), null)
assert.equal(parseLocalStamp('不是时间'), null)

// ---- 无进展分钟数 ----
const stuck = {
  state: 'run',
  job: { state: 'running', updated_at: '2026-11-27T20:06:23' },
  created_at: '2026-11-27T16:34:16'
}
assert.equal(minutesSinceProgress(stuck, NOW), 34, 'updated_at 距今 34 分钟')

// 没有 job 时退回 created_at（排队中的条目用它）
assert.equal(
  minutesSinceProgress({ state: 'wait', created_at: '2026-11-27T20:11:00' }, NOW),
  30
)

// 时间戳在未来（时钟回拨）→ 0，绝不出现负数
assert.equal(
  minutesSinceProgress({ job: { updated_at: '2026-11-27T23:00:00' } }, NOW),
  0
)

// 两边都没有 → null（调用方据此不渲染）
assert.equal(minutesSinceProgress({}, NOW), null)
assert.equal(minutesSinceProgress(null, NOW), null)

// ---- 卡住判定 ----
assert.equal(isStalled(stuck, NOW), true, '34 分钟没动 = 卡住')
assert.equal(isStalled(stuck, at(20, 11)), false, '只过了 5 分钟不算')
assert.equal(
  isStalled({ ...stuck, state: 'wait' }, NOW),
  false,
  '排队本来就不动，不算卡住'
)
assert.equal(isStalled({ ...stuck, state: 'done' }, NOW), false, '已完成不算')
assert.equal(isStalled({ ...stuck, state: 'fail' }, NOW), false, '已失败不算')
assert.equal(
  isStalled({ ...stuck, job: { state: 'pending', updated_at: '2026-11-27T20:06:23' } }, NOW),
  false,
  'job 还没 running（排队）不算'
)
assert.equal(isStalled(null, NOW), false)
assert.equal(isStalled({ state: 'run' }, NOW), false, '没有时间戳不误报')

// 边界：正好等于阈值 → 算卡住（"已经 10 分钟没动"就该提示）
const exactly = {
  state: 'run',
  job: { state: 'running', updated_at: '2026-11-27T20:31:00' }
}
assert.equal(minutesSinceProgress(exactly, NOW), STALL_MINUTES)
assert.equal(isStalled(exactly, NOW), true)

// ---- 文案 ----
assert.equal(stallText(null), '')
assert.equal(stallText(0), '0 分钟')
assert.equal(stallText(34), '34 分钟')
assert.equal(stallText(59), '59 分钟')
assert.equal(stallText(60), '1 小时')
assert.equal(stallText(95), '1 小时 35 分钟')
assert.equal(stallText(195), '3 小时 15 分钟')

// ---------------------------------------------------------------------------
// v71b：`elapsed_s` 改成「本次尝试」之后，两条并排的数字不能自相矛盾
//
// 任务条上并排显示：
//     ⏱ 01:42        ⚠ 已 12 分钟没有进展
// 一次只跑了 1 分 42 秒的任务不可能 12 分钟没动静 —— 这行字必须不可能出现。
//
// 正常路径不会产生（后端领取时 attempt_started_at 与 updated_at 同时写），
// 但迁移回填的老数据 / elapsed_s 退回 created_at / 时钟回拨会出现。
// 所以这里有硬夹取，测试锁住它。
// ---------------------------------------------------------------------------
const NOW2 = new Date(2026, 10, 27, 22, 0, 0).getTime()
const mk = (elapsed_s, upd, state = 'run') => ({
  state,
  elapsed_s,
  job: { state: 'running', updated_at: upd }
})

// 矛盾场景：本次尝试 95 秒，但 updated_at 是 12 分钟前 → 必须被夹到 ≤2 分钟
const contradictory = mk(95, '2026-11-27T21:48:00')
assert.equal(
  minutesSinceProgress(contradictory, NOW2),
  2,
  '⚠ 的分钟数必须被夹在「本次尝试时长」之内，否则和 ⏱ 自相矛盾'
)
assert.equal(
  isStalled(contradictory, NOW2),
  false,
  '本次尝试才跑 95 秒不能报卡住（会误报）'
)

// 真卡住：本次尝试跑了 40 分钟，其中 20 分钟没进展 → 照常报
const reallyStuck = mk(2400, '2026-11-27T21:40:00')
assert.equal(minutesSinceProgress(reallyStuck, NOW2), 20)
assert.equal(isStalled(reallyStuck, NOW2), true, '本次尝试久且没进展就该报')

// 刚领取（两个时间戳都是刚才）→ 不报
const justClaimed = mk(30, '2026-11-27T21:59:40')
assert.equal(minutesSinceProgress(justClaimed, NOW2), 0)
assert.equal(isStalled(justClaimed, NOW2), false)

// 老数据没有 elapsed_s → 不夹取（拿不到就不猜）
assert.equal(
  minutesSinceProgress(
    { state: 'run', job: { state: 'running', updated_at: '2026-11-27T21:48:00' } },
    NOW2
  ),
  12
)

// 夹取不会把"真卡住"压成 0：本次尝试 3 小时、2 小时没进展 → 报 2 小时
const longStuck = mk(3 * 3600, '2026-11-27T20:00:00')
assert.equal(minutesSinceProgress(longStuck, NOW2), 120)
assert.equal(isStalled(longStuck, NOW2), true)
assert.equal(stallText(minutesSinceProgress(longStuck, NOW2)), '2 小时')

console.log('task-stall: 全部断言通过')