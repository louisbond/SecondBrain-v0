/**
 * emptyDiag 纯函数测试（v70t）。
 *
 * 这个函数是用来定位"审阅区为什么空"的 —— 它本身绝不能出错，
 * 否则用户会看到一个更莫名其妙的提示。
 */
import assert from 'node:assert'
import { buildEmptyDiag } from '../src/composables/review/emptyDiag.js'

// 有数据 → 不提示
assert.equal(buildEmptyDiag(3, { review: 3, by_status: { extracted: 3 } }), '')

// 队列空 + 统计也说 0 → 真的没有素材，不提示（这是正常状态）
assert.equal(buildEmptyDiag(0, { review: 0, by_status: {} }), '')

// 没有 stats（接口没回来）→ 不硬报，避免误导
assert.equal(buildEmptyDiag(0, null), '')

// 队列 0 但统计里有 extracted → 必须提示，且写出数字与状态明细
const msg = buildEmptyDiag(0, {
  review: 2,
  by_status: { extracted: 2, reviewed: 1 }
})
assert.ok(msg.includes('2 条'), `应包含预期条数，实际：${msg}`)
assert.ok(msg.includes('0 条'), `应包含队列数字，实际：${msg}`)
assert.ok(msg.includes('extracted=2'), `应包含状态明细，实际：${msg}`)
assert.ok(msg.includes('刷新'), `应给出下一步，实际：${msg}`)

// **回归（v70aa）**：白名单里**任何**状态有值都算"审阅区应有"，
// 不能被漏掉（以前只看 extracted 会漏）。
//
// v71u（2026-11-30）：pending_review / ai_failed 已移出白名单
// （用户「那核准区是干什么用的」），所以用例改用仍在白名单里的
// extract_failed —— 要守的是"别只认 extracted"这个逻辑，不是那两个具体状态。
const msg2 = buildEmptyDiag(0, {
  review: 0,
  by_status: { extract_failed: 3 }
})
assert.ok(msg2.includes('3 条'), `白名单总和应为 3，实际：${msg2}`)
assert.ok(msg2.includes('extract_failed=3'), `应含 extract_failed，实际：${msg2}`)

// 已不在审阅区的状态（pending_review / ai_failed）不应再触发提示
assert.equal(
  buildEmptyDiag(0, { review: 0, by_status: { pending_review: 1, ai_failed: 2 } }),
  ''
)

// reviewed / raw_ready 不在队列白名单里 → 有值也不该触发提示
assert.equal(
  buildEmptyDiag(0, { review: 0, by_status: { reviewed: 2, raw_ready: 3 } }),
  ''
)

// 队列比统计多（理论上不该发生）→ 不提示
assert.equal(buildEmptyDiag(3, { review: 1, by_status: { extracted: 1 } }), '')

console.log('emptyDiag.test.mjs 全部通过')