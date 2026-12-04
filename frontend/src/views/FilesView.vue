<script setup>
/**
 * 文件管理（v61）：独立页面，按四层目录看全部文件。
 *
 * 用户 2026-11-20 要求：「做一个独立页面，但首页不动，点击文件列表上的
 * 按钮也能跳到独立页面」。所以入口有两个：导航没有改，首页文件树的
 * 「文件管理 ↗」按钮跳到这里。
 *
 * 数据来源是 `/api/workbench/vault-tree`（直接扫库，A/B/C/D 四层都能看到），
 * 而不是 notes 索引 —— 索引只收 note/processed，A 层原始素材会漏掉。
 */
import { computed, inject, onMounted, ref } from 'vue'
import { askConfirm } from '../composables/useConfirm'
import { useRouter } from 'vue-router'
import { itemsApi, notesApi, workbenchApi } from '../api/client'

const router = useRouter()
const toast = inject('toast', () => {})

/** 四层目录 → 展示名。顺序即展示顺序（D 层日志报表放最后）。 */
const LAYERS = [
  { key: '01_Inbox', label: 'A 层 · 原素材', cls: 'a' },
  { key: '02_Processed', label: 'B 层 · 提炼', cls: 'b' },
  { key: '03_Notes', label: 'C 层 · 原创', cls: 'c' },
  { key: '99_Archive', label: '归档', cls: 'x' },
  { key: '_reports', label: 'D 层 · 日志报表', cls: 'd' },
  { key: 'assets', label: '附件', cls: 'x' }
]

const loading = ref(false)
const files = ref([])
const query = ref('')
const layer = ref('')

function walk(nodes, out = []) {
  for (const n of nodes || []) {
    if (n.kind === 'file') out.push({ path: String(n.path || ''), name: String(n.name || '') })
    else if (n.children) walk(n.children, out)
  }
  return out
}

function layerOf(path) {
  const top = String(path || '').split('/')[0]
  return LAYERS.find((l) => l.key === top) || { key: top, label: top, cls: 'x' }
}

function baseName(path) {
  const parts = String(path || '').split('/')
  return (parts[parts.length - 1] || '').replace(/\.md$/i, '')
}

async function load() {
  loading.value = true
  try {
    // v71z：后端返回的是 `{ tree: [...] }`，api.get 不会自动解包。
    // 以前这里直接把对象塞进 walk()，`for (const n of {...})` 抛
    // "is not iterable" → 整页红字「读取文件列表失败」，一个文件都列不出来。
    // 首页（HomeView）早就做了同样的兜底，这里漏了。
    const res = await workbenchApi.vaultTree()
    const tree = Array.isArray(res) ? res : res?.tree
    files.value = walk(tree).sort((a, b) => a.path.localeCompare(b.path, 'zh'))
  } catch (e) {
    toast(`读取文件列表失败：${e.message}`, 'error')
    files.value = []
  } finally {
    loading.value = false
  }
}

const counts = computed(() => {
  const m = {}
  for (const f of files.value) {
    const k = layerOf(f.path).key
    m[k] = (m[k] || 0) + 1
  }
  return m
})

const shown = computed(() => {
  const q = query.value.trim().toLowerCase()
  return files.value.filter((f) => {
    if (layer.value && layerOf(f.path).key !== layer.value) return false
    if (!q) return true
    return f.path.toLowerCase().includes(q) || baseName(f.path).toLowerCase().includes(q)
  })
})

/**
 * 多选状态（v70h，用户 2026-11-23）。
 *
 * 原话：「凡是带有【删除】的列表都要可多选，实现多选删除」。
 * 文件管理是最需要批量删的地方（一次删十几篇很常见），以前只能一条条点。
 * 勾选逻辑复用审阅区那套（Set + 全选/清空）。
 */
const multiMode = ref(false)
const checked = ref(new Set())

const allChecked = computed(
  () => shown.value.length > 0 && shown.value.every((f) => checked.value.has(f.path))
)

function toggleCheck(path) {
  const next = new Set(checked.value)
  if (next.has(path)) next.delete(path)
  else next.add(path)
  checked.value = next
}

