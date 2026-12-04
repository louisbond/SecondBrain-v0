<script setup>
/**
 * 设置 · 存储组（v42 从 SettingsView.vue 拆出；v0.12 精简）。
 *
 * 索引维护已并到 VaultPanel 那张卡里（两者本来就是同一件事的不同动作），
 * 这里只留 Vault 目录与语音转写。
 */
import { inject, onMounted, ref } from 'vue'
import { useSettings } from '../../composables/useSettings'
import { logsApi } from '../../api/logs'
import DiagnosticsCard from '../../components/settings/DiagnosticsCard.vue'
import CapabilityCard from '../../components/settings/CapabilityCard.vue'
import TrashCard from '../../components/settings/TrashCard.vue'
import VaultPicker from '../../components/settings/VaultPicker.vue'

const { newVaultPath, changeVault, vaultList, pickingFolder, loadVaults, pickVaultFolder } =
  useSettings()
const toast = inject('toast', null)

/** v71af：从历史库菜单选中即切换（菜单组件见 components/settings/VaultPicker.vue）。 */
async function chooseVault(p) {
  newVaultPath.value = p
  await changeVault()
}

/** v71al：删掉「切换」按钮后，手动粘贴路径用 Enter 提交。 */
async function onManualSubmit() {
  await changeVault()
}

// v58：运行日志（用户反馈「软件运行竟然没产生日志」——日志其实一直在写，
// 只是路径随 data_dir 变化，用户找不到。这里给出准确路径 + 一键打开。）
const logs = ref([])
const logDir = ref('')
const openingLog = ref(false)

async function loadLogs() {
  try {
    const d = await logsApi.info()
    logs.value = d.logs || []
    logDir.value = d.dir || ''
  } catch {
    logs.value = []
  }
}

function sizeText(n) {
  const v = Number(n) || 0
  if (v >= 1024 * 1024) return (v / 1024 / 1024).toFixed(1) + ' MB'
  if (v >= 1024) return Math.round(v / 1024) + ' KB'
  return v + ' B'
}

async function openLogDir() {
  openingLog.value = true
  try {
    const d = await logsApi.openDir()
    if (!d.ok) toast?.('打开失败：' + (d.error || '未知原因'), 'error')
  } catch (e) {
    toast?.('打开失败：' + (e.message || e), 'error')
  } finally {
    openingLog.value = false
  }
}

// v60：四层目录可点击（用户要求「a层原素材/b层提炼/c层原创/d层日志都要能点进相应文件夹」）
const openingLayer = ref('')

async function openLayer(layer) {
  openingLayer.value = layer
  try {
    const d = await logsApi.openVaultDir(layer)
    if (!d.ok) toast?.('打开失败：' + (d.error || '未知原因'), 'error')
  } catch (e) {
    toast?.('打开失败：' + (e.message || e), 'error')
  } finally {
    openingLayer.value = ''
  }
}

onMounted(() => {
  loadLogs()
  loadVaults()
})
</script>

