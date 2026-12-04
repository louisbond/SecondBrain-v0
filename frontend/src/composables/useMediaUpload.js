import { ref } from 'vue'
import { itemsApi } from '../api/client'
import { reportUploadFailure, clearUploadFailure } from './uploadFailures'

/**
 * 本地视频/音频导入（v64 抽出；v70 改成两阶段）。
 *
 * ── v70 为什么重做（用户 2026-11-22）──
 * 用户原话：「只导入视频解析按钮被禁用无法点击……实际上已经在导入时自动
 * 采集了，并且这个过程中【识别策略/保留音频】的控件好像没起到作用，
 * 逻辑还要优化，文件或链接经过设定和解析确认后再开始采集」。
 *
 * 旧行为：`onFilesChosen` 直接逐个调 `/api/items/upload`，**一选完文件就上传
 * 并排队转写**。于是：
 *   · 识别策略（优先读字幕 / 强制转写）、保留音频这些设定全都来不及生效，
 *     因为采集已经开始了 —— 控件看着像摆设；
 *   · 用户想反悔只能去删条目；
 *   · 「解析」按钮此时是灰的（textarea 空），用户以为自己没提交成功。
 *
 * 新行为（两阶段，与链接完全一致）：
 *   ① `onFilesChosen` 只把 File 对象**暂存**进 `pendingFiles`（不上传、不建条目）；
 *   ② 用户设好识别策略/保留音频，点「解析」→ 父组件调 `commit()`，
 *      此时才真正上传 + 建条目 + 排队转写。
 *
 * 这样「文件」与「链接」走同一个确认点：先设定 → 再解析确认 → 才开始采集。
 *
 * toast 由调用方注入（组件里 inject('toast')），这里不做全局依赖。
 */
/*
 * v70q（用户 2026-11-24）：「在切换了一次页面后，已导入的文件被刷新重置了」。

 * 根因：`pendingFiles` 原来是**组件级的 ref**。用户选好 5 个视频、
 * 还没点「解析」就切到别的页面 → CollectSection 卸载 → ref 连同 File 对象
 * 一起销毁 → 回来时列表空了（截图实证：5 个文件在切页后全没了）。

 * File 对象不能序列化（没法存 localStorage），所以只能**提升到模块级**：
 * 模块在 SPA 生命周期内是单例，切路由不会重建。
 * 这样"选了文件 → 去别的页面看一眼 → 回来接着解析"才成立。

 * 注意：这里只影响**未提交**的暂存列表；已提交的素材在 DB 里，
 * 不受影响（那部分本来就由审阅区/任务栏读接口显示）。
 */
const _pendingFiles = ref([])
// v58 / T2.9：File 对象单个可达 500MB。原来失败/队列满时永久驻留模块级 ref。
// 记下入队时间，30 分钟以上未提交的自动清掉（切页不丢的语义仍保留）。
const _pendingAt = new WeakMap()
const FILE_TTL_MS = 30 * 60 * 1000
function sweepExpiredFiles() {
  const now = Date.now()
  const fresh = _pendingFiles.value.filter((f) => {
    const at = _pendingAt.get(f) || 0
    return now - at < FILE_TTL_MS
  })
  if (fresh.length !== _pendingFiles.value.length) {
    _pendingFiles.value = fresh
    return true
  }
  return false
}
/** 本次会话已提交的结果（file / 任务号 / 状态）。同样模块级 —— 切页不丢。 */
const _uploadResults = ref([])

