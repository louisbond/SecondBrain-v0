<script setup>
/**
 * 外部组件（v45 重做：可点击展开、可选、自动获取真实配置；v58 抽出识别策略）。
 *
 * 数据来自 `GET /api/settings/components`（真实探测 PATH 与 bin_dir）；
 * 转写模型点一下即切换（写回 config 热生效）；识别策略见 AsrPolicyPicker。
 */
import { inject, onMounted, ref } from 'vue'
import { askConfirm } from '../../composables/useConfirm'
import { componentsApi } from '../../api/components'
import AddCustomComponent from '../../components/settings/AddCustomComponent.vue'
import AsrModelPicker from '../../components/settings/AsrModelPicker.vue'
import ComponentVersions from '../../components/settings/ComponentVersions.vue'
import EmbeddingPicker from '../../components/settings/EmbeddingPicker.vue'
import PathField from '../../components/PathField.vue'

const toast = inject('toast', null)

const loading = ref(false)
const err = ref('')
const comps = ref([])
const binDir = ref('')
const openKey = ref('')

async function load() {
  loading.value = true
  err.value = ''
  try {
    // client.js 已到 500 行棘轮，这个端点直接用 api.get 的等价路径
    const d = await componentsApi.list()
    candidates.value = d.candidates || {}
    comps.value = d.components || []
    binDir.value = d.bin_dir || ''
  } catch (e) {
    err.value = String(e.message || e).slice(0, 120)
  } finally {
    loading.value = false
  }
}

async function toggle(key) {
  if (openKey.value === key) {
    openKey.value = ''
    return
  }
  openKey.value = key
}

// ---- v46：自定义路径 / 自定义组件 ----
const pathDraft = ref({})
/** v49：每个组件的候选路径（每条都已实测版本命令，结构与转写模型一致） */
const candidates = ref({})
const savingPath = ref('')
/** 正在切换的候选（防重复点） */
const pickingPath = ref('')

/**
 * 点一下候选路径 → 直接写进配置并重新探测（v49）。
 * 与转写模型的 `pickModel` 同构：点档位即切换，不需要手填。
 */
async function pickPath(c, cand) {
  const p = String(cand?.path || '').trim()
  if (!p || pickingPath.value) return
  // 无效的路径也允许选 —— 但先说清楚它可能跑不起来
  if (!cand.valid) {
    const okGo = await askConfirm({
      title: '路径校验未通过',
      lines: [
        `「${cand.label}」的路径校验未通过：${cand.error || '无法运行版本命令'}`,
        '仍然要切换到它吗？'
      ]
    })
    if (!okGo) return
  }
  pickingPath.value = `${c.key}:${p}`
  try {
    await componentsApi.setPath(c.key, p)
    toast?.(`${c.label} 已切换到该路径`, 'success')
    await load()
  } catch (e) {
    toast?.('切换失败：' + (e.detail || e.message || e), 'error')
  } finally {
    pickingPath.value = ''
  }
}

/** 候选档位：与转写模型的 modelOptions 同一形状 */
function candidateOptions(key) {
  return (candidates.value[key] || []).map((x) => ({
    id: String(x.path || ''),
    label: String(x.label || x.path || ''),
    detail: x.valid ? String(x.detail || '可用') : String(x.error || '不可用'),
    valid: !!x.valid,
    path: String(x.path || '')
  }))
}

async function savePath(c) {
  const v = String(pathDraft.value[c.key] || '').trim()
  savingPath.value = c.key
  try {
    await componentsApi.setPath(c.key, v)
    toast?.(v ? '路径已保存，已改用该文件' : '已清除自定义路径', 'success')
    pathDraft.value[c.key] = ''
    await load()
  } catch (e) {
    toast?.('保存失败：' + (e.detail || e.message || e), 'error')
  } finally {
    savingPath.value = ''
  }
}

async function removeCustom(c) {
  try {
    await componentsApi.removeCustom(c.key)
    toast?.('已移除自定义组件', 'success')
    await load()
  } catch (e) {
    toast?.('移除失败：' + (e.message || e), 'error')
  }
}

onMounted(() => {
  load()
})
</script>