function toggleAll() {
  checked.value = allChecked.value ? new Set() : new Set(shown.value.map((f) => f.path))
}

/** 批量删除：逐条删，单条失败不影响其他，最后汇总报告。 */
async function removeChecked() {
  const targets = shown.value.filter((f) => checked.value.has(f.path))
  if (!targets.length) return
  const list = targets
    .slice(0, 10)
    .map((f) => `· ${baseName(f.path)}`)
    .join('\n')
  const more = targets.length > 10 ? `\n… 还有 ${targets.length - 10} 个` : ''
  const okDel = await askConfirm({
    title: `删除 ${targets.length} 个文件`,
    lines: [
      `删除这 ${targets.length} 个文件？`,
      list,
      more,
      '不可恢复。A 层素材会连带删掉它的成品。'
    ].filter(Boolean),
    danger: true
  })
  if (!okDel) return
  let ok = 0
  const fails = []
  for (const f of targets) {
    try {
      if (layerOf(f.path).key === '01_Inbox') {
        // A 层走条目级联删除（与审阅区同一套语义）
        const r = await itemsApi.byInbox(f.path)
        if (r?.id) await itemsApi.del(r.id)
      } else {
        await notesApi.remove(f.path)
      }
      ok += 1
    } catch (e) {
      fails.push(`${baseName(f.path)}：${e.message || e}`)
    }
  }
  checked.value = new Set()
  if (ok) toast(`已删除 ${ok} 个文件`, 'ok')
  if (fails.length) toast(`${fails.length} 个删除失败：${fails[0]}`, 'error')
  await load()
}

function openFile(f) {
  router.push(`/note/${encodeURIComponent(f.path)}`)
}

/** v64：原地改名（后端会同步 notes.note_path 与 items 里的文件路径）。 */
async function renameFile(f) {
  const cur = baseName(f.path)
  const next = window.prompt('新的文件名（不用写 .md）', cur)
  if (next === null) return
  const name = String(next).trim()
  if (!name || name === cur) return
  try {
    const r = await notesApi.rename(f.path, name)
    toast(r?.renamed ? '已改名' : '名字没变', r?.renamed ? 'success' : 'info')
    await load()
  } catch (e) {
    toast(`改名失败：${e.detail || e.message || e}`, 'error')
  }
}

/** v64：移动到另一层/目录（后端 /api/notes/move 只接受目标目录）。 */
async function moveFile(f) {
  const curDir = String(f.path).split('/').slice(0, -1).join('/')
  const choice = window.prompt(
    `移动到哪个目录？（相对知识库，例如 03_Notes/日常；留空取消）\n当前：${curDir || '（根目录）'}`,
    curDir
  )
  if (choice === null) return
  const toDir = String(choice).trim()
  if (!toDir || toDir === curDir) return
  try {
    const r = await notesApi.move(f.path, toDir)
    toast(r?.moved ? '已移动' : '位置没变', r?.moved ? 'success' : 'info')
    await load()
  } catch (e) {
    toast(`移动失败：${e.detail || e.message || e}`, 'error')
  }
}

/** v64：直接建一篇新笔记（不用绕去原创区）。 */
async function createNote() {
  const title = window.prompt('新建笔记的标题', '未命名笔记')
  if (title === null) return
  const t = String(title).trim()
  if (!t) return
  try {
    const r = await notesApi.create({ title: t, body: '', level: 'note' })
    toast('已创建', 'success')
    await load()
    if (r?.note_path) openFile({ path: r.note_path })
  } catch (e) {
    toast(`新建失败：${e.detail || e.message || e}`, 'error')
  }
}