<template>
  <div class="settings-group">
    <!-- Vault -->
    <div class="card">
      <div class="card-title"><span>▤</span> Vault 目录</div>
      <!--
        v71af：自绘菜单而不是 datalist —— datalist 按当前输入值过滤，
        切到新库后历史库全被过滤掉，用户以为「旧的没了」。现在不管输入框
        是什么，点箭头都能看到全部历史库，选中即切换。
      -->
      <div class="row">
        <VaultPicker
          :model-value="newVaultPath"
          :paths="vaultList"
          @update:model-value="newVaultPath = $event"
          @choose="chooseVault"
          @submit="onManualSubmit"
        />
        <button class="btn" :disabled="pickingFolder" @click="pickVaultFolder">
          {{ pickingFolder ? '选择中…' : '＋ 添加文件夹' }}
        </button>
      </div>
      <!-- v60：四层可点，点一下就在资源管理器里打开对应目录 -->
      <div class="grid-4" style="margin-top: 12px">
        <button
          class="stat stat-btn"
          title="打开 A 层：采集原文与原始音频"
          @click="openLayer('inbox')"
        >
          <div class="value" style="font-size: calc(13px * var(--fs-scale, 1))">01_Inbox</div>
          <div class="label">A 层原文 {{ openingLayer === 'inbox' ? '…' : '↗' }}</div>
        </button>
        <button
          class="stat stat-btn"
          title="打开 B 层：AI 总结与排过版的成品"
          @click="openLayer('processed')"
        >
          <div class="value" style="font-size: calc(13px * var(--fs-scale, 1))">02_Processed</div>
          <div class="label">B 层提炼 {{ openingLayer === 'processed' ? '…' : '↗' }}</div>
        </button>
        <button class="stat stat-btn" title="打开 C 层：原创笔记与手稿" @click="openLayer('notes')">
          <div class="value" style="font-size: calc(13px * var(--fs-scale, 1))">03_Notes</div>
          <div class="label">C 层创作 {{ openingLayer === 'notes' ? '…' : '↗' }}</div>
        </button>
        <button
          class="stat stat-btn"
          title="打开 D 层：运行日志与报表"
          @click="openLayer('reports')"
        >
          <div class="value" style="font-size: calc(13px * var(--fs-scale, 1))">_reports</div>
          <div class="label">D 层日志 {{ openingLayer === 'reports' ? '…' : '↗' }}</div>
        </button>
      </div>
      <details class="card-note">
        <summary>四层目录说明</summary>
        md 文件是唯一真相源：这四个目录里的内容就是你的全部数据，
        换电脑时拷走整个目录即可；索引随时能从这些文件重建。 四层分工固定、写入后不搬动：A
        采集原文与原始音频 （<span class="mono">01_Inbox/assets/audio/</span>）、B 加工产物、 C
        原创笔记、D 运行日志与报表（<span class="mono">_reports/logs/</span>）。
        点上面的卡片可直接打开对应文件夹。
      </details>
    </div>

    <!-- v58：运行日志 -->
    <div class="card">
      <div class="card-title"><span>≡</span> 运行日志</div>
      <div v-for="l in logs" :key="l.path" class="mono dim log-row">
        <span v-if="l.role" class="badge role">{{ l.role }}</span>
        <span class="log-path">{{ l.path }}</span>
        <span class="badge" :class="{ ok: l.exists }">{{
          l.exists ? sizeText(l.size) : '未创建'
        }}</span>
      </div>
      <div v-if="!logs.length" class="dim" style="font-size: calc(12px * var(--fs-scale, 1))">日志尚未初始化</div>
      <div class="row" style="margin-top: 8px">
        <button class="btn ghost sm" :disabled="openingLog" @click="openLogDir">
          {{ openingLog ? '打开中…' : '打开日志文件夹' }}
        </button>
        <button class="btn ghost sm" @click="loadLogs">刷新</button>
      </div>
      <details class="card-note">
        <summary>日志写在哪</summary>
        日志同时写在「数据目录/logs/app.log」「程序目录/logs/app.log」与 D 层
        <span class="mono">_reports/logs/app.log</span> 三处（库内也能直接翻到），
        每次启动的环境快照在 <span class="mono">logs/startup.txt</span>，
        打包版（无黑窗）的启动输出在 <span class="mono">logs/console.log</span>。
      </details>
    </div>

    <!-- 批次 9：回收站（删错能找回，30 天内） -->
    <TrashCard />

    <!-- 批次 8：能力探测（能不能用 + 为什么不能用），毫秒级，只读 -->
    <CapabilityCard />

    <!-- v64：自检（失败素材 / 失败任务 / 日志告警 / 组件状态 全在这看） -->
    <DiagnosticsCard />
  </div>
</template>

<style scoped>
.stat-btn {
  border: 1px solid transparent;
  background: transparent;
  text-align: left;
  cursor: pointer;
  font: inherit;
  color: inherit;
  transition:
    border-color 0.12s ease,
    background 0.12s ease;
}
.stat-btn:hover {
  border-color: var(--accent, #6f8cff);
  background: var(--accent-soft, rgba(111, 140, 255, 0.08));
}
.log-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  padding: 2px 0;
}
.log-path {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.badge.role {
  flex: none;
  font-size: calc(10.5px * var(--fs-scale, 1));
  opacity: 0.85;
}
.card-note {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line, #33353d);
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.75;
  color: var(--text-dim, #9a9daa);
}
.card-note > summary {
  cursor: pointer;
  color: var(--text-dim, #9a9daa);
}

.card-note code {
  padding: 1px 4px;
  border-radius: var(--radius-xs);
  background: var(--bg-hover, rgba(255, 255, 255, 0.06));
  font-size: calc(11px * var(--fs-scale, 1));
}
</style>
