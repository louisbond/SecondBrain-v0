<script setup>
/**
 * 采集完成的临时提示条（从 WorkbenchView 抽出）。
 * 顶部提示**只是提示**：采集完成时弹一下，5 秒后自动消失。
 * 真正的审阅 / 删除 / 重新采集都在下方审阅区（针对当前这条素材操作）。
 *
 * v70：文案改成「原文暂存在缓存区，审阅通过后才写入 A 层」——
 * 采集阶段已经**不写** A 层了，旧文案（"可在下方审阅后写入 A 层"）
 * 会让人以为文件已经在 A 层里等着。
 *
 * v70g（用户 2026-11-23）：「解析没完成，windows 系统却弹窗已完成」。
 * 根因：`prevCount` 从 0 起算，**首次 watch 触发**（页面加载时已有 N 条
 * collected，或轮询第一次拿到数据）被当成"从 0 涨到 N"，于是刚打开程序
 * 就弹「采集完成 N 条」—— 而这些条目可能还在转写、甚至已经失败了。
 *
 * 修法：第一次拿到数据只**记基线**不弹；之后只有真的增加才弹。
 * 这也是所有"监听数量变化"的提示条必须处理的边界。
 */
import { ref, watch, inject, onBeforeUnmount } from 'vue'

const props = defineProps({
  collected: { type: Array, default: () => [] },
  failed: { type: Array, default: () => [] }
})

const toast = inject('toast')

const show = ref(false)
let hintTimer = null
// null = 还没建立基线（第一次数据不算"新增"）
let prevCount = null

watch(
  () => props.collected.length,
  (n) => {
    // 首次只记基线：打开程序时库里已有的条目不是"刚采集完"
    if (prevCount === null) {
      prevCount = n
      return
    }
    if (n > prevCount) {
      // v70g：只对**新增的**计数，不是总数（一次加 1 条就该说 1 条）
      const added = n - prevCount
      show.value = true
      toast?.(`采集完成 ${added} 条，原文在缓存区，审阅通过后才写入 A 层`, 'success', 5000)
      if (hintTimer) clearTimeout(hintTimer)
      hintTimer = setTimeout(() => {
        show.value = false
      }, 5000)
    }
    prevCount = n
  }
)

onBeforeUnmount(() => {
  if (hintTimer) clearTimeout(hintTimer)
})
</script>

<template>
  <div v-if="show" class="review-hint">
    <!-- v70g：这里也显示"本次新增"，与 toast 一致；失败条数单独标红 -->
    <span class="ok">✓ 采集完成 {{ collected.length }} 条</span>
    <span v-if="failed.length" class="bad">✕ 失败 {{ failed.length }} 条</span>
  </div>
</template>

<style scoped>
/* 采集完成的触发提示（顶部）：只在有待核实条目时出现 */
.review-hint {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 7px 12px;
  margin-bottom: 2px;
  border-radius: var(--radius-md);
  border: 1px solid var(--line, #33353d);
  background: var(--bg-elevated, #22242b);
  font-size: calc(12.5px * var(--fs-scale, 1));
  cursor: pointer;
  transition: border-color 0.15s;
}

.review-hint:hover {
  border-color: var(--accent, #6c8cff);
}

.review-hint .ok {
  color: var(--ok, #52c41a);
  font-weight: 600;
}

.review-hint .bad {
  color: var(--danger);
  font-weight: 600;
}
</style>
