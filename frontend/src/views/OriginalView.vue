<script setup>
/**
 * 原创区：写你自己的东西（与加工区并列的一级入口）。
 *
 * - 空数据模板：选一个模板生成骨架（带建议分区/标签），填详情即可归档
 * - 加工区「送去原创区」的解析稿会自动载入（sessionStorage）
 * - 产出 C 层笔记
 */
import { ref, onMounted, onUnmounted, inject, watch, nextTick } from 'vue'
import { notesApi } from '../api/client'
import { noteTemplatesApi, partitionsApi } from '../api/taxonomy'
import { loadDraft, clearDraft } from '../utils/draft'
import { usePersisted } from '../composables/usePersisted'
import { createOriginalAutoSuggest } from '../composables/originalAutoSuggest'
// **必须引入 Vditor 的样式**（v35 修）。
// 坑：从接入 Vditor 起就一直漏了这句。Javascript 能跑、DOM 能建、
// setValue 也能写进去（所以测试一直"通过"），但没有 CSS 的编辑器
// 是**裸 DOM** —— 工具栏图标按原始尺寸撑成巨图，用户看到的是
// 一张笑脸 + 超大的 B / T 图标，完全没法编辑。
// 教训：DOM 断言（editable=True / toolbar=True）证明不了"能用"，
// 视觉类组件必须截图看。
import ContentEditor from '../components/ContentEditor.vue'
import DraftTemplates from './original/DraftTemplates.vue'
import MyNotesPanel from '../components/original/MyNotesPanel.vue'
import ComposeTaxonomy from '../components/original/ComposeTaxonomy.vue'

const toast = inject('toast')

const bodyMd = ref('')
const mdRef = ref(null)
const draftTitle = ref('')
const draftTags = ref([])
const draftPartitions = ref([])
const partitionTree = ref([])
const inspiration = ref([])
const inspirationAvailable = ref(true)
const saving = ref(false)
// v71ap：自动建议总开关（关掉后按钮禁用、不生成任何建议）
const autoSuggest = usePersisted('orig.auto-suggest', false)
const composeRef = ref(null)
const {
  enqueueCurrent: enqueueCurrentSuggest,
  enqueueNote: enqueueNoteSuggest,
  clearPending: clearSuggestQueue
} = createOriginalAutoSuggest({
  autoSuggest,
  toast,
  getCurrent: () => ({ title: draftTitle.value, body: bodyMd.value }),
  onResult: (r) => composeRef.value?.showSuggestion(r)
})

// 勾选瞬间给当前稿出建议；取消由 composable 清队列
watch(autoSuggest, (on) => {
  if (on) enqueueCurrentSuggest()
})

function onSaveDraft() {
  saveLocalDraft()
  enqueueCurrentSuggest()
}

let draftTimer = null
const activeTpl = ref('')
let inspirationTimer = null

// 空数据模板：**从后端读**（v37）。
//
// 之前这 6 个模板硬编码在这里（知识提炼 / 知识聚合 / 日记 / 周回顾 /
// 规则模板 / 基本概念），想加一个得改代码重新打包。
// 用户："原创区的模板可在管理区添加" → 现在落库，管理区增删改，这里只读。
//
// 注意与「解析模板」的区别：
//   解析模板（/api/workbench/templates）是给 **AI** 的提示词；
//   创作模板（/api/note-templates）是给 **人** 的 Markdown 骨架。
//
// 约定（历史上踩过的坑，模板正文照此写）：
//   · **不写 YAML frontmatter** —— 后端 `notes_service.create` 会自己生成
//     （title/type/tags/partitions/created），正文再写一段 --- 就成双重
//     frontmatter，Obsidian 打不开。
//   · 占位符 `{{date}}` `{{time}}` `{{title}}` 由 fillPlaceholders 替换。
//   · `[[双链]]` 会被后端抽成 citations。
const templates = ref([])
const templatesError = ref('')

/**
 * v64：**去掉「空白页」兜底模板**。
 *
 * 用户实测反馈「创作的清空一行的两个按钮功能重复了」—— 指的就是
 * 「空白页」模板 chip 和右上角「清空」按钮：两个都会把正文归零。
 * 现在只保留「清空」这一个明确动作；模板区没模板时就只留「＋」（新建模板），
 * 编辑器本身一直可用，不会被阻塞。
 */
