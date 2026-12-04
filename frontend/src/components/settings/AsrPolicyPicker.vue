<script setup>
/**
 * 识别策略选择（v58：从采集区搬到「设置 → 组件」）。
 *
 * 为什么搬：采集格应该只负责「粘贴链接 → 解析」（用户 2026-11-20 要求），
 * 识别策略属于全局偏好，跟单次采集无关，放在设置里更合适。
 *
 * 为什么单独成文件：`SettingsComponents.vue` 有 500 行硬上限
 * （`backend/tests/frontend_structure_test.py`），加进来就超了。
 *
 * v60（用户要求「优先取字幕/语音转写的选择栏加回原位置」）：
 * 采集区底行也需要它，所以加了 `compact` 模式：去掉标题行、chip 更小，
 * 直接贴在「保留音频」左边。设置页仍用完整模式。
 */
import { inject, onMounted, ref } from 'vue'
import { settingsApi } from '../../api/client'

const props = defineProps({
  /** 紧凑模式：不带标题行，用于采集区底行 */
  compact: { type: Boolean, default: false }
})

const emit = defineEmits(['changed'])

const toast = inject('toast', null)

const POLICIES = [
  {
    value: 'subtitle_first',
    // v70az（用户 2026-11-27）：「检查 B 站读字幕的模块到底实现了吗，
    // 怎么都是显示的转写视频」。
    //
    // 原来的 hint 只写「平台字幕可用时直接用，最快」—— 用户以为选了就能读字幕，
    // 实际上**B 站对未登录用户恒定返回空字幕列表**，没配 Cookie 就永远是转写。
    // 这个提示必须把前提说出来，否则用户会在"我明明选了字幕优先"和
    // "怎么全是转写"之间反复困惑。
    label: '优先读字幕',
    hint: '有字幕就直接用，最快。B 站需先在「登录态」里配 Cookie（匿名拿不到字幕）'
  },
  { value: 'asr_only', label: '强制转写', hint: '忽略字幕，一律用本地语音识别' }
]

const policy = ref('subtitle_first')
const savingPolicy = ref('')

async function loadPolicy() {
  try {
    const d = await settingsApi.getAiProfiles()
    policy.value = d.recognition_policy || 'subtitle_first'
  } catch {
    /* 读不到就按默认显示 */
  }
  // v66：**加载完也要报一次**。只靠 @changed 的话，用户上次已经把策略设成
  // 「强制转写」时，这次进页面不会触发，采集区那个「保留音频」就不会被勾上 ——
  // 而强制转写必须要有音频可转。所以读取与切换共用同一条出口。
  emit('changed', policy.value)
}

/** 切策略：/ai-profiles 是整组保存，先 GET 全量、只改策略、再整组 POST。 */
async function setPolicy(value) {
  if (policy.value === value || savingPolicy.value) return
  const prev = policy.value
  policy.value = value
  savingPolicy.value = value
  try {
    const cur = await settingsApi.getAiProfiles()
    await settingsApi.saveAiProfiles({
      profiles: cur.profiles || [],
      note_style: cur.note_style || 'detailed',
      reasoning_effort: cur.reasoning_effort || 'auto',
      recognition_policy: value
    })
    toast?.(
      `识别策略已改为「${POLICIES.find((p) => p.value === value)?.label || value}」`,
      'success'
    )
    emit('changed', value)
  } catch (e) {
    policy.value = prev
    toast?.('切换失败：' + (e.message || e), 'error')
  } finally {
    savingPolicy.value = ''
  }
}

onMounted(loadPolicy)
</script>

<template>
  <div class="policy-row" :class="{ compact: props.compact }">
    <div v-if="!props.compact" class="policy-label">识别策略</div>
    <span v-else class="policy-label" title="字幕优先还是强制本地转写">识别</span>
    <div class="policy-seg">
      <button
        v-for="p in POLICIES"
        :key="p.value"
        class="model-chip"
        :class="{ on: policy === p.value, busy: savingPolicy === p.value }"
        :title="p.hint"
        @click="setPolicy(p.value)"
      >
        {{ p.label }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.policy-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
}
/* 采集区底行的紧凑形态：不占整行、不留下边距 */
.policy-row.compact {
  margin-bottom: 0;
  gap: 4px;
}
.policy-row.compact .policy-label {
  font-size: calc(11px * var(--fs-scale, 1));
}
.policy-row.compact .policy-seg {
  gap: 3px;
}
.policy-row.compact .model-chip {
  padding: 2px 7px;
  font-size: calc(10.5px * var(--fs-scale, 1));
}
.policy-label {
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim, #9a9daa);
}
/*
 * v68（用户要求）：「【优先读字幕】【强制转写】原来的二选一样式挺好的，改回来」。
 *
 * 现在改成**连体分段选择器**（segment control）：两个选项拼在一起、
 * 中间一条分隔线、选中项整块高亮。它比两个独立圆角 chip 更像"二选一"——
 * 独立 chip 看起来像"可以同时勾两条标签"，实测用户确实会误解。
 */
.policy-seg {
  display: inline-flex;
  gap: 0;
  border: 1px solid var(--border, #33353d);
  border-radius: var(--radius-md, 8px);
  overflow: hidden;
  background: var(--bg-input, #14161c);
}
.policy-seg .model-chip {
  cursor: pointer;
  border-radius: 0;
  border: 0;
  border-right: 1px solid var(--border, #33353d);
}
.policy-seg .model-chip:last-child {
  border-right: 0;
}
.policy-seg .model-chip.busy {
  opacity: 0.6;
}
.model-chip {
  padding: 6px 14px;
  font-size: calc(12px * var(--fs-scale, 1));
  background: transparent;
  color: var(--text-dim, #9a9daa);
  transition:
    background 0.16s ease,
    color 0.16s ease;
}
.model-chip:hover:not(.on) {
  background: var(--bg-elevated, #1b1e26);
  color: var(--text, #e6e8f0);
}
.model-chip.on {
  background: var(--accent, #6f8cff);
  color: #fff;
  font-weight: 600;
}
/* 采集区底行：保留紧凑，但仍是连体分段（只缩短内边距，不改形态） */
.policy-row.compact .model-chip {
  padding: 4px 9px;
  font-size: calc(11px * var(--fs-scale, 1));
}
</style>
