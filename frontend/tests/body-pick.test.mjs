/**
 * 正文有效性判断（v71ab，2026-12-01）。
 *
 * 用户报「告警说 3504 字，原文框却空」。根因是 `d.body || d.text`：
 * body（A 层 md）是转写占位（非空字符串），短路掉 text（raw_text 真正文）。
 *
 * 这些断言每条都必须能失败 —— 见文件末尾的证伪说明。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { pickBody, cleanBody, PENDING_PLACEHOLDER } from '../src/composables/review/bodyText.js'

const PENDING_MD = `（${PENDING_PLACEHOLDER}）

> 本条还在读取中，完成后会自动写入这里。
> 如果长时间没有内容，可以在任务栏点「重试」，或手动补正文。`
const REAL = '一'.repeat(3504)

test('md 是占位时，回退到 raw_text 的真正文', () => {
  const got = pickBody({ body: PENDING_MD, text: REAL })
  assert.equal(got.length, 3504, '占位 md 遮住了 raw_text 里的正文')
})

test('md 有真正文时，优先用 md（其中的音频嵌入/壳标题会被剥掉）', () => {
  const got = pickBody({ body: `![[a.mp3]]\n\n# 原始内容：x\n\n## 字幕/正文全文\n\n${REAL}`, text: '短' })
  assert.equal(got.length, 3504)
})

test('两边都是占位时，明确返回空串（触发空态，而不是显示占位）', () => {
  assert.equal(pickBody({ body: PENDING_MD, text: PENDING_MD }), '')
  assert.equal(pickBody(null), '')
})

test('用户自己写了占位那句话，正文不能被误删', () => {
  const mine = `（${PENDING_PLACEHOLDER}）\n\n我自己写的正文`
  assert.equal(cleanBody(mine), '我自己写的正文')
})

test('旧的 ASR 占位仍被识别', () => {
  assert.equal(cleanBody('（等待本地视频转写）'), '')
})