async function loadTemplates() {
  try {
    const r = await noteTemplatesApi.list()
    const list = (r.templates || []).map((t) => ({
      id: t.id,
      name: t.name,
      desc: t.description || '',
      sections: t.body || '',
      suggest_tags: t.suggest_tags || [],
      suggest_partition: t.suggest_partition || ''
    }))
    // v64：没有模板就空着（不再补「空白页」，避免和「清空」按钮重复）
    templates.value = list
    templatesError.value = ''
  } catch (e) {
    templates.value = []
    templatesError.value = '模板加载失败（' + (e.message || e) + '），可以先直接写正文。'
  }
}

/**
 * 替换 Obsidian 占位符。
 *
 * 支持 `{{date}}` / `{{time}}` / `{{title}}`，
 * 也支持 Obsidian 核心模板的带格式写法 `{{date:YYYY-MM-DD}}`。
 * 这里只实现最常用的三个日期格式，够日常用。
 */
function fillPlaceholders(text) {
  const now = new Date()
  const pad = (n) => String(n).padStart(2, '0')
  const ymd = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
  const hm = `${pad(now.getHours())}:${pad(now.getMinutes())}`
  return String(text || '')
    .replace(/\{\{\s*date\s*(?::\s*([^}]+))?\s*\}\}/g, (_m, fmt) => {
      if (!fmt) return ymd
      // 只支持 Obsidian 最常用的几个格式串
      return String(fmt)
        .replace(/YYYY/g, String(now.getFullYear()))
        .replace(/MM/g, pad(now.getMonth() + 1))
        .replace(/DD/g, pad(now.getDate()))
        .replace(/HH/g, pad(now.getHours()))
        .replace(/mm/g, pad(now.getMinutes()))
    })
    .replace(/\{\{\s*time\s*\}\}/g, hm)
    .replace(/\{\{\s*title\s*\}\}/g, draftTitle.value.trim() || '未命名')
}

/** 应用空模板：生成骨架，便于填详情 + 分区。 */
function applyTemplate(tpl) {
  // 已经写了内容再点模板 = 覆盖正文。必须问一句，否则手稿直接没了。
  const hasBody = String(bodyMd.value || '').trim().length > 0
  const hasTplBody = String(tpl.sections || '').trim().length > 0
  if (hasBody && hasTplBody) {
    if (!confirm(`套用「${tpl.name}」会覆盖当前正文，继续？`)) return
  }
  activeTpl.value = tpl.id
  if (!draftTitle.value) {
    draftTitle.value = tpl.name + '·'
  }
  if (tpl.sections) setEditorValue(fillPlaceholders(tpl.sections))
  for (const t of tpl.suggest_tags) {
    if (!draftTags.value.includes(t)) draftTags.value.push(t)
  }
  // 模板建议的分区是**名字**，要映射成树里的 path 才能勾中
  const hintPath = resolvePartitionPath(tpl.suggest_partition)
  if (hintPath && !draftPartitions.value.includes(hintPath)) {
    draftPartitions.value.push(hintPath)
  }
  scheduleInspiration()
}

// ---------------- 编辑器 ----------------
// Vditor 的初始化（cache.id / cdn / 异步 init）统一收进 MarkdownEditor，
// 这里只保留「值」和「插入」两件事。

/** 设置正文：模板套用、草稿载入、清空都走这里。 */
function setEditorValue(v) {
  bodyMd.value = v ?? ''
  nextTick(() => mdRef.value?.setValue(bodyMd.value))
}

// ---------------- 引用建议 ----------------
async function refreshInspiration() {
  const body = (bodyMd.value || '').slice(0, 800)
  if (!draftTitle.value && body.length < 20) {
    inspiration.value = []
    return
  }
  try {
    const data = await notesApi.inspiration(draftTitle.value, body, 5)
    inspiration.value = data.results || []
    inspirationAvailable.value = data.available !== false
  } catch {
    inspirationAvailable.value = false
  }
}

function scheduleInspiration() {
  clearTimeout(inspirationTimer)
  inspirationTimer = setTimeout(refreshInspiration, 900)
}

function insertCitation(item) {
  const link = `[[${item.title || item.note_path}]]`
  const value = bodyMd.value || ''
  setEditorValue(value + (value && !value.endsWith('\n') ? '\n' : '') + link + ' ')
  mdRef.value?.focus?.()
  scheduleInspiration()
}