async function removeFile(f) {
  // v65：A 层原素材走 items 的级联删除（连同 B 层成品 / 引用它的 C 层一起删），
  // 这样从文件管理里删和从审阅区删是同一套语义；B/C/D 层仍是普通笔记删除。
  const isA = layerOf(f.path).key === '01_Inbox'
  if (!isA) {
    const okOne = await askConfirm({
      title: '删除文件',
      lines: [`删除「${baseName(f.path)}」？`, '只删这个文件，A 层原素材不受影响，不可恢复。'],
      danger: true
    })
    if (!okOne) return
    try {
      await notesApi.remove(f.path)
      toast('已删除', 'ok')
      await load()
    } catch (e) {
      toast(`删除失败：${e.message}`, 'error')
    }
    return
  }
  let itemId = 0
  try {
    const r = await itemsApi.byInbox(f.path)
    itemId = Number(r?.item?.id || 0)
  } catch {
    // 队列里没有对应素材（比如手工放进 A 层的文件）就退回普通删除
  }
  if (!itemId) {
    const okOrphan = await askConfirm({
      title: '删除孤立文件',
      lines: [`「${baseName(f.path)}」在采集队列里找不到对应素材，只删这个文件？`],
      danger: true
    })
    if (!okOrphan) return
    await notesApi.remove(f.path)
    await load()
    return
  }
  let rel = null
  try {
    rel = (await itemsApi.related(itemId)).related
  } catch {
    // 拿不到预览就只做普通确认
  }
  const words = [`删除「${baseName(f.path)}」？这条是 A 层原素材。`]
  if (rel) {
    const gone = []
    if (rel.audio && rel.audio.exists)
      gone.push(rel.audio.shared ? '归档音频（共用，保留）' : '归档音频')
    if (rel.processed?.length) gone.push(`B 层成品 ${rel.processed.length} 个`)
    if (rel.citations?.length) gone.push(`引用它的 C 层 ${rel.citations.length} 个`)
    if (gone.length) words.push('', '会一起删掉：' + gone.join('、'))
  }
  words.push('', '不可恢复。')
  if (!confirm(words.join('\n'))) return
  try {
    const r = await itemsApi.del(itemId)
    const n = r?.deleted_notes?.length || 0
    toast(n ? `已删除，连带清掉 ${n} 个派生文件` : '已删除', 'ok')
    await load()
  } catch (e) {
    toast(`删除失败：${e.message}`, 'error')
  }
}

onMounted(load)
</script>

