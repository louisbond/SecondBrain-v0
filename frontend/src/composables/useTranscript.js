/**
 * 转录状态派生（纯函数 + 组合式封装）。
 *
 * 背景：一条素材的正文可能来自四个地方——平台上传的字幕、B 站 AI 字幕、
 * 本机 ASR 转写、或者根本没有。这四者的可信度与耗时差异巨大（字幕秒级、
 * 转写十几分钟），用户必须能一眼分辨，否则会以为"这软件怎么时快时慢"。
 *
 * 数据来源**只读现有字段**（subtitle_type / has_subtitle / asr / segments /
 * raw_text），不依赖任何新接口 —— Phase B 之前也能正常工作。
 */
import { computed } from 'vue'

/** 来源 → 展示配置。颜色全部复用现有语义色，不新增色板。 */
const SOURCE_META = {
  platform: { label: '平台字幕', tone: 'ok', hint: '平台上传的字幕，最可靠' },
  ai: { label: 'AI 字幕', tone: 'ai', hint: '平台自动生成的字幕，可能有识别错误' },
  asr: { label: 'ASR 转写', tone: 'warn', hint: '本机语音识别，长视频耗时较久' },
  none: { label: '无字幕', tone: 'dim', hint: '没有可用文字，需要转写' },
  text: { label: '本地文本', tone: 'dim', hint: '手动录入或本地文件导入的正文' },
  unknown: { label: '未知', tone: 'dim', hint: '缺少来源信息' }
}

/** subtitle_type 里带 ai 前缀/关键词的视为 AI 字幕。 */
function isAiSubtitle(subtitleType) {
  return /(^|[-_])ai([-_]|$)/i.test(subtitleType) || /auto/i.test(subtitleType)
}

/**
 * @param {object|null} item 素材或条目对象
 * @returns {{source:string,label:string,tone:string,hint:string,
 *            segments:Array,hasTimeline:boolean,hasBody:boolean,
 *            segmentCount:number,charCount:number,quality:string}}
 */
/** 把工作台那种嵌套结构（{item:{...}, asr, bodyLines}）归一成扁平字段。 */
function normalize(item) {
  const raw = item && typeof item === 'object' ? item : {}
  const inner = raw.item && typeof raw.item === 'object' ? raw.item : null
  // 顶层覆盖内层：current.asr / current.bodyLines 在顶层，current.item 只有基础字段
  const it = inner ? { ...inner, ...raw } : { ...raw }
  // 正文来源：raw_text → body → bodyLines（数组）
  if (!it.raw_text) {
    if (typeof it.body === 'string') it.raw_text = it.body
    else if (Array.isArray(it.bodyLines)) it.raw_text = it.bodyLines.join('\n')
  }
  return it
}

export function deriveTranscript(item) {
  const it = normalize(item)
  const subtitleType = String(it.subtitle_type || '').trim()

  let source = 'unknown'
  if (subtitleType) {
    source = isAiSubtitle(subtitleType) ? 'ai' : 'platform'
  } else if (it.has_subtitle === true) {
    source = 'platform'
  } else if (it.asr === true || it.asr === 1) {
    source = 'asr'
  } else if (
    it.has_subtitle === false &&
    (it.asr === false || it.asr === 0 || it.asr === undefined)
  ) {
    // 明确说没字幕：如果连 asr 标记都没有，就是"无字幕待转写"
    source = it.asr === false || it.asr === 0 ? 'none' : 'unknown'
  }

  const segments = Array.isArray(it.segments)
    ? it.segments.filter((s) => s && String(s.text || '').trim())
    : []
  const rawText = String(it.raw_text || '')
  const segmentsText = segments.map((s) => String(s.text || '')).join('')

  // 有正文但没有任何来源标记（quick-note / 本地导入）→ 本地文本，比"未知"准确
  const bodyLen =
    segments.reduce((n, x) => n + String(x.text || '').length, 0) ||
    String(it.raw_text || '').trim().length
  if (source === 'unknown' && bodyLen > 0) source = 'text'

  const meta = SOURCE_META[source] || SOURCE_META.unknown
  return {
    source,
    label: meta.label,
    tone: meta.tone,
    hint: meta.hint,
    segments,
    hasTimeline: segments.length > 0,
    hasBody: segmentsText.length > 0 || rawText.trim().length > 0,
    segmentCount: segments.length,
    charCount: segmentsText.length || rawText.trim().length,
    quality: String(it.transcript_quality || '')
  }
}

/** 组件里用：传 ref/computed 的 item，返回响应式派生结果。 */
export function useTranscript(itemRef) {
  const transcript = computed(() => deriveTranscript(itemRef?.value ?? itemRef))
  return { transcript }
}