// ---------------- 草稿载入 ----------------
/** 载入「加工区送来的底稿」：编辑器空则直接套用，已有内容先问一句。 */
function loadFromDraft() {
  const d = loadDraft()
  if (!d) return
  const busy = String(bodyMd.value || '').trim().length > 0
  if (busy && !confirm('原创区已有内容，用「加工区送来的底稿」覆盖吗？')) {
    clearDraft()
    return
  }
  draftTitle.value = d.title || ''
  draftTags.value = d.tags || []
  setEditorValue(d.body || '')
  if (d.title) scheduleInspiration()
  clearDraft()
}

// ---------------- 我的创作（C 层笔记）列表 --------------------------------
// 文件列表常驻显示（不再折叠），进页面即加载。
const myNotes = ref([])
const NOTES_CAP = 200 // 超出显式提示，不静默截断
const myNotesTruncated = ref(false)

async function loadMyNotes(all = false) {
  const cap = all ? 5000 : NOTES_CAP
  try {
    // 多取一条判断"还有没有更多"，比猜总数可靠
    const d = await notesApi.list({ limit: cap + 1 })
    const list = d.notes || []
    myNotesTruncated.value = list.length > cap
    myNotes.value = list.slice(0, cap).filter((n) => String(n.note_path || '').includes('03_Notes'))
  } catch {
    /* 列表拉不到不影响写稿 */
  }
}

/** 点右侧笔记名 = 给这篇排一条自动建议（不改当前编辑稿）。 */
async function openMyNote(n) {
  if (!autoSuggest.value || !n?.note_path) return
  try {
    const note = await notesApi.get(n.note_path)
    enqueueNoteSuggest({ ...n, body: note?.body || '' })
  } catch {
    toast('读取笔记失败，没能生成建议', 'error')
  }
}

async function removeMyNote(n) {
  const name = n.title || n.note_path
  if (!confirm(`删除创作笔记「${name}」？文件会一并删掉，不可恢复。`)) return
  try {
    await notesApi.remove(n.note_path)
    myNotes.value = myNotes.value.filter((x) => x.note_path !== n.note_path)
    toast('已删除', 'success')
  } catch (e) {
    toast('删除失败：' + (e.message || e), 'error')
  }
}

// v68：`clearCurrentDraft` 已删除 —— 对应那个被去掉的【清空】按钮。

// ---------------- 分区选择（入库前必选）-----------------------------------
/**
 * 分区树。
 *
 * 坑（2026-11-16 审计发现）：`/api/partitions/tree` 返回的是 **`{tree: [...]}`**，
 * 这里原先写 `r.items || r.partitions || r` —— 前两个字段都不存在，
 * 于是整个对象被当成数组赋给 partitionTree。模板 v-for 遍历对象的值，
 * 只渲染出一个**没有名字的空 chip**；点它会把 `undefined` 塞进
 * draftPartitions，提交时 JSON 序列化成 `[null]`，后端 422。
 * 结果：原创区**完全无法保存**（"请至少选择一个分区"永远拦在前面）。
 * 现在显式取 `tree`，并对空值兜底成空数组。
 */
async function loadPartitions() {
  try {
    const r = await partitionsApi.tree()
    const list = Array.isArray(r?.tree) ? r.tree : []
    partitionTree.value = list
  } catch {
    partitionTree.value = []
  }
}

/**
 * 把「模板建议的分区名 / 路径」解析成树里的真实 path。
 *
 * 模板里存的是人写的名字（`方法论`），而入库要的是路径（`知识管理/方法论`）。
 * 找不到就原样返回，让用户自己勾 —— 不猜、不静默塞一个根分区。
 */
function resolvePartitionPath(hint) {
  const want = String(hint || '').trim()
  if (!want) return ''
  let found = ''
  const walk = (nodes) => {
    for (const n of nodes || []) {
      if (!n?.path || found) continue
      if (n.path === want) {
        found = n.path
        return
      }
      walk(n.children)
      if (!found && n.name === want) found = n.path
    }
  }
  walk(partitionTree.value)
  return found || want
}

// ---------------- 保存 / 入库（v70k：保存只落本地草稿，入库才写 C 层）----
import { useOrigDraft } from '../composables/origDraft'

