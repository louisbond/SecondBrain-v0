/**
 * 任务阶段派生（纯函数，供 useGlobalTasks 与任务条使用）。
 *
 * 为什么单独成文件：node 直跑测试要求不引入任何 Vite 别名/无扩展名导入；
 * 把纯逻辑放在 useGlobalTasks.js 里就跑不起来（它 import 了 api/client）。
 *
 * 阶段顺序 = 用户关心的顺序（一条素材从链接到入库的全部工序）：
 *   采集 → 字幕 → 转写 → 识别 → AI → 入库
 * 其中「字幕」是 VideoToNo 带来的新环节：有现成字幕就不必转写。
 */

export const STAGE_SEQUENCE = [
  { key: 'collect', label: '采集', short: '采集' },
  { key: 'subtitle', label: '获取字幕', short: '字幕' },
  { key: 'asr', label: '语音转写', short: '转写' },
  { key: 'ocr', label: '识别画面文字', short: '识别' },
  { key: 'ai', label: 'AI 处理', short: 'AI' },
  { key: 'store', label: '入库', short: '入库' }
]

const BY_KEY = Object.fromEntries(STAGE_SEQUENCE.map((s, i) => [s.key, { ...s, index: i }]))

/** jobs.kind → 阶段 key。与后端 pipeline 的 kind 取值保持一致。 */
const KIND_TO_STAGE = {
  extract: 'collect',
  subtitle: 'subtitle',
  asr: 'asr',
  ocr: 'ocr',
  ai: 'ai',
  embed: 'store',
  reindex: 'store'
}

/**
 * 任务类型的中文名（v71 合并成一份）。
 *
 * 用户报过「同一个东西两处叫法不一样」——这条也中招了：任务条写
 * 「生成向量」，看板的 AI 流程卡写「向量编码」；任务条写「识别画面文字」，
 * 看板写「画面识字」。同一批 job 两个页面两种说法，用户不知道该信哪个。
 *
 * 前端原本有两份表（useGlobalTasks 与 stats/AiWorkflowCard）各自维护同一个
 * 概念。现在只留这一份；后端 `item_state()` 那份是权威（它算 `stage`），
 * 前端的只在"后端还没给 stage"的过渡态用，措辞已与后端对齐。
 *
 * 放这里而不新建文件：它就是 kind 的语义，与 KIND_TO_STAGE 是同一件事的
 * 两面（一个给机器看、一个给人看），拆开反而容易漏改。
 */
export const KIND_LABEL = {
  extract: '抓取原文',
  subtitle: '获取字幕',
  asr: '语音转写',
  ocr: '识别画面文字',
  ai: 'AI 总结',
  embed: '生成向量',
  layout: '规则排版',
  reindex: '重建索引',
  suggest: '归档建议'
}

/** kind → 中文；未知类型统一说「处理中」（不把英文枚举丢给用户）。 */
export function kindLabel(kind) {
  return KIND_LABEL[String(kind || '').toLowerCase()] || '处理中'
}

/** message 里的关键词细化（后端 message 是自然语言，用于兜底细分）。 */
const MESSAGE_HINTS = [
  { re: /字幕|subtitle/i, key: 'subtitle' },
  { re: /转写|识别语音|asr|whisper/i, key: 'asr' },
  { re: /画面文字|ocr/i, key: 'ocr' },
  { re: /总结|生成解析|ai/i, key: 'ai' },
  { re: /向量|embed/i, key: 'store' }
]

/**
 * @param {string|null|undefined} kind jobs.kind
 * @param {string} [message] jobs.message（可选，用于细化）
 * @returns {{key:string,label:string,short:string,index:number}}
 */
export function deriveStage(kind, message) {
  const k = String(kind || '').toLowerCase()
  let key = KIND_TO_STAGE[k] || 'unknown'

  // kind 只到粗粒度时看 message：后端把字幕/转写都记在 extract 下
  if (key === 'collect' && message) {
    for (const h of MESSAGE_HINTS) {
      if (h.re.test(String(message))) {
        key = h.key
        break
      }
    }
  }

  const stage = BY_KEY[key]
  if (!stage) return { key: 'unknown', label: '处理中', short: '处理', index: -1 }
  return stage
}
