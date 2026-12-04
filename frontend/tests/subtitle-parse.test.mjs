/**
 * parseSubtitle / toPlainText 断言。
 * 用法：node tests/subtitle-parse.test.mjs
 */
import { parseSubtitle, toPlainText, formatTime } from '../src/utils/subtitleParse.js'

let pass = 0
const fails = []
function eq(name, actual, expected) {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a === e) { pass += 1; return }
  fails.push(`${name}\n  actual   = ${a}\n  expected = ${e}`)
}

const SRT = `1
00:00:01,000 --> 00:00:03,500
第一句字幕

2
00:00:03,500 --> 00:00:06,000
第二句
换行也算同一段

3
00:00:06,000 --> 00:00:08,000
第三句 <i>斜体标签</i>
`

// 1 SRT 段数
eq('SRT 段数', parseSubtitle(SRT, 'srt').segments.length, 3)
// 2 时间轴
eq('SRT 首段 start', parseSubtitle(SRT, 'srt').segments[0].start, 1)
eq('SRT 首段 end', parseSubtitle(SRT, 'srt').segments[0].end, 3.5)
// 3 文本
eq('SRT 首段文本', parseSubtitle(SRT, 'srt').segments[0].text, '第一句字幕')
// 4 多行合并
eq('多行合并且去标签', parseSubtitle(SRT, 'srt').segments[1].text, '第二句 换行也算同一段')
// 5 HTML 标签剥离
eq('斜体标签剥离', parseSubtitle(SRT, 'srt').segments[2].text, '第三句 斜体标签')
// 6 纯文本
eq('纯文本拼接', toPlainText(parseSubtitle(SRT, 'srt').segments), '第一句字幕\n第二句 换行也算同一段\n第三句 斜体标签')

const VTT = `WEBVTT
NOTE 这是注释

00:00:00.000 --> 00:00:02.000
VTT 第一段

00:00:02.000 --> 00:00:04.000 align:start
VTT 第二段
`
// 7 VTT
eq('VTT 段数', parseSubtitle(VTT, 'vtt').segments.length, 2)
eq('VTT 首段文本', parseSubtitle(VTT, 'vtt').segments[0].text, 'VTT 第一段')
eq('VTT 忽略 NOTE', parseSubtitle(VTT, 'vtt').segments[1].text, 'VTT 第二段')

// 8 安全：script 当纯文本，不保留标签
const XSS = `1
00:00:00,000 --> 00:00:01,000
<script>alert(1)</script>正文
`
eq('script 被剥标签但保留文字', parseSubtitle(XSS, 'srt').segments[0].text, 'alert(1)正文')

// 9 坏格式不抛
eq('空字符串', parseSubtitle('', 'srt').segments.length, 0)
eq('null', parseSubtitle(null, 'srt').segments.length, 0)
eq('乱码文本', parseSubtitle('这不是字幕文件', 'srt').segments.length, 0)
eq('时间轴错乱', parseSubtitle('1\n坏时间轴\n内容', 'srt').segments.length, 0)

// 10 时间格式化
eq('formatTime 0', formatTime(0), '00:00')
eq('formatTime 65.4', formatTime(65.4), '01:05')
eq('formatTime 3725', formatTime(3725), '01:02:05')

// 11 自动识别扩展名
eq('按内容识别 srt', parseSubtitle(SRT).segments.length, 3)
eq('按内容识别 vtt', parseSubtitle(VTT).segments.length, 2)

if (fails.length) {
  console.error(`FAIL ${fails.length} / ${pass + fails.length}`)
  for (const f of fails) console.error(' - ' + f)
  process.exit(1)
}
console.log(`PASS ${pass} assertions`)
