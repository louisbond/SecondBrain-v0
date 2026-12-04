<script setup>
/**
 * 看板 · AI 链路与模型配置（v58 收敛为「两条链 + 一个接口」）。
 *
 * 这块原来堆了 4 套配置，实际只有 2 套生效：
 *   · 顶部 provider 页签写全局 ai.provider —— 创作链根本不读它；
 *   · 下方老版单接口表单填的地址/密钥 —— 一旦配了接口档案就完全失效。
 * 现在只保留真正生效的两层：两条链各自的模型选择 + 一个接口档案入口。
 *
 * 老单接口配置会在后端启动时自动迁成一条 id=default 的档案（密钥一起搬），
 * 所以升级后不需要用户手工重填。
 */
import { onMounted, onUnmounted, ref } from 'vue'
import { settingsApi } from '../../api/client'
import ModelPicker from '../ModelPicker.vue'
import AiProfilePanel from '../AiProfilePanel.vue'

const profile = ref(null)
const profilePanel = ref(false)

async function load() {
  try {
    const d = await settingsApi.getAiProfiles()
    const list = d.profiles || []
    const activeId = d.active || ''
    profile.value = list.find((p) => p.id === activeId) || list[0] || null
  } catch {
    profile.value = null
  }
}

function manage() {
  profilePanel.value = true
}

function onChanged() {
  load()
}

function onConfigChanged() {
  load()
}

onMounted(() => {
  load()
  // 另一处挂载/加工区改了接口后，两处状态同步（不改全局 store）
  window.addEventListener('sb:ai-config-changed', onConfigChanged)
})
onUnmounted(() => window.removeEventListener('sb:ai-config-changed', onConfigChanged))
</script>

<template>
  <div class="card ai-chain-card">
    <div class="card-title">
      <span>⇄</span> AI 链路与模型配置
      <span class="dim chain-hint">创作走 API（固定）· 提取可选本地 / API</span>
      <div class="spacer" style="flex: 1"></div>
      <button class="btn ghost sm" @click="manage">管理接口</button>
    </div>

    <!-- 接口状态条：唯一真相源 = 接口档案 -->
    <div class="profile-bar">
      <template v-if="profile">
        <span class="pf-name">{{ profile.name || '未命名接口' }}</span>
        <span class="pf-url dim">{{ profile.base_url }}</span>
        <span v-if="profile.has_key" class="pf-key dim">密钥已存</span>
        <span v-else class="pf-key warn-text">未存密钥</span>
        <span v-if="profile.default_model" class="pf-model dim">{{ profile.default_model }}</span>
      </template>
      <span v-else class="dim">还没配接口 —— 点「管理接口」添加地址、密钥和模型</span>
    </div>

    <!-- 两条链：各自独立，创作链固定 API、提取链可切本地 -->
    <div class="chain-row">
      <div class="chain-item">
        <div class="chain-label">提取链</div>
        <ModelPicker kind="extract" label="提取模型" />
      </div>
      <div class="chain-item">
        <div class="chain-label">创作链</div>
        <ModelPicker kind="create" label="创作模型" />
      </div>
    </div>

    <AiProfilePanel :open="profilePanel" @close="profilePanel = false" @changed="onChanged" />
  </div>
</template>

<style scoped>
.ai-chain-card {
  padding: 14px 16px 16px;
}
.chain-hint {
  font-size: calc(11.5px * var(--fs-scale, 1));
  font-weight: 400;
  text-transform: none;
  margin-left: 6px;
}
.profile-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  margin-bottom: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.pf-name {
  font-weight: 500;
}
.pf-url {
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.warn-text {
  color: var(--danger);
}
.chain-row {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}
.chain-item {
  flex: 1 1 260px;
  min-width: 0;
}
.chain-label {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  margin-bottom: 4px;
}
</style>
