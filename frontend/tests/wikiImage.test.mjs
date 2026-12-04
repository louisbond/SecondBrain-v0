/**
 * `![[...]]` 图片嵌入的渲染测试（v70z）。
 *
 * 用户 2026-11-24：「阅读显示不出插入的图谱」——选择文件插入的。
 * 实测是一条完整断链：文件存对了、引用写对了，但浏览器里没有 URL 能取到它。
 */
import assert from 'node:assert'
import { renderMarkdown } from '../src/utils/markdown.js'

// 1) 图片嵌入要变成 <img>，且指向 /api/upload/file
const img = String(
  renderMarkdown('![[assets/屏幕截图_2026-11-24_141456.png]]调查')
)
assert.ok(img.includes('<img'), `应渲染成图片，实际：${img}`)
assert.ok(
  img.includes('/api/upload/file?path='),
  `应指向取文件接口，实际：${img}`
)

// 2) **关键回归**：文件名里的下划线不能被斜体规则吃掉
//    实测曾经的 bug：src 里出现 <em>2026-11-24</em> → 404
assert.ok(!img.includes('<em>'), `文件名下划线被当成斜体了：${img}`)
assert.ok(
  img.includes('2026-11-24'),
  `文件名被破坏，应完整保留 2026-11-24：${img}`
)

// 3) 非图片的 ![[...]] 仍按链接处理（不当图片）
const audio = String(renderMarkdown('![[assets/a.mp3]]'))
assert.ok(audio.includes('wikilink'), `音频应是链接，实际：${audio}`)
assert.ok(!audio.includes('<img'), `音频不该渲染成图片：${audio}`)

// 4) 普通双链不受影响
const link = String(renderMarkdown('[[某篇笔记]]'))
assert.ok(link.includes('data-wikilink="某篇笔记"'), `双链坏了：${link}`)

// 5) 中文文件名要正确 URL 编码
const cn = String(renderMarkdown('![[assets/中文名.png]]'))
assert.ok(cn.includes('%E4%B8%AD%E6%96%87'), `中文文件名没编码：${cn}`)

console.log('wikiImage.test.mjs 全部通过')
