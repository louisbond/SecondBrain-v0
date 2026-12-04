/**
 * 加工区 · 分区/标签交互子上下文（从 useReview.js 逐行切片搬出，未改业务逻辑）。
 *
 * 职责：核准表单里分区树勾选、词表标签勾选、待定标签/分区、手动加标签、
 *       新建分区。全部围绕 form.partitions / form.tags 做增删查。
 * 依赖由 useReview 注入：form（核准表单）、
 *       expanded（分区树展开态）、newPartitionParent（新建分区的父挂载点）、
 *       loadVocab（词表重载）、toast。
 */

import { partitionsApi } from '../../api/taxonomy'

export function createPartitionsTags({ form, expanded, newPartitionParent, loadVocab, toast }) {
  function togglePartition(name) {
    const i = form.value.partitions.indexOf(name)
    if (i >= 0) form.value.partitions.splice(i, 1)
    else form.value.partitions.push(name)
  }

  function togglePartPath(path) {
    const i = form.value.partitions.indexOf(path)
    if (i >= 0) form.value.partitions.splice(i, 1)
    else form.value.partitions.push(path)
  }

  function toggleVocabTag(name) {
    const i = form.value.tags.indexOf(name)
    if (i >= 0) form.value.tags.splice(i, 1)
    else form.value.tags.push(name)
  }

  // 待定分区：勾选即视为确认该分区（后端 ensure_by_name 会自动建分区）
  function toggleNewPartition(name) {
    const i = form.value.partitions.indexOf(name)
    if (i >= 0) form.value.partitions.splice(i, 1)
    else form.value.partitions.push(name)
  }

  function isNewPartitionChecked(name) {
    return form.value.partitions.includes(name)
  }

  function addManualTag(event) {
    const value = event.target.value.trim()
    if (!value) return
    if (!form.value.tags.includes(value)) form.value.tags.push(value)
    event.target.value = ''
  }

  /**
   * 新建分区并选中。
   *
   * 坑（2026-11-16 审计）：原先只把用户输入的**名字**塞进 form.partitions，
   * 但 form.partitions 存的是**路径**（`知识管理/方法论`）。
   * 于是「挂到父分区下新建」的分区，入库时按裸名提交，
   * 后端 ensure_by_name 会在**根**分区下建一个同名分区 ——
   * 界面上看着挂对了，落库却挂错了层级。
   * 现在用接口返回的真实 path 回填；顺便改走 api client（会带 LAN token）。
   */
  async function createPartition(event) {
    const value = event.target.value.trim()
    if (!value) return
    try {
      const res = await partitionsApi.create(value, newPartitionParent.value)
      const path = res?.partition?.path || value
      event.target.value = ''
      newPartitionParent.value = null
      await loadVocab()
      if (!form.value.partitions.includes(path)) form.value.partitions.push(path)
      toast(`已新建分区「${path}」`, 'success')
    } catch (e) {
      toast('新建分区失败：' + e.message, 'error')
    }
  }

  function toggleExpand(path) {
    expanded.value[path] = !expanded.value[path]
  }

  function partSelected(path) {
    return form.value.partitions.includes(path)
  }

  function partCount(node) {
    // v71al：disk_count 已含子孙，不能再递归累加
    return node.disk_count ?? node.count ?? 0
  }

  return {
    togglePartition,
    togglePartPath,
    toggleVocabTag,
    toggleNewPartition,
    isNewPartitionChecked,
    addManualTag,
    createPartition,
    toggleExpand,
    partSelected,
    partCount
  }
}
