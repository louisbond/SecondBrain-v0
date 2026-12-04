/**
 * 审阅区正文清洗 + 状态白名单 + 重拉判定（v70c）。
 *
 * 用法：node tests/review-visibility.test.mjs
 *
 * 这三块对应用户 2026-11-23 的三句抱怨：
 *   ① 「审阅区文本框还是没有显示」→ 收录 extracting，正文清洗掉占位
 *   ② 「怎么没有任务在【空闲】排队」→ 后端 item_state（见 py 测试）
 *   ③ 「样式和全局不统一」→ 纯 CSS，见 CookiePanel.vue
 */
import { cleanBody, ASR_PLACEHOLDER } from '../src/composables/review/bodyText.js'
import {
  isReviewable,
  isApproveReady,
  REVIEWABLE,
  APPROVE_READY
} from '../src/composables/review/stages.js'
import { shouldReloadOnStageChange } from '../src/composables/review/stageWatch.js'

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

// ---------------------------------------------------------------- 正文清洗
// 转写中的 A 层 md 骨架：标题 + 占位句。必须当成"没有正文"，
// 否则内容框会把「（等待本地视频转写）」当正文显示，
// 用户以为转写结果就长这样。
eq(
  '只有占位 → 空',
  cleanBody(`# 原始内容：abc\n\n## 字幕/正文全文\n\n（${ASR_PLACEHOLDER}）`),
  ''
)
eq('占位 + 真正文 → 只留真正文', cleanBody(`（${ASR_PLACEHOLDER}）\n\n鸽子汤为啥都没喝`), '鸽子汤为啥都没喝')
eq('没有占位 → 原样返回', cleanBody('正常正文一行'), '正常正文一行')
eq('空输入 → 空', cleanBody(''), '')
eq('undefined → 空', cleanBody(undefined), '')
// 正文里恰好聊到"等待本地视频转写"这句（用户笔记内容）不能被整行删掉
// 注意：`# 标题` 是用户自己写的，**要保留**（v70e 只剥固定壳标题）
eq(
  '含关键词但有真内容 → 保留真内容',
  cleanBody(`# 标题\n\n（${ASR_PLACEHOLDER}）\n\n我在笔记里写了「等待本地视频转写」这个提示语`),
  '# 标题\n\n我在笔记里写了「等待本地视频转写」这个提示语'
)

// ---------------------------------------------------------------- 状态白名单
// 展示要宽（含转写中），准入要窄（转写中正文是占位，不能过闸）
// v71d：采集中不在审阅区显示（用户要求「采集中完毕再到审阅区」）
eq('转写中不可见', isReviewable({ status: 'extracting' }), false)
eq('转写中不可审阅通过', isApproveReady({ status: 'extracting' }), false)
eq('已采集可审阅通过', isApproveReady({ status: 'extracted' }), true)
// v71u（2026-11-30，用户「那核准区是干什么用的」）：
// pending_review / ai_failed 已在 A 层、跑过 AI，属于加工区核准区，
// 不再出现在审阅区，也就不能在这里点「审阅通过」。
eq('待手核不在审阅区', isReviewable({ status: 'pending_review' }), false)
eq('待手核不可审阅通过', isApproveReady({ status: 'pending_review' }), false)
eq('AI 失败不在审阅区', isReviewable({ status: 'ai_failed' }), false)
eq('AI 失败不可审阅通过', isApproveReady({ status: 'ai_failed' }), false)
eq('采集失败可见', isReviewable({ status: 'extract_failed' }), true)
eq('采集失败不可审阅通过', isApproveReady({ status: 'extract_failed' }), false)
eq('已入库不可见', isReviewable({ status: 'reviewed' }), false)
// v70f（用户 2026-11-23）：「文件入库前在前端应该显示在审阅区域」——
// 排队中的也算"入库前"，必须在列表里可见（只是不能审阅通过）
eq('排队中不可见', isReviewable({ status: 'queued' }), false)
eq('排队中不可审阅通过', isApproveReady({ status: 'queued' }), false)
// 两张表的关系必须稳定：准入 ⊆ 展示
eq(
  '准入是展示的子集',
  APPROVE_READY.every((s) => REVIEWABLE.includes(s)),
  true
)

// ---------------------------------------------------------------- 重拉判定
const base = {
  prevStatusId: 1,
  prevStatus: 'extracting',
  curId: 1,
  curStatus: 'extracted',
  loadedId: 1,
  saving: false
}
eq('转写完成 → 重拉', shouldReloadOnStageChange(base), true)
eq('编辑中不重拉（会冲掉用户改动）', shouldReloadOnStageChange({ ...base, saving: true }), false)
eq('一直是转写中 → 不重拉', shouldReloadOnStageChange({ ...base, prevStatus: 'extracting', curStatus: 'extracting' }), false)
eq('换条目 → 不重拉（由 selectedId watch 负责）', shouldReloadOnStageChange({ ...base, prevStatusId: 2 }), false)
eq('还没加载过 → 不重拉', shouldReloadOnStageChange({ ...base, loadedId: null }), false)
eq('没有当前条目 → 不重拉', shouldReloadOnStageChange({ ...base, curId: null }), false)


// ---------------------------------------------------------------- 去壳（v70e）
// 用户第三次反馈「采集的文字还是没显示」—— 实际正文框前三行全是
// 音频嵌入 + "# 原始内容：hash" + "## 字幕/正文全文"，观感等于没内容。
const A_LAYER = `![[3de65a1abd713232bf40d81caceccf94.mp3]]

# 原始内容：3de65a1abd713232bf40d81caceccf94

## 字幕/正文全文
85后全球AI新手傅梁文峰
中国两一散户最恨的男人`

const cleaned = cleanBody(A_LAYER)
eq('剥掉音频嵌入', cleaned.includes('![[', 0), false)
eq('剥掉壳标题', cleaned.includes('原始内容'), false)
eq('剥掉小节名', cleaned.includes('字幕/正文全文'), false)
eq('保留真正文', cleaned.startsWith('85后全球AI新手傅梁文峰'), true)
// 用户自己写的标题必须保留（只剥固定骨架）
eq(
  '保留用户自己的 ## 标题',
  cleanBody('## 我的笔记\n一些内容').includes('## 我的笔记'),
  true
)


// v70g（用户 2026-11-23）：「采集的文字还是没显示」的真正根因之一。
// extract_failed 以前不在列表里 → 素材失败后从审阅区彻底消失，
// 任务栏「失败 4」有数字，审阅区一条都看不到。失败条目最需要被看到。
eq('抓取失败可见', isReviewable({ status: 'extract_failed' }), true)
// 但正文是空的，不能放过闸（否则把空正文写进 A 层）
eq('抓取失败不可审阅通过', isApproveReady({ status: 'extract_failed' }), false)

// ---------------------------------------------------------------- 结果
if (fails.length) {
  console.error(`\n✗ ${fails.length} 项失败 / 共 ${pass + fails.length} 项\n`)
  for (const f of fails) console.error(' · ' + f + '\n')
  process.exit(1)
}
console.log(`✓ ${pass} 项全部通过（审阅可见性 v70c）`)