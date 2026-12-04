/**
 * 正文清洗（v70c 从 useWorkbenchReview.js 抽出）。
 *
 * 抽出的原因：本功能加完后 useWorkbenchReview.js 超过 500 行棘轮。
 * 逻辑本身很小，但必须说清"为什么不能直接显示原始正文"。
 *
 * ## 问题
 *
 * 导入本地视频时，A 层 md 先写一个**占位**正文：
 *
 * ```markdown
 * # 原始内容：<hash>
 *
 * ## 字幕/正文全文
 *
 * （等待本地视频转写）
 * ```
 *
 * 转写完成后 worker 会把真实正文写进同一份文件。但「转写中」这个中间态
 * 会被用户看到 —— 如果界面把占位当正文渲染，用户看到的就是
 * 「正文内容 =（等待本地视频转写）」这一句，会以为转写结果就长这样
 * （用户 2026-11-23：「审阅中根本显示不出内容」，有一半是这个原因）。
 *
 * ## 做法
 *
 * 把占位行剔掉，并把只剩 markdown 骨架（标题行 / 空行）的情况也当空，
 * 于是内容框走「空态」分支，显示"正在转写，完成后自动出现"。
 */

/** A 层 md 里转写尚未完成时的占位文字（见 items.py / pipeline.py）。 */
export const ASR_PLACEHOLDER = '等待本地视频转写'

/**
 * `inbox_doc.PLACEHOLDER_PENDING` 的首句。
 *
 * v71ab：采集阶段 md 写的是这一整段（首句 + 两条 `>` 说明）。
 * 以前 cleanBody 只认 ASR_PLACEHOLDER，于是这段占位被当成"有正文"
 * —— `d.body || d.text` 短路后 raw_text 里真正的 3504 字永远不显示。
 */
export const PENDING_PLACEHOLDER = '尚未取到字幕/正文'

/**
 * 判断一行是否**就是**那行占位。
 *
 * 不能只查"包含关键词"：用户完全可能在自己的笔记里写到
 * 「等待本地视频转写」这句话（比如记一条待办），
 * 那样会把他的正文整行删掉。所以要求整行去掉括号/空白后
 * **恰好等于**占位文字才算占位。
 *
 * 实际写进 md 的形式是 `（等待本地视频转写）`（全角括号）。
 */
function isPlaceholderLine(line) {
  const t = line
    .trim()
    // 去掉包裹的括号（全角/半角都认）与 markdown 强调符
    .replace(/^[（(【[]+|[）)】\]]+$/g, '')
    .replace(/[*_`~]{1,3}/g, '')
    .trim()
  return t === ASR_PLACEHOLDER || t === PENDING_PLACEHOLDER
}

/**
 * 整段占位（首句 + `>` 说明行）识别。
 *
 * 只按行剔首句会留下两条 `>` 说明，那仍然算"有正文"。
 * 判据：首句命中占位，且剩余非空行全是 `>` 引用说明。
 */
function isWholePlaceholder(text) {
  const lines = text
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean)
  if (!lines.length || !isPlaceholderLine(lines[0])) return false
  return lines.slice(1).every((l) => l.startsWith('>') || isPlaceholderLine(l))
}

/**
 * 清理正文：剔掉转写占位与 A 层壳标题，只留真正的内容。
 *
 * ## 为什么要剥壳（v70e，用户第三次反馈）
 *
 * A 层 md 的结构是：
 *
 * ```markdown
 * ![[<hash>.mp3]]              ← 音频嵌入，审阅时不需要
 *
 * # 原始内容：<hash>            ← 壳标题，界面别处已显示
 *
 * ## 字幕/正文全文              ← 小节名，噪音
 *
 * 85后全球AI新手傅梁文峰        ← 真正的内容从这里开始
 * ```
 *
 * 用户看到的是「正文框里前三行全是哈希和 # 号」，观感上等于"没内容"
 * ——他来问"采集的文字还是没显示"。所以这些壳必须剥掉。
 *
 * 注意**只剥"壳"**：`## 字幕/正文全文` 这种固定小节名去掉，
 * 但正文里用户自己写的 `## 某标题` 要保留 —— 判据是「壳标题里含
 * 原始内容/字幕/正文全文/哈希串」。
 *
 * @param {string} raw 原始正文
 * @returns {string} 可展示的正文（空串表示"还没有正文"）
 */
export function cleanBody(raw) {
  const text = String(raw || '')
  if (!text.trim()) return ''
  if (isWholePlaceholder(text)) return ''

  const lines = text.split('\n').filter((line) => {
    // 转写占位
    if (isPlaceholderLine(line)) return false
    // 音频/图片嵌入（审阅看文字，不看附件）
    if (/^\s*!\[\[.*\]\]\s*$/.test(line)) return false
    // 壳标题：`# 原始内容：xxx` / `## 字幕/正文全文` 这类固定骨架
    if (/^\s*#{1,6}\s*(原始内容|字幕|正文全文|转写)/.test(line)) return false
    return true
  })

  const kept = lines
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
  return kept
}

/**
 * 正文 → 行数组（弹窗按行号显示）。
 *
 * 与 cleanBody 分开的理由：cleanBody 返回整段文本（内容框要它），
 * 这里返回切好的行（行号视图要它）。先清洗再切，顺序不能反 ——
 * 反过来会留下一堆只有占位的空行。
 *
 * @param {string} raw 原始正文
 * @returns {string[]} 行数组；没有正文时返回 `[]`（触发空态）
 */
export function splitBody(raw) {
  const t = cleanBody(raw)
  if (!t.trim()) return []
  return t.replace(/\r\n/g, '\n').split('\n')
}

/**
 * 从 `/api/items/{id}/content` 的返回里挑出**真正有内容**的正文。
 *
 * v71ab（用户 2026-12-01）：告警说「71.4 分钟只取到 3504 字」，
 * 原文框却写「还没有正文」。
 *
 * 原因是这个接口的 `body` 来自 A 层 md，`text` 来自 items.raw_text：
 * 采集走 need_transcript 分支时 md 故意只写占位等转写，正文先存在
 * raw_text。转写没真正落盘时 md 停在占位 —— 而
 *
 *     d.body || d.text
 *
 * 只要 body 是非空字符串（哪怕清洗后是空）就短路，text 永远轮不上。
 * 这和 v71i「排版稿遮蔽原文」是同一类错：**用真值判断代替有效性判断**。
 *
 * 判据用 cleanBody 的结果，不是字符串长度：占位、纯壳标题都必须算空。
 *
 * @param {{body?: string, text?: string}} d content 接口返回
 * @returns {string} 可展示的正文（空串表示真的没有）
 */
export function pickBody(d) {
  if (!d) return ''
  const body = cleanBody(d.body || '')
  if (body) return body
  return cleanBody(d.text || '')
}