const {
  saveDraft: saveLocalDraft,
  restoreDraft: restoreLocalDraft,
  saveDraftNote
} = useOrigDraft({
  title: draftTitle,
  body: bodyMd,
  tags: draftTags,
  partitions: draftPartitions,
  toast,
  // 走编辑器赋值：直接改 bodyMd 在编辑态下不会同步到 Vditor
  setBody: (v) => setEditorValue(v),
  saving,
  // 入库成功后：清空编辑器、刷新引用建议与右侧文件列表
  afterCommit: async () => {
    draftTitle.value = ''
    draftTags.value = []
    draftPartitions.value = []
    setEditorValue('')
    await refreshInspiration()
    await loadMyNotes()
    // v71ap：每入库一篇，就给这一篇排一条自动建议（串行，不扫全库）
    const newest = myNotes.value[0]
    if (newest?.note_path) {
      void notesApi
        .get(newest.note_path)
        .then((note) => enqueueNoteSuggest({ ...newest, body: note?.body || '' }))
        .catch(() => {})
    }
  }
})

watch(draftTitle, scheduleInspiration)

onMounted(() => {
  loadTemplates()
  loadPartitions()
  // 文件列表常驻：进页面直接拉一次
  loadMyNotes()
  loadFromDraft() // 「加工区送来的底稿」
  restoreLocalDraft() // v70k：本地草稿（未入库的那些）
  // 开关上次是勾选状态：进页面就给当前稿补一次建议（watch 不覆盖初始值）
  if (autoSuggest.value) enqueueCurrentSuggest()
  // 每 20 秒自动存一次本地草稿，防止意外关闭丢内容
  draftTimer = setInterval(() => {
    if ((bodyMd.value || '').trim() || draftTitle.value.trim()) saveLocalDraft(true)
  }, 20000)
})

onUnmounted(() => {
  clearTimeout(inspirationTimer)
  if (draftTimer) clearInterval(draftTimer)
  clearSuggestQueue()
})
</script>

<template>
  <div class="compose-page">
    <div class="card compose-main">
      <!--
        v68（用户要求）：「原创区去掉如图模块，因为功能冗余了」，随后补充
        「编辑页面里有保存」——

        所以标题行右侧那两个按钮**全部删除**：
          · 【清空】—— 与"换模板/全选删除"重复，且误点就丢稿；
          · 【保存为创作笔记】—— **编辑器自己就有「保存」按钮**
            （ContentEditor 右上角，按 Ctrl+S 也行），绑的正是
            `saveDraftNote` 同一个函数。外面再放一个纯属重复。
        标题行只留「创作」这个位置标识。
      -->
      <div class="card-title"><span>✎</span> 创作</div>

      <DraftTemplates
        :templates="templates"
        :active="activeTpl"
        @pick="applyTemplate"
        @changed="loadTemplates"
      >
        <!--
          v71g（用户 2026-11-28）：「稿件入库放管理一行，靠右」。
          从 ContentEditor 的 #actions 挪到这里 —— 那一行是"模板/管理"，
          入库是"这一稿的归属动作"，和它同排靠右比挤在编辑器头部更顺。
        -->
        <template #right>
          <button
            class="btn primary sm"
            :disabled="saving || !(bodyMd || '').trim()"
            title="写入 03_Notes（C 层），之后才会进搜索和图谱"
            @click="saveDraftNote"
          >
            {{ saving ? '入库中…' : '✓ 稿件入库（C 层）' }}
          </button>
        </template>
      </DraftTemplates>

      <input v-model="draftTitle" type="text" placeholder="原创稿标题" style="margin: 8px 0" />

      <!-- 保存入口就在这个编辑器里（右上角「保存」/ Ctrl+S），不再外挂按钮 -->
      <ContentEditor
        ref="mdRef"
        v-model="bodyMd"
        class="orig-editor"
        label="原创稿"
        min-height="360px"
        max-height="48vh"
        empty-text="（空白稿 —— 点右上「✎ 编辑」开始写）"
        render-images
        @save="onSaveDraft()"
        @error="(msg) => toast(msg, 'error')"
      >
      </ContentEditor>

      <ComposeTaxonomy
        ref="composeRef"
        v-model:tags="draftTags"
        v-model:partitions="draftPartitions"
        :tree="partitionTree"
        :body="bodyMd"
        :title="draftTitle"
        v-model:auto-suggest="autoSuggest"
      />

      <!-- 引用建议默认收起：和上面的 AI 建议行是两套入口，同时铺开会显得重复。 -->
      <details v-if="inspiration.length" class="cite-suggest">
        <summary>引用建议（{{ inspiration.length }}）▾</summary>
        <div class="row wrap">
          <span
            v-for="item in inspiration"
            :key="item.note_path"
            class="check-chip"
            :title="item.note_path"
            @click="insertCitation(item)"
          >
            {{ item.title || item.note_path }}
          </span>
        </div>
      </details>
    </div>

    <!-- 右侧栏：文件列表（常驻显示，不再折叠） -->
    <aside class="compose-side">
      <div class="side-block">
        <MyNotesPanel
          :notes="myNotes"
          :truncated="myNotesTruncated"
          :shown="NOTES_CAP"
          @refresh="loadMyNotes()"
          @remove="removeMyNote"
          @load-all="loadMyNotes(true)"
          @open="openMyNote"
        />
      </div>
    </aside>
  </div>
