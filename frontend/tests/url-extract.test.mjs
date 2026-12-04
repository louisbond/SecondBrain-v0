/**
 * extractUrls 纯函数断言（node 直接跑，无框架）。
 * 用法：node tests/url-extract.test.mjs
 */
import { extractUrls } from '../src/utils/urlExtract.js'

let pass = 0
const fails = []

function eq(name, actual, expected) {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a === e) {
    pass += 1
    return
  }
  fails.push(`${name}\n  actual   = ${a}\n  expected = ${e}`)
}

// 1 基本
eq('单个 URL', extractUrls('看这个 https://a.com/x 很好').urls, ['https://a.com/x'])
// 2 多条保序去重
eq('多条去重保序', extractUrls('https://a.com/1 和 https://b.com/2 再来一次 https://a.com/1').urls, [
  'https://a.com/1',
  'https://b.com/2'
])
// 3 中文标点
eq('中文标点剔除', extractUrls('链接：https://a.com/x，然后句号。').urls, ['https://a.com/x'])
// 4 右括号
eq('右括号剔除', extractUrls('（见 https://a.com/x）').urls, ['https://a.com/x'])
// 5 http
eq('http 也收', extractUrls('http://a.com/y').urls, ['http://a.com/y'])
// 6 无协议
eq('无协议不算', extractUrls('a.com/x 没有协议').urls, [])
// 7 无 URL
eq('纯文本', extractUrls('这里没有任何链接').urls, [])
// 8 超长拒收
const long = 'https://a.com/' + 'x'.repeat(5000)
const r8 = extractUrls(long)
eq('超长拒收 urls', r8.urls, [])
eq('超长拒收原因', r8.rejected.length, 1)
// 9 空输入
eq('空字符串', extractUrls('').urls, [])
eq('null 输入', extractUrls(null).urls, [])
// 10 多行
eq('多行多个', extractUrls('https://a.com/1\nhttps://a.com/2').urls, [
  'https://a.com/1',
  'https://a.com/2'
])
// 11 尾部斜杠与查询串
eq('查询串保留', extractUrls('https://a.com/x?id=1&b=2#f').urls, ['https://a.com/x?id=1&b=2#f'])
// 12 尾部英文句点
eq('英文句点剔除', extractUrls('see https://a.com/x.').urls, ['https://a.com/x'])

if (fails.length) {
  console.error(`FAIL ${fails.length} / ${pass + fails.length}`)
  for (const f of fails) console.error(' - ' + f)
  process.exit(1)
}
console.log(`PASS ${pass} assertions`)
