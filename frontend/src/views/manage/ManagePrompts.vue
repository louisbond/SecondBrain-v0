<script setup>
/**
 * 提示词模板（合并页，v0.10.4）。
 *
 * 原来散在两个地方：设置 → AI 里的「提取提示词」+ 设置 → 解析模板 / 创作模板。
 * 按用户要求合并成一页，分三个区：
 *   解析      → 解析模板（parse_templates，加工区 AI 生成的结构）
 *   个人创作   → 创作模板（note_templates，原创区空模板）
 *   面向接口   → 发给模型的原始 prompt（prompts/extract.txt）
 *
 * 「采集」那一档删掉了：采集链路是纯规则解析（平台识别 + trafilatura），
 * 从不调用大模型，prompts/collect.txt 后端也没有任何代码读 ——
 * 留着等于给用户一个保存了也不生效的开关。
 * 后端 /api/settings/prompts 仍接受 scope=collect，将来采集若加模型步骤可直接恢复。
 */
import { ref } from 'vue'
import ManageParseTemplates from './ManageParseTemplates.vue'
import ManageNoteTemplates from './ManageNoteTemplates.vue'
import PromptEditor from './PromptEditor.vue'

const sub = ref('parse')
const subs = [
  { key: 'parse', label: '排版提示词' },
  { key: 'create', label: '个人创作' },
  { key: 'api', label: '面向接口（AI提示词）' }
]
</script>

<template>
  <div class="prompts-page">
    <div class="sub-tabs">
      <button
        v-for="s in subs"
        :key="s.key"
        class="sub-tab"
        :class="{ active: sub === s.key }"
        @click="sub = s.key"
      >
        {{ s.label }}
      </button>
    </div>

    <!-- 解析（模板化生成） -->
    <ManageParseTemplates v-if="sub === 'parse'" />

    <!-- 个人创作（原创区空模板） -->
    <ManageNoteTemplates v-else-if="sub === 'create'" />

    <!-- 面向接口：发给模型的原始 prompt -->
    <PromptEditor v-else scope="extract" title="面向接口（AI 提示词）" />
  </div>
</template>

<style scoped>
.prompts-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}

.sub-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.sub-tab {
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid var(--line, #33353d);
  background: transparent;
  color: var(--text-dim, #9a9daa);
  font-size: calc(12.5px * var(--fs-scale, 1));
  cursor: pointer;
}

.sub-tab.active {
  border-color: var(--ai, #7c6cf0);
  color: var(--text, #e6e7ea);
  background: color-mix(in srgb, var(--ai, #7c6cf0) 18%, transparent);
}
</style>