export function useMediaUpload(toast) {
  const fileInput = ref(null)
  const uploading = ref(false)
  const uploadDone = ref(0)
  const uploadTotal = ref(0)
  const uploadResults = _uploadResults
  /** 已选中、还没提交的文件（File 对象）。模块级单例，切页面不丢。 */
  const pendingFiles = _pendingFiles

  function pickFiles() {
    fileInput.value?.click()
  }

  // 与后端 [media] max_file_mb 对应：真正拦截在后端，这里只是提前告知，
  // 免得用户等 500MB 传完才收到拒绝。
  const UPLOAD_MAX_MB = 500
  // 一次导入 20 个文件时不能串行等（每个 500MB 会很慢），也不能全并发把
  // 本机打满。每批 2 个，每个文件仍是一条独立 item + 一条独立 job。
  const BATCH_SIZE = 2

  /** 支持的类型（与后端 /api/items/upload 的 allowed 对齐，用于提示）。 */
  const MEDIA_EXT = ['mp4', 'm4a', 'mp3', 'webm', 'mov', 'wav', 'flv', 'mkv', 'aac']

  function extOf(name) {
    const s = String(name || '')
    const i = s.lastIndexOf('.')
    return i >= 0 ? s.slice(i + 1).toLowerCase() : ''
  }

  /**
   * 选文件 → **只暂存**，不上传。
   *
   * 重名（同名同大小）视为同一个文件，避免用户连点两次选到重复项。
   */
  function onFilesChosen(e) {
    const files = Array.from(e.target.files || [])
    e.target.value = ''
    if (!files.length) return []
    const seen = new Set(pendingFiles.value.map((f) => `${f.name}::${f.size}::${f.lastModified}`))
    const added = []
    let tooBig = 0
    let badExt = 0
    for (const f of files) {
      if (!MEDIA_EXT.includes(extOf(f.name))) {
        badExt += 1
        continue
      }
      if (f.size > UPLOAD_MAX_MB * 1024 * 1024) {
        tooBig += 1
        continue
      }
      const key = `${f.name}::${f.size}::${f.lastModified}`
      if (seen.has(key)) continue
      seen.add(key)
      added.push(f)
    }
    sweepExpiredFiles()
    const now = Date.now()
    for (const f of added) _pendingAt.set(f, now)
    pendingFiles.value = [...pendingFiles.value, ...added]
    if (added.length) {
      toast?.(`已选中 ${added.length} 个文件，设好识别策略后点「开始采集」开始导入`, 'info', 4000)
    }
    const warn = []
    if (badExt) warn.push(`${badExt} 个不是音视频`)
    if (tooBig) warn.push(`${tooBig} 个超过 ${UPLOAD_MAX_MB}MB`)
    if (warn.length) toast?.(`已跳过：${warn.join('，')}`, 'warn', 5000)
    return added
  }

  /** 从暂存列表移除一个（用户反悔）。 */
  function removePending(index) {
    const next = pendingFiles.value.slice()
    next.splice(index, 1)
    pendingFiles.value = next
  }

  function clearPending() {
    pendingFiles.value = []
  }

  async function uploadOne(file, index) {
    // v72c：手机（尤其微信内置浏览器）选文件时 File.name 可能为空或被改写，
    // 传到后端 Path(filename).suffix 取不到 .mp4 → 收完 135MB 才 400。
    // 这里规范成一个带后缀的 File；后端另有 Content-Type 兜底双保险。
    const safeName =
      String(file.name || '').trim() || `upload${file.type?.includes('audio') ? '.m4a' : '.mp4'}`
    const safeFile = safeName === file.name ? file : new File([file], safeName, { type: file.type })
    try {
      const r = await itemsApi.uploadNew(safeFile)
      clearUploadFailure(safeName)
      return {
        index,
        name: safeName,
        kind: r.duplicate ? 'dup' : 'ok',
        detail: r.duplicate ? '已存在，跳过' : `任务 #${r.item_id} 已排队`,
        itemId: r.item_id
      }
    } catch (err) {
      // 批次 4：队列满（429）不是"失败" —— 文件没问题，只是暂时排不上。
      // 分开统计，提示语才能说清楚「等前面处理完再点一次」。
      const full = err?.status === 429 || String(err?.message || '').includes('队列已满')
      const detail = String(err?.message || err || '未知错误').slice(0, 300)
      if (!full) reportUploadFailure(safeName, detail)
      return {
        index,
        name: safeName,
        kind: full ? 'full' : 'fail',
        // v72c：把后端 detail 原样带上，手机上能直接看到「为什么失败」
        detail
      }
    } finally {
      uploadDone.value += 1
    }
  }

  /**
   * 真正提交暂存的文件（由「解析」按钮触发）。
   *
   * 返回 `{ ok, dup, failed, results }`；`pendingFiles` 只清掉提交成功的那些
   * —— 失败的留在列表里，用户可以直接再点一次重试，不必重新选文件。
   */
  async function commit() {
    sweepExpiredFiles()
    const files = pendingFiles.value.slice()
    if (!files.length) return { ok: 0, dup: 0, failed: 0, results: [] }

    uploading.value = true
    uploadTotal.value = files.length
    uploadDone.value = 0
    uploadResults.value = []

    const results = []
    for (let i = 0; i < files.length; i += BATCH_SIZE) {
      const batch = files.slice(i, i + BATCH_SIZE)
      // v58：传全局 index —— 不能用 name 做标识（手机空名会被 uploadOne
      // 规范成 upload.mp4；同名不同大小的两个文件也会被混为一谈）。
      results.push(...(await Promise.all(batch.map((f, k) => uploadOne(f, i + k)))))
    }
    uploadResults.value = results

    uploading.value = false
    // 失败和"队列满"都留在暂存列表 —— 用户等前面的处理完可以直接再点一次，
    // 不必重新选文件；已成功（含"已存在"）的移除。
    // v58：按 index 保留失败的原始 File（不是按 name —— 空名/同名都会误判）
    const keepIdx = new Set(
      results.filter((r) => r.kind === 'fail' || r.kind === 'full').map((r) => r.index)
    )
    pendingFiles.value = files.filter((_, i) => keepIdx.has(i))

    const ok = results.filter((r) => r.kind === 'ok').length
    const dup = results.filter((r) => r.kind === 'dup').length
    const failed = results.filter((r) => r.kind === 'fail').length
    const full = results.filter((r) => r.kind === 'full').length
    const parts = []
    if (ok) parts.push(`${ok} 个文件已导入并排队转写`)
    if (dup) parts.push(`${dup} 个重复已跳过`)
    if (full) parts.push(`${full} 个未导入（队列已满，等前面处理完再点一次）`)
    if (failed) {
      // v72c：只说「N 个失败」等于没说。把第一条真实原因推到手机上，
      // 用户不用连电脑翻日志就知道该怎么办。
      const first = results.find((r) => r.kind === 'fail')?.detail || ''
      parts.push(`${failed} 个失败：${first.slice(0, 80)}`)
    }
    toast?.(
      parts.join('，') || '没有导入任何文件',
      failed ? 'warn' : full ? 'warn' : 'success',
      failed ? 12000 : 6000
    )
    return { ok, dup, failed, full, results }
  }

  /** 上传进度文案（采集格/审阅区共用一处显示）。 */
  function uploadLabel() {
    if (!uploading.value) return ''
    // v72c：大文件在手机 Wi-Fi 上要 2–3 分钟，只有「0/1」看起来像卡死。
    // 写明这一步在做什么，用户才知道不是坏了。
    const sizeMb =
      pendingFiles.value.filter((f) => f.size).reduce((s, f) => s + f.size, 0) / 1024 / 1024
    const hint = sizeMb > 20 ? `（约 ${Math.round(sizeMb)}MB，可能需要几分钟，勿关页面）` : ''
    return `导入中 ${uploadDone.value}/${uploadTotal.value}${hint}`
  }

  return {
    fileInput,
    uploading,
    uploadDone,
    uploadTotal,
    uploadResults,
    pendingFiles,
    pickFiles,
    onFilesChosen,
    removePending,
    clearPending,
    commit,
    uploadLabel
  }
}