</template>

<style scoped>
/* 模板行：每个模板「按钮 + 叉号」成组，末尾一个＋ */

/* v35：原创区也**正好填满窗口**（用户：每个区最好都这样）。
   左：编辑器卡片；右：文件列表（常驻，不再折叠）。 */
.compose-page {
  display: flex;
  flex-direction: row;
  gap: 12px;
  /* v72d：原来是 height:100% 把卡片钉死在视口高度。建议 chip 一多、
     窗口一矮，尾部「标签/分区」两行就被挤出卡片底边框（用户截图）。
     改成不设固定高度，让卡片随内容长高，外层 .content 本来就能滚。 */
  align-items: stretch;
}
/* 左侧编辑器卡片撑满、内部纵向排，编辑器 flex:1 吃剩余高度 */
.compose-main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  /* v72d：极端矮视口下内部自己滚，绝不让分类行画到卡片外面 */
  overflow-y: auto;
}
/* 右侧栏：固定宽（300 → 150，用户 2026-11-09），内部滚动 */
.compose-side {
  width: 150px;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow-y: auto;
  min-height: 0;
}
.side-block {
  border: 1px solid var(--line, #33353d);
  border-radius: var(--radius);
  padding: 8px 10px;
  background: var(--bg-panel, #1b1c22);
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}

/* ===== v36：把 Vditor 的暗色对齐到本站配色 =====
   用户："原创区的编辑区域白色不和背景，变深色"。
   `theme: 'dark'` 只加 `.vditor--dark` 类并覆盖了一批 CSS 变量，
   默认值是 GitHub 暗色的 #24292e / #2f363d —— 和本站 #161920 差一截，
   看着像"另一块颜色"。这里把变量重指到 --bg-panel / --bg-input。 */
.vditor-host :deep(.vditor--dark) {
  --panel-background-color: var(--bg-panel);
  --toolbar-background-color: var(--bg-elevated);
  --textarea-background-color: var(--bg-input);
  --textarea-text-color: var(--text);
  --border-color: var(--border);
  --second-color: var(--border-light);
  --toolbar-icon-color: var(--text-muted);
  --toolbar-icon-hover-color: var(--text);
  --toolbar-icon-active-color: var(--accent);
}
/* 源码面板（sv 模式左栏）底色 / 滚动条 */
.vditor-host :deep(.vditor-sv) {
  background: var(--bg-input);
}
.vditor-host :deep(.vditor-sv .vditor-reset) {
  color: var(--text);
}
/* 预览栏（右栏）底色：dark.css 只改文字色，底板要自己压深 */
.vditor-host :deep(.vditor-preview) {
  background: var(--bg-panel);
}
.vditor-host :deep(.vditor-preview .vditor-reset) {
  color: var(--text);
}
/* 工具栏分隔线在暗底上太黑，提亮一档 */
.vditor-host :deep(.vditor-toolbar) {
  border-bottom: 1px solid var(--border);
}
.orig-editor {
  flex: 1;
  /* v72d：360px 在矮屏上不可压缩，把下面的分类三行顶出卡片。
     用 30vh 上限，正常屏仍是 360px，矮屏自动让位。 */
  min-height: min(360px, 30vh);
  margin-top: 4px;
}
/* v72b：引用建议和分区树同款折叠，默认不占正文视线 */
.cite-suggest {
  margin-top: 8px;
}
.cite-suggest summary {
  cursor: pointer;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  padding: 2px 0;
}
.cite-suggest .row {
  margin-top: 6px;
}

/* v72：窄屏把 150px 右栏堆到编辑器下面（scoped 内才能压过 [data-v] 基础规则） */
@media (max-width: 720px) {
  .compose-page {
    flex-direction: column;
    height: auto;
    min-height: 100%;
  }
  .compose-main {
    flex: 0 0 auto;
    min-height: 320px;
  }
  .compose-side {
    width: 100%;
    max-height: none;
    overflow-y: visible;
  }
  .side-block {
    flex: 0 0 auto;
  }
}
</style>
