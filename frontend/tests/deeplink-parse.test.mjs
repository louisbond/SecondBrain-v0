/**
 * parseDeepLink 断言（浏览器扩展深链解析）。
 * 用法：node tests/deeplink-parse.test.mjs
 */
import { parseDeepLink } from '../src/composables/useClipboardCapture.js'

let pass = 0
const fails = []
function eq(name, actual, expected) {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a === e) { pass += 1; return }
  fails.push(`${name}\n  actual   = ${a}\n  expected = ${e}`)
}

// 1 完整深链
const r1 = parseDeepLink({
  url: encodeURIComponent('https://www.bilibili.com/video/BV1xx411c7mD'),
  title: encodeURIComponent('测试视频'),
  source: 'ext'
})
eq('深链来源', r1.origin, 'extension')
eq('深链条数', r1.entries.length, 1)
eq('深链 URL', r1.entries[0].url, 'https://www.bilibili.com/video/BV1xx411c7mD')
eq('深链标题', r1.entries[0].title, '测试视频')

// 2 无 source 时按手动
eq('无 source', parseDeepLink({ url: encodeURIComponent('https://a.com/x') }).origin, 'manual')

// 3 无 url
eq('无 url', parseDeepLink({}).entries.length, 0)
eq('null query', parseDeepLink(null).entries.length, 0)

// 4 非法编码不崩
const r4 = parseDeepLink({ url: '%E0%A4%A', source: 'ext' })
eq('坏编码不抛', Array.isArray(r4.entries), true)

// 5 非 http 链接被拒
const r5 = parseDeepLink({ url: encodeURIComponent('ftp://a.com/x') })
eq('ftp 被拒', r5.entries.length, 0)
eq('ftp 有原因', r5.rejected.length, 1)

// 6 标题只给单条
const r6 = parseDeepLink({
  url: encodeURIComponent('https://a.com/1 https://a.com/2'),
  title: encodeURIComponent('合集')
})
eq('多条时标题不硬套', r6.entries.map((e) => e.title), ['', ''])

if (fails.length) {
  console.error(`FAIL ${fails.length} / ${pass + fails.length}`)
  for (const f of fails) console.error(' - ' + f)
  process.exit(1)
}
console.log(`PASS ${pass} assertions`)
