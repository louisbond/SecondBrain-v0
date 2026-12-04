/**
 * deriveStage 断言。
 * 用法：node tests/stage-derive.test.mjs
 */
import { deriveStage, STAGE_SEQUENCE } from '../src/composables/stageDerive.js'

let pass = 0
const fails = []
function eq(name, actual, expected) {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a === e) { pass += 1; return }
  fails.push(`${name}\n  actual   = ${a}\n  expected = ${e}`)
}

// 0 阶段序列固定顺序
eq('阶段数与顺序', STAGE_SEQUENCE.map((s) => s.key), [
  'collect', 'subtitle', 'asr', 'ocr', 'ai', 'store'
])

// 1 各 kind 映射
eq('extract → 采集', deriveStage('extract', '').key, 'collect')
eq('subtitle → 字幕', deriveStage('subtitle', '').key, 'subtitle')
eq('asr → 转写', deriveStage('asr', '').key, 'asr')
eq('ocr → 识别', deriveStage('ocr', '').key, 'ocr')
eq('ai → AI', deriveStage('ai', '').key, 'ai')
eq('embed → 入库', deriveStage('embed', '').key, 'store')
eq('reindex → 入库', deriveStage('reindex', '').key, 'store')

// 2 中文标签
eq('asr 标签', deriveStage('asr', '').label, '语音转写')
eq('subtitle 标签', deriveStage('subtitle', '').label, '获取字幕')

// 3 索引
eq('collect index', deriveStage('extract', '').index, 0)
eq('store index', deriveStage('embed', '').index, 5)

// 4 未知兜底
eq('未知 kind', deriveStage('weird', '').key, 'unknown')
eq('null kind', deriveStage(null, '').key, 'unknown')
eq('未知不抛', deriveStage(undefined, undefined).index, -1)

// 5 用 message 细化：B 站字幕抓取
eq('message 含字幕', deriveStage('extract', '下载字幕中').key, 'subtitle')
eq('message 含 asr', deriveStage('extract', '正在转写').key, 'asr')

if (fails.length) {
  console.error(`FAIL ${fails.length} / ${pass + fails.length}`)
  for (const f of fails) console.error(' - ' + f)
  process.exit(1)
}
console.log(`PASS ${pass} assertions`)
