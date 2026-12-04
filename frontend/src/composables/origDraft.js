import { notesApi } from '../api/client'

/**
 * 原创稿的本地草稿（v70k，用户 2026-11-23）。
 *
 * ## 为什么要有它
 *
 * 用户原话：「编辑里面的【保存】按钮逻辑改为保存文件状态，而不是入库」。
 *
 * 以前原创区的「保存」= 直接 `notesApi.create` → 立刻写 03_Notes（C 层）。
 * 于是写一半、临时存一下，库里就多一篇正式笔记，还会进搜索和图谱。
 *
 * 现在拆成两段：
 *   · 保存     → 只落浏览器 localStorage（这个文件负责）
 *   · 稿件入库 → 才真正写 C 层（仍在 OriginalView，因为要调 notesApi）
 *
 * ## 设计取舍
 *
 * 只存**一篇当前稿**、不做多草稿列表：用户要的是"别丢正在写的东西"，
 * 不是再做一个笔记系统。要多稿管理那是在库里的正式笔记的事。
 */

/** localStorage 的键。带 sb: 前缀与其他偏好设置一致。 */
export const DRAFT_KEY = 'sb:orig-draft'

/**
 * 读草稿。
 *
 * @returns {{title: string, body: string, tags: string[], partitions: string[]} | null}
 *          没有草稿或数据损坏时返回 null
 */
export function loadLocalDraft() {
  try {
    const raw = localStorage.getItem(DRAFT_KEY)
    if (!raw) return null
    const d = JSON.parse(raw)
    if (!d || typeof d !== 'object') return null
    return {
      title: String(d.title || ''),
      body: String(d.body || ''),
      tags: Array.isArray(d.tags) ? d.tags.filter((t) => typeof t === 'string') : [],
      partitions: Array.isArray(d.partitions)
        ? d.partitions.filter((p) => typeof p === 'string')
        : []
    }
  } catch {
    // 隐私模式下 localStorage 可能抛错，或 JSON 被写坏 —— 当没有草稿
    return null
  }
}

/**
 * 写草稿。
 *
 * @param {{title?: string, body?: string, tags?: string[], partitions?: string[]}} payload
 * @returns {boolean} 是否写入成功
 */
export function saveLocalDraft(payload) {
  try {
    localStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({
        title: String(payload.title || ''),
        body: String(payload.body || ''),
        tags: Array.isArray(payload.tags) ? payload.tags : [],
        partitions: Array.isArray(payload.partitions) ? payload.partitions : []
      })
    )
    return true
  } catch {
    return false
  }
}

/** 清掉草稿（入库成功后调：它已经变成正式笔记了）。 */
export function clearLocalDraft() {
  try {
    localStorage.removeItem(DRAFT_KEY)
  } catch {
    /* 隐私模式，忽略 */
  }
}

/** 草稿是否有内容（决定要不要弹"已恢复草稿"）。 */
export function hasDraftContent(d) {
  return Boolean(d && (String(d.body || '').trim() || String(d.title || '').trim()))
}

/**
 * 把草稿能力绑到一组 ref 上（组件里只调 saveDraft / restoreDraft / dropDraft）。
 *
 * @param {object} deps
 * @param {import('vue').Ref<string>} deps.title   标题
 * @param {import('vue').Ref<string>} deps.body    正文
 * @param {import('vue').Ref<Array>}  deps.tags    标签
 * @param {import('vue').Ref<Array>}  deps.partitions 分区
 * @param {import('vue').Ref<Date|null>} deps.savedAt 上次保存时间（界面提示用）
 * @param {(msg: string, type?: string) => void} deps.toast
 * @param {(v: string) => void} [deps.setBody] 需要走编辑器赋值时传（可选）
 * @param {import('vue').Ref<boolean>} [deps.saving] 入库中标记（可选）
 * @param {() => void | Promise<void>} [deps.afterCommit] 入库成功后的收尾（可选）
 */
export function useOrigDraft({
  title,
  body,
  tags,
  partitions,
  savedAt,
  toast,
  setBody,
  saving,
  afterCommit
}) {
  function applyBody(v) {
    if (typeof setBody === 'function') setBody(v)
    else body.value = v
  }

  /** 保存草稿：只落本地，不入库。 */
  function saveDraft(silent = false) {
    const ok = saveLocalDraft({
      title: title.value,
      body: body.value,
      tags: tags.value,
      partitions: partitions.value
    })
    if (ok) {
      if (savedAt) savedAt.value = new Date()
      if (!silent) toast('草稿已保存到本地（还没入库）', 'success')
    } else if (!silent) {
      toast('草稿保存失败（浏览器存储不可用）', 'error')
    }
  }

  /** 恢复上次草稿（有内容才提示）。 */
  function restoreDraft() {
    const d = loadLocalDraft()
    if (!hasDraftContent(d)) return
    if (d.title) title.value = d.title
    if (d.body) applyBody(d.body)
    if (d.tags.length) tags.value = d.tags
    if (d.partitions.length) partitions.value = d.partitions
    toast('已恢复上次未入库的草稿', 'ok')
  }

  /** 丢弃草稿（入库成功后调）。 */
  function dropDraft() {
    clearLocalDraft()
    if (savedAt) savedAt.value = null
  }

  /**
   * 稿件入库：校验后真正写 C 层（03_Notes）。
   *
   * 与 saveDraft 的分工：saveDraft 只落本地、随时可存；这里是**正式动作**，
   * 一旦成功就变成可以在搜索/图谱里看到的笔记，并且清掉本地草稿。
   */
  async function saveDraftNote() {
    const text = String(body.value || '')
    if (!String(title.value || '').trim()) {
      toast('先给稿子起个标题', 'warn')
      return
    }
    if (text.trim().length < 10) {
      toast('正文太短了，至少写 10 个字', 'warn')
      return
    }
    // 标签/分区是可选的整理手段，空着也能入库
    const parts = (partitions.value || []).filter((p) => typeof p === 'string' && p.trim())
    if (saving) saving.value = true
    try {
      await notesApi.create({
        title: String(title.value).trim(),
        // 字段名必须是 body —— 后端 CreateNoteRequest.body
        body: text,
        tags: tags.value || [],
        partitions: parts
      })
      toast('稿件已入库到 C 层（03_Notes）', 'success')
      dropDraft()
      if (typeof afterCommit === 'function') await afterCommit()
    } catch (e) {
      toast('入库失败：' + (e?.message || e), 'error')
    } finally {
      if (saving) saving.value = false
    }
  }

  return { saveDraft, restoreDraft, dropDraft, saveDraftNote }
}