<template>
  <section class="files-view">
    <div class="head">
      <h1>▤ 文件管理</h1>
      <p class="dim">
        全部文件都在知识库里（A 原素材 / B 提炼 / C 原创 / D 日志报表），
        打开、改名、移动、删除、新建都在这里做；改名会同步首页文件树与审阅/加工区的路径。
      </p>
    </div>

    <div class="toolbar card">
      <input v-model="query" class="input" type="search" placeholder="搜索文件名或路径…" />
      <div class="layers">
        <button class="btn sm" :class="{ on: layer === '' }" @click="layer = ''">
          全部 {{ files.length }}
        </button>
        <button
          v-for="l in LAYERS"
          :key="l.key"
          class="btn sm"
          :class="{ on: layer === l.key }"
          @click="layer = l.key"
        >
          {{ l.label }} {{ counts[l.key] || 0 }}
        </button>
      </div>
      <div class="spacer" style="flex: 1"></div>
      <!-- v70h（用户要求「带删除的列表都要能多选」）：多选开关 + 批量删除 -->
      <label class="chk-inline" title="勾选多条后批量删除">
        <input v-model="multiMode" type="checkbox" @change="checked = new Set()" />
        多选
      </label>
      <template v-if="multiMode">
        <button class="btn ghost sm" @click="toggleAll">
          {{ allChecked ? '清空' : '全选' }}
        </button>
        <button class="btn ghost sm danger" :disabled="!checked.size" @click="removeChecked">
          删除 {{ checked.size }} 个
        </button>
      </template>
      <button class="btn primary sm" @click="createNote">＋ 新建笔记</button>
      <button class="btn ghost sm" :disabled="loading" @click="load">
        {{ loading ? '读取中…' : '⟳ 刷新' }}
      </button>
    </div>

    <div class="card list">
      <div class="row head-row">
        <span class="c-layer">层</span>
        <span class="c-name">名称</span>
        <span class="c-path">路径</span>
        <span class="c-ops">操作</span>
      </div>
      <div v-if="!shown.length" class="empty dim">
        {{ loading ? '读取中…' : '没有匹配的文件' }}
      </div>
      <div v-for="f in shown" :key="f.path" class="row" :class="{ on: checked.has(f.path) }">
        <span v-if="multiMode" class="c-chk">
          <input type="checkbox" :checked="checked.has(f.path)" @change="toggleCheck(f.path)" />
        </span>
        <span class="c-layer">
          <span class="layer-badge" :class="layerOf(f.path).cls">
            {{ layerOf(f.path).label.split(' · ')[0] }}
          </span>
        </span>
        <span class="c-name link" :title="baseName(f.path)" @click="openFile(f)">
          {{ baseName(f.path) }}
        </span>
        <span class="c-path dim" :title="f.path">{{ f.path }}</span>
        <span v-if="!multiMode" class="c-ops">
          <button class="btn ghost sm" @click="openFile(f)">打开</button>
          <button class="btn ghost sm" @click="renameFile(f)">重命名</button>
          <button class="btn ghost sm" @click="moveFile(f)">移动</button>
          <button class="btn ghost sm danger" @click="removeFile(f)">删除</button>
        </span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.files-view {
  padding: 18px 20px 40px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.head h1 {
  margin: 0 0 4px;
  font-size: calc(18px * var(--fs-scale, 1));
}
.head p {
  margin: 0;
  font-size: calc(12px * var(--fs-scale, 1));
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 12px;
}
.toolbar .input {
  width: 240px;
}
.layers {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.layers .btn.on {
  background: var(--accent-weak, rgba(80, 120, 255, 0.14));
  border-color: var(--accent, #5078ff);
}
.list {
  padding: 6px 4px 10px;
}
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border-radius: 6px;
  font-size: calc(12.5px * var(--fs-scale, 1));
}
.row:hover {
  background: var(--hover, rgba(127, 127, 127, 0.08));
}
.head-row {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--dim, #888);
  text-transform: uppercase;
}
.c-layer {
  width: 78px;
  flex: none;
}
/* v70h：多选态的行内勾选框 + 选中行高亮（与审阅区同一套观感） */
.c-chk {
  width: 20px;
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
}
.row.on {
  background: var(--accent-soft, rgba(108, 140, 255, 0.12));
}
.chk-inline {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: calc(12px * var(--fs-scale, 1));
  cursor: pointer;
  user-select: none;
}
.c-name {
  width: 220px;
  flex: none;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}
.c-name.link {
  cursor: pointer;
}
.c-name.link:hover {
  text-decoration: underline;
}
.c-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.c-ops {
  width: 118px;
  flex: none;
  display: flex;
  gap: 4px;
  justify-content: flex-end;
}
.c-ops .danger {
  color: var(--danger);
}
.layer-badge {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: calc(10.5px * var(--fs-scale, 1));
  border: 1px solid currentColor;
  opacity: 0.85;
}
.layer-badge.a {
  color: #3b82f6;
}
.layer-badge.b {
  color: #10b981;
}
.layer-badge.c {
  color: #a855f7;
}
.layer-badge.d {
  color: #f59e0b;
}
.layer-badge.x {
  color: #888;
}
.empty {
  padding: 26px 12px;
  text-align: center;
  font-size: calc(12.5px * var(--fs-scale, 1));
}

/* v72：窄屏把固定宽度列改成换行列表 */
@media (max-width: 720px) {
  .head-row {
    display: none;
  }
  .toolbar .input {
    width: 100%;
  }
  .row {
    flex-wrap: wrap;
    gap: 6px;
    padding: 10px 8px;
  }
  .c-layer,
  .c-name,
  .c-path,
  .c-ops {
    width: auto;
    flex: 1 1 auto;
    min-width: 0;
  }
  .c-name,
  .c-path,
  .c-ops {
    flex: 1 1 100%;
  }
  .c-path {
    white-space: normal;
    word-break: break-all;
  }
  .c-ops {
    justify-content: flex-start;
    flex-wrap: wrap;
  }
}
</style>