<template>
  <div class="card comp-card">
    <div class="card-title">
      <span>⊞</span> 外部组件
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); font-weight: 400; text-transform: none">
        点击一行查看详情与可选项
      </span>
      <div class="spacer" style="flex: 1"></div>
      <button class="btn ghost sm" :disabled="loading" @click="load">
        {{ loading ? '检测中…' : '重新检测' }}
      </button>
    </div>

    <div v-if="err" class="alert warn" style="margin-bottom: 8px">{{ err }}</div>

    <div class="comp-list">
      <div v-for="c in comps" :key="c.key" class="comp-item">
        <button class="comp-row" :class="{ open: openKey === c.key }" @click="toggle(c.key)">
          <span class="comp-dot" :class="c.ready ? 'on' : 'off'"></span>
          <span class="comp-name mono">{{ c.label }}</span>
          <span class="comp-desc">{{ c.desc }}</span>
          <span class="comp-state" :class="c.ready ? 'ok' : 'warn'">
            {{ c.state || (c.ready ? '就绪' : '未找到') }}
          </span>
          <span class="comp-ver mono" :title="c.version">{{ c.version || c.detail }}</span>
          <span class="comp-caret">{{ openKey === c.key ? '▾' : '▸' }}</span>
        </button>

        <div v-if="openKey === c.key" class="comp-detail">
          <div class="kv">
            <span class="k">路径</span>
            <span class="v mono">{{ c.path || '（未找到）' }}</span>
          </div>
          <div class="kv">
            <span class="k">版本 / 状态</span>
            <span class="v mono">{{ c.version || c.detail || '—' }}</span>
          </div>
          <div v-if="c.detail" class="kv">
            <span class="k">说明</span>
            <span class="v">{{ c.detail }}</span>
          </div>

          <!--
            v69j：yt-dlp / ffmpeg 分两层展示 ——
              ① 可选版本：软件自己管理目录，可多版本共存，点未装的下载、点已装的切换；
              ② 可选路径：本机其他位置已有安装（winget/scoop/便携版）时直接指过去。
            两层的语义不同，不能合并：版本是"装进本软件"，路径是"用系统里已有的"。
            这个顺序也符合用户意图 —— 想升级/回退先看版本，想接管已有安装再往下看。
          -->
          <template v-if="c.key === 'yt-dlp' || c.key === 'ffmpeg'">
            <ComponentVersions :comp-key="c.key" @changed="load" />
          </template>

          <template v-if="c.key === 'yt-dlp' || c.key === 'ffmpeg'">
            <div class="pick-head">
              本机已有路径
              <span class="dim">{{ candidateOptions(c.key).length }} 处</span>
              <span
                v-if="candidateOptions(c.key).every((x) => !x.valid)"
                class="dim"
                style="color: var(--warn)"
              >
                检测结果均不可用
              </span>
            </div>
            <div v-if="candidateOptions(c.key).length" class="model-grid">
              <button
                v-for="opt in candidateOptions(c.key)"
                :key="opt.id"
                class="model-chip"
                :class="{
                  on: c.path && opt.path.toLowerCase() === String(c.path).toLowerCase(),
                  invalid: !opt.valid,
                  busy: pickingPath === `${c.key}:${opt.path}`
                }"
                :title="opt.path + (opt.valid ? '' : '（校验未通过：' + opt.detail + '）')"
                @click="pickPath(c, opt)"
              >
                <span class="model-name">{{ opt.label }}</span>
                <span class="model-meta" :class="{ bad: !opt.valid }">
                  {{ opt.valid ? '✓ ' : '✗ ' }}{{ opt.detail }}
                </span>
              </button>
            </div>
            <div v-else class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); padding: 4px 0 8px">
              没有在本机找到可用路径；可用下面的「指定路径」手动接入。
            </div>
          </template>

          <!-- v46：自定义可执行路径（便携版 / 绿色版不在 PATH 里时用） -->
          <div class="kv path-edit">
            <span class="k">指定路径</span>
            <span class="v">
              <!-- v58：浏览为主、手输为备选 -->
              <PathField
                v-model="pathDraft[c.key]"
                mode="file"
                :title="`选择 ${c.label || c.key} 可执行文件`"
                :filter="`${c.label || '可执行文件'} (*.exe;*)|*.exe;*`"
                :placeholder="c.path || '留空=自动探测'"
              />
              <button class="btn ghost sm" :disabled="savingPath === c.key" @click="savePath(c)">
                保存
              </button>
              <button
                v-if="c.custom"
                class="btn ghost sm"
                style="color: var(--danger)"
                @click="removeCustom(c)"
              >
                移除
              </button>
            </span>
          </div>

          <!-- 转写模型：可直接点选档位 -->
          <!-- v69i：转写模型（逻辑见 AsrModelPicker） -->
          <template v-if="c.key === 'asr'">
            <AsrModelPicker />
          </template>

          <!-- v69i：嵌入模型（逻辑见 EmbeddingPicker） -->
          <template v-if="c.key === 'embedding'">
            <EmbeddingPicker />
          </template>

          <!-- v72b：接口档案只读展示，添加走模型选择器里的「接口档案」 -->
          <template v-if="c.key === 'ai-profiles'">
            <div class="pick-head">
              已配置档案
              <span class="dim">{{ (c.profiles || []).length }} 档</span>
            </div>
            <div v-if="(c.profiles || []).length" class="model-grid">
              <span v-for="p in c.profiles" :key="p" class="model-chip static">
                <span class="model-name">{{ p }}</span>
              </span>
            </div>
            <div v-else class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); padding: 4px 0 8px">
              还没有接口档案。在用到模型的页面点开模型选择器里的「接口档案」添加。
            </div>
          </template>
        </div>
      </div>
    </div>

    <!-- 添加自定义组件（v46：用户要求「可选 + 自定义添加」） -->
    <!-- 添加自定义组件（v48 抽出成子组件：主文件顶到 500 行上限） -->
    <AddCustomComponent @added="load" />

    <details class="comp-foot dim">
      <summary>组件说明</summary>
      {{ binDir ? `可执行文件查找目录：${binDir}` : '' }}
      yt-dlp / ffmpeg 可直接在此下载并多版本共存；转写/嵌入模型请在各自行内下载。
    </details>
  </div>
