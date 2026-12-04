/**
 * deriveTranscript 纯函数断言。
 * 用法：node tests/transcript-derive.test.mjs
 */
import { deriveTranscript } from '../src/composables/useTranscript.js'

let pass = 0
const fails = []
function eq(name, actual, expected) {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a === e) { pass += 1; return }
  fails.push(`${name}\n  actual   = ${a}\n  expected = ${e}`)
}

// 1 平台字幕
eq('平台字幕', deriveTranscript({ subtitle_type: 'cc', has_subtitle: true }).source, 'platform')
// 2 B 站 AI 字幕
eq('AI 字幕', deriveTranscript({ subtitle_type: 'ai-zh', has_subtitle: true }).source, 'ai')
// 3 ASR 转写
eq('ASR', deriveTranscript({ asr: true }).source, 'asr')
// 4 无字幕
eq('无字幕', deriveTranscript({ has_subtitle: false, asr: false }).source, 'none')
// 5 字段全缺（无正文）
eq('字段全缺', deriveTranscript({}).source, 'unknown')
eq('null item', deriveTranscript(null).source, 'unknown')
// 5b 有正文无标记 → 本地文本
eq('有正文无标记', deriveTranscript({ raw_text: '一段文字' }).source, 'text')
eq('本地文本标签', deriveTranscript({ raw_text: 'x' }).label, '本地文本')
// 6 优先级：AI 字幕优先于 asr 标记
eq('AI 优先于 asr', deriveTranscript({ subtitle_type: 'ai-en', asr: true }).source, 'ai')
// 7 segments 有无
eq('有 segments', deriveTranscript({ segments: [{ start: 0, end: 2, text: 'a' }] }).hasTimeline, true)
eq('空 segments', deriveTranscript({ segments: [] }).hasTimeline, false)
eq('无 segments 字段', deriveTranscript({}).hasTimeline, false)
// 8 中文标签
eq('平台字幕标签', deriveTranscript({ subtitle_type: 'cc' }).label, '平台字幕')
eq('ASR 标签', deriveTranscript({ asr: true }).label, 'ASR 转写')
// 9 纯文本兜底：没有 segments 但有 raw_text 时仍可展示
eq('纯文本兜底', deriveTranscript({ asr: true, raw_text: 'a\nb' }).hasBody, true)
// 10 段数与字数
const t = deriveTranscript({
  segments: [
    { start: 0, end: 2, text: '第一段' },
    { start: 2, end: 4, text: '第二段' }
  ],
  raw_text: '第一段第二段'
})
eq('段数', t.segmentCount, 2)
eq('字数按 segments', t.charCount, 6)

// 11 嵌套结构（工作台 current：{item:{...}, asr, bodyLines}）
const nested = deriveTranscript({
  item: { id: 1, title: '嵌套素材', status: 'extracted' },
  asr: false,
  bodyLines: ['第一行', '第二行']
})
eq('嵌套：取到正文', nested.hasBody, true)
eq('嵌套：字数', nested.charCount, 7)
// 12 body 字段
eq('body 兜底', deriveTranscript({ body: 'abc' }).hasBody, true)
// 13 嵌套 + 顶层 title 不被内层覆盖
eq('顶层优先', deriveTranscript({ item: { title: '内层' }, title: '顶层' }).source, 'unknown')

if (fails.length) {
  console.error(`FAIL ${fails.length} / ${pass + fails.length}`)
  for (const f of fails) console.error(' - ' + f)
  process.exit(1)
}
console.log(`PASS ${pass} assertions`)
