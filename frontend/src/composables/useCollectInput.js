/**
 * 采集格的输入侧逻辑（v70 从 CollectSection.vue 抽出）。
 *
 * 抽出的原因：v70 加完「两阶段导入 + 统一提交」后，CollectSection.vue
 * 到 556 行，超过前端单文件 500 行硬上限
 * （`backend/tests/frontend_structure_test.py` 棘轮会拦）。
 *
 * 这里只放**与 DOM 之外的纯逻辑**：
 *   · 粘贴时给链接补两个空格（分享文案里的粘连问题）
 *   · 识别策略与「保留音频」的联动
 *   · 统一提交（链接 + 暂存文件走同一个确认点）
 * 模板与样式留在组件里。
 */
import { computed } from 'vue'
import { useGlobalTasks } from './useGlobalTasks'

/**
 * URL 的字符集与后端 `parser._URL_RE` 保持一致（纯 ASCII），
 * 所以中文标点不会被误吞进链接里。
 */
const URL_RE = /https?:\/\/[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+/g

/**
 * 每次粘贴，自动在**每个链接后面加两个空格**。
 *
 * 为什么要加：分享文案里链接后面常常紧跟着中文/复制提示
 * （"…的作品 https://v.douyin.com/xxx 复制此链接"），
 * 不加分隔的话链接边界容易被后面的字吃掉 —— 解析出来的标题会变成
 * 一串莫名其妙的数字（截图里三条都叫「41」），多链接也容易粘连。
 *
 * 规则：
 *   · 链接后面是空白（空格/制表）→ 归一成正好两个空格
 *   · 链接后面紧跟非空白字符   → 补两个空格
 *   · 链接后面是换行           → **不动**（换行是分块依据，吃掉会粘连）
 *
 * 实现注意：**不能用 lookahead 写法**（如 `(url)(?=[^\s])`）。
 * 贪心的 `+` 在匹配失败时会回溯 —— "https://x.com/1" 会被拆成
 * "https://x.com/" + "  " + "1"，URL 结尾字符被甩到空格后面。
 * 必须用 matchAll 拿到完整匹配后手工拼接。
 */
export function padLinks(text) {
  const src = String(text || '')
  if (!src) return src
  let out = ''
  let last = 0
  // matchAll 需要带 g 标志的正则（上面的 URL_RE 已带）
  for (const m of src.matchAll(URL_RE)) {
    const s = m.index
    const e = s + m[0].length
    out += src.slice(last, s)
    out += m[0]
    const rest = src.slice(e)
    const ws = /^[ \t]*/.exec(rest)
    const wsText = ws ? ws[0] : ''
    if (wsText) {
      // 已有水平空白 → 归一成两个空格
      out += '  '
      last = e + wsText.length
    } else if (rest && !rest.startsWith('\n')) {
      // 紧跟非空白字符 → 补两个空格
      out += '  '
      last = e
    } else {
      // 换行结尾（或文本结束）→ 不动
      last = e
    }
  }
  out += src.slice(last)
  return out
}

/**
 * 粘贴处理器。
 *
 * 优先用 `document.execCommand('insertText')` —— 它走浏览器原生插入通道，
 * **撤销栈（Ctrl+Z）还在**，用户能撤销这次粘贴。
 * 少数环境禁用了 execCommand，兜底改成手动改 value + 派发 input 事件。
 */
export function handlePaste(e) {
  const dt = e.clipboardData
  if (!dt) return
  const raw = dt.getData('text/plain')
  if (!raw) return
  e.preventDefault()

  const patched = padLinks(raw)
  const ta = e.target
  if (typeof document !== 'undefined' && document.execCommand) {
    const ok = document.execCommand('insertText', false, patched)
    if (ok) return
  }
  // 兜底：手动插入
  const start = ta.selectionStart ?? ta.value.length
  const end = ta.selectionEnd ?? start
  ta.value = ta.value.slice(0, start) + patched + ta.value.slice(end)
  const pos = start + patched.length
  ta.setSelectionRange(pos, pos)
  ta.dispatchEvent(new Event('input', { bubbles: true }))
}

/**
 * 识别策略 → 「保留音频」联动（v66 规则，v70 搬到此处，v70f 取消联动）。
 *
 * v66 曾让「强制转写」自动勾上「保留音频」，理由是本地 ASR 需要音频文件。
 *
 * **v70f（用户 2026-11-23）取消了这条联动**：
 *   「强制转写原来默认保留音频，现在只看【保留音频】的勾选框」。
 *
 * 理由其实更站得住：后端在 `asr_only` 策略下**必须**自己保证音频可用
 * （否则强制转写直接失效），不该反过来悄悄改动用户的勾选状态 ——
 * 用户看到的勾选框应该和他的操作一一对应，被程序偷偷改掉是最难排查的那种
 * 「界面骗人」。
 *
 * 所以这里保留函数（调用方不用改），但不再修改任何状态。
 * 音频归档由后端按策略保证。
 *
 * @param {string} policy 识别策略
 * @param {object} _collectAudioRef 「保留音频」的 ref（已不再修改）
 */

export function applyPolicyToAudio(policy, _collectAudioRef) {
  // 故意留空：勾选框只听用户的。
  // 保留函数签名是为了不动调用方（CollectSection 仍在 policy 变化时调它），
  // 将来若又要联动，改这里一处即可。
  void policy
}

/**
 * 文件大小 → 人话（KB / MB / GB，按需进位）。
 *
 * v70：以前固定 `(size/1024/1024).toFixed(1)`，23KB 的测试视频显示成
 * 「0.0 MB」—— 用户会以为文件是空的。小于 1MB 必须换成 KB。
 */
export function fileSize(bytes) {
  const n = Number(bytes) || 0
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`
}

/**
 * 采集格的统一提交逻辑（v70）。
 *
 * 用户要求「文件或链接经过设定和解析确认后再开始采集」，所以把
 * 暂存的本地文件与粘贴的链接放在**同一个确认点**：
 *   1) 有链接 → parseAndSubmit（解析 → 提交采集队列）
 *   2) 有暂存文件 → 上传建条目 → 排队转写
 * 两者可同时存在，按顺序都执行。
 */
export function useCollectSubmit({ rawText, parsed, parsing, submitting, parseAndSubmit, toast }) {
  const committing = computed(() => parsing.value || submitting.value)

  /**
   * @param {object} media - useMediaUpload() 的返回值
   */
  async function submit(media) {
    const hasText = Boolean(rawText.value.trim())
    const hasFiles = media.pendingFiles.value.length > 0
    if (!hasText && !hasFiles) {
      toast?.('先粘链接，或用「导入视频/音频」选文件', 'warn')
      return
    }
    if (hasText) await parseAndSubmit()
    if (hasFiles) {
      await media.commit()
      // 提交后让任务栏与审阅区立刻跟上（不必等下一轮轮询）
      useGlobalTasks().refresh()
      // v72c：worker 落状态有延迟（1.2s 快照缓存），只拉一次会拿到旧值 ——
      // 用户看到的就是「上传成功但任务条全 0」。延后补一次。
      setTimeout(() => useGlobalTasks().refresh(), 2500)
    }
  }

  /** 清空所有待提交内容（链接 + 暂存文件）。 */
  function clearAll(media) {
    rawText.value = ''
    parsed.value = null
    media.clearPending()
    media.uploadResults.value = []
  }

  return { committing, submit, clearAll }
}