</template>

<style scoped>
.comp-card {
  padding: 14px 16px 16px;
}
.comp-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.comp-row {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text);
  cursor: pointer;
  text-align: left;
}
.comp-row:hover,
.comp-row.open {
  border-color: var(--border-light);
  background: var(--bg-hover);
}
.comp-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}
.comp-dot.on {
  background: var(--ok, #35c48e);
}
.comp-dot.off {
  background: var(--danger);
}
.comp-name {
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 600;
  min-width: 74px;
}
.comp-desc {
  flex: 1;
  min-width: 0;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.comp-state {
  font-size: calc(11px * var(--fs-scale, 1));
  flex: none;
}
.comp-state.ok {
  color: var(--ok, #35c48e);
}
.comp-state.warn {
  color: var(--danger);
}
.comp-ver {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  flex: none;
}
.comp-caret {
  font-size: calc(10px * var(--fs-scale, 1));
  color: var(--text-dim);
  flex: none;
}
.comp-detail {
  margin: 6px 0 2px 10px;
  padding: 8px 10px;
  border-left: 2px solid var(--border-light);
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.kv {
  display: flex;
  gap: 8px;
  padding: 2px 0;
}
.kv .k {
  flex: none;
  width: 72px;
  color: var(--text-dim);
}
.kv .v {
  flex: 1;
  min-width: 0;
  word-break: break-all;
  color: var(--text-muted);
}
/* ---- 下面这些类已移到 assets/main.css（v69j）----
   `.pick-head` / `.model-grid` / `.model-chip` / `.model-name` / `.model-meta`
   实际使用方是**子组件**（AsrModelPicker / EmbeddingPicker / ComponentVersions），
   scoped 样式跨不过组件边界 → 子组件里一直是失效的（12 个版本卡片挤成一行）。
   需要跨组件共享的视觉类必须放全局，这里不要再抄一份回来。 */
.path-edit .v {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.path-input {
  flex: 1;
  min-width: 140px;
  height: 26px;
  padding: 0 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  font-size: calc(11px * var(--fs-scale, 1));
}
.path-input.grow {
  flex: 2;
}
.comp-foot {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--line);
  font-size: calc(10.5px * var(--fs-scale, 1));
  line-height: 1.6;
}
.comp-foot > summary {
  cursor: pointer;
}
</style>
