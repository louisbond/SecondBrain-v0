<script setup>
/**
 * 阅读页：B/C 层笔记详情。
 *
 * §6.3 / §11 布局：
 *   标题 + 标签
 *   ✦ AI 摘要（引用块样式）        ← 上
 *   ✎ 个人手稿                      ← 下（垂直排布，不并排）
 *   ▤ 回查原文链接（A 层）
 *   🔗 反链 / 出链 + echarts 反链视图
 */
import { ref, computed, onMounted, watch, inject } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { searchApi, notesApi, itemsApi, noteRoute } from '../api/client'
import MarkdownEditor from '../components/MarkdownEditor.vue'
import { renderMarkdown, stripLeadingTitle } from '../utils/markdown'

const toast = inject('toast')
const refreshSignal = inject('refreshSignal')
const route = useRoute()
const router = useRouter()

const note = ref(null)
const loading = ref(false)
const sourceContent = ref(null)
const showSource = ref(false)
const graphEl = ref(null)
const showGraph = ref(false)
let chart = null

const notePath = () => route.params.path

/**
 * 正文渲染成 HTML。
 *
 * 原来是 `{{ note.body }}` + `white-space: pre-wrap` —— 阅读页把 Markdown 当纯文本显示：
 * `## 小节` 原样带井号、列表看不出层级、`[[双链]]` 点了没反应。
 * 现在走 utils/markdown 的纯函数渲染（先转义再套标签，链接有协议白名单），
 * 并去掉与页面 h1 重复的那行 `# 标题`。
 */
const bodyHtml = computed(() =>
  renderMarkdown(stripLeadingTitle(note.value?.body || '', note.value?.title))
)

/**
 * AI 摘要与个人手稿同样按 Markdown 渲染。
 *
 * 正文渲染了、这两块还是 `white-space: pre-wrap` 的话，同一页会出现
 * 两种排版：手稿里写的 `- 列表` / `**重点**` / `[[双链]]` 全是原样字符。
 * 手稿是用户自己写的，双链还得能点 —— 与正文用同一个渲染器与同一个点击处理。
 */
/** 后端旧版本会把多行字段解析成数组（块标量缺陷），数组要先拼回文本。 */
function asText(value) {
  if (Array.isArray(value)) return value.filter((v) => v != null).join('\n')
  return value == null ? '' : String(value)
}

const summaryHtml = computed(() => renderMarkdown(asText(note.value?.summary)))
const manuscriptHtml = computed(() => renderMarkdown(asText(note.value?.manuscript)))

/**
 * 点正文里的 `[[双链]]` → 跳到那篇笔记。
 *
 * 解析顺序：先看本篇的 outlinks（后端已把引用解析成真实 path），
 * 再退回 /api/notes/suggest 做标题查找。都不中就明确提示，不静默失败。
 */
async function openWikilink(raw) {
  const target = String(raw || '').trim()
  if (!target) return
  const norm = target.replace(/\.md$/, '')
  const hit = (note.value?.outlinks || []).find((o) => {
    const p = String(o.note_path || '')
    return o.title === norm || p.endsWith(`${norm}.md`) || p.includes(`${norm}/`)
  })
  if (hit) {
    router.push(noteRoute(hit.note_path))
    return
  }
  try {
    const r = await notesApi.suggest(norm, 10)
    const items = r.items || []
    const exact = items.find((i) => i.title === norm) || items[0]
    if (exact?.note_path) router.push(noteRoute(exact.note_path))
    else toast(`没找到「${norm}」这篇笔记`, 'warn')
  } catch (e) {
    toast('跳转失败：' + e.message, 'error')
  }
}

function onBodyClick(event) {
  const link = event.target?.closest?.('a[data-wikilink]')
  if (!link) return
  event.preventDefault()
  openWikilink(link.dataset.wikilink)
}

/**
 * 拉取笔记。
 *
 * `resetPanels` 只在**换了一篇笔记**时为 true。
 * 全局刷新信号（窗口聚焦 / 切页）也会调这里 —— 以前无条件把
 * showSource / showGraph 置 false，用户展开原文后 alt-tab 回来，
 * 面板自己合上了。刷新数据不该改变视图状态。
 */
async function load(resetPanels = false) {
  loading.value = true
  try {
    note.value = await notesApi.get(notePath())
    if (resetPanels) {
      sourceContent.value = null
      showSource.value = false
      showGraph.value = false
      // 换笔记时手稿编辑态必须收掉：否则输入框里是上一篇的手稿，
      // 点保存会把它写进当前这篇（跨笔记写错内容）。
      editingManuscript.value = false
      manuscriptDraft.value = ''
      if (chart) {
        chart.dispose()
        chart = null
      }
    }
  } catch (e) {
    toast('加载笔记失败：' + e.message, 'error')
    note.value = null
  } finally {
    loading.value = false
  }
}

async function openSource() {
  showSource.value = !showSource.value
  if (showSource.value && !sourceContent.value) {
    const src = note.value?.frontmatter?.source_inbox
    if (!src) return
    // frontmatter 里存的是 [[...]] 形式的文件名，去掉方括号与扩展名后
    // 交给后端按文件名**精确**匹配（GET /api/items/by-inbox）。
    // 旧做法是拉 500 条列表在客户端 includes() 过滤：既会子串误命中
    // （`-测试` 命中 `-测试 2`），分页一深还找不到。
    const stem = String(src)
      .replace(/^\[\[|\]\]$/g, '')
      .replace(/\.md$/, '')
    try {
      const hit = await itemsApi.byInbox(stem)
      if (hit?.item) {
        sourceContent.value = await itemsApi.content(hit.item.id)
      } else {
        sourceContent.value = { body: '未找到对应的 A 层条目（可能已被删除）', frontmatter: {} }
      }
    } catch (e) {
      // 404 = 没有这条 A 层素材；其它错误才值得打扰用户
      if (e && e.status === 404) {
        sourceContent.value = { body: '未找到对应的 A 层条目（可能已被删除）', frontmatter: {} }
      } else {
        toast('加载原文失败：' + e.message, 'error')
      }
    }
  }
}

async function toggleGraph() {
  showGraph.value = !showGraph.value
  if (!showGraph.value) {
    if (chart) {
      chart.dispose()
      chart = null
    }
    return
  }
  await new Promise((r) => setTimeout(r, 60))
  try {
    const echarts = await import('echarts')
    const data = await searchApi.graph(notePath())
    if (!graphEl.value) return

    if (chart) chart.dispose()
    chart = echarts.init(graphEl.value)

    const nodes = [{ name: note.value.title || '当前笔记' }]
    const seen = new Set([nodes[0].name])

    data.backlinks.forEach((b) => {
      const n = b.title || b.path
      if (!seen.has(n)) {
        seen.add(n)
        nodes.push({ name: n })
      }
    })
    data.outlinks.forEach((o) => {
      const n = o.title || o.path
      if (!seen.has(n)) {
        seen.add(n)
        nodes.push({ name: n })
      }
    })

    chart.setOption({
      tooltip: { trigger: 'item' },
      series: [
        {
          type: 'tree',
          data: [
            {
              name: nodes[0].name,
              children: nodes.slice(1).map((n) => ({ name: n.name }))
            }
          ],
          layout: 'radial',
          symbol: 'circle',
          symbolSize: 12,
          roam: false,
          label: { show: true, position: 'right', fontSize: 11 },
          lineStyle: { color: '#4b5563', curveness: 0.5 }
        }
      ]
    })
  } catch (e) {
    toast('反链视图加载失败：' + e.message, 'error')
  }
}

async function archive() {
  if (!confirm('确认归档这条笔记？将移入 99_Archive/，引用会同步更新。')) return
  try {
    await notesApi.archive(notePath())
    toast('已归档', 'success')
    router.push('/')
  } catch (e) {
    toast('归档失败：' + e.message, 'error')
  }
}

// ---- 补写个人手稿（已入库但手稿为空的 B 层笔记）----
const editingManuscript = ref(false)
const manuscriptDraft = ref('')
const savingManuscript = ref(false)

function startEditManuscript() {
  manuscriptDraft.value = note.value?.manuscript || ''
  editingManuscript.value = true
}

async function saveManuscript() {
  if (!note.value) return
  savingManuscript.value = true
  try {
    await notesApi.fillManuscript(note.value.note_path, manuscriptDraft.value)
    toast('手稿已保存', 'success')
    editingManuscript.value = false
    await load()
  } catch (e) {
    toast('保存失败：' + e.message, 'error')
  } finally {
    savingManuscript.value = false
  }
}

// 换笔记 → 重置面板与编辑态（必须显式传 true：watch 回调的第一个参数是路径）
watch(
  () => route.params.path,
  () => load(true)
)
// 全局刷新信号（窗口聚焦 / 切页）→ 重新拉数据，但保留展开的面板与正在写的草稿
watch(refreshSignal, () => {
  load()
})

onMounted(() => load(true))
</script>

<template>
  <div v-if="note" class="note-view" style="max-width: 860px; margin: 0 auto">
    <div class="card">
      <div class="row">
        <span class="badge" :class="note.level === 'note' ? 'accent' : ''">
          {{ note.level === 'note' ? '创作笔记' : '提炼笔记' }}
        </span>
        <span v-if="note.form" class="badge">
          {{ note.form === 'article' ? '成文' : '碎片' }}
        </span>
        <span v-if="note.digested" class="badge ok">已消化</span>
        <span v-else-if="note.level === 'processed'" class="badge warn">待补手稿</span>
        <div class="spacer" style="flex: 1"></div>
        <button class="btn ghost sm" @click="toggleGraph">反链视图</button>
        <button class="btn ghost sm" @click="archive">归档</button>
      </div>
      <h1 style="margin: 12px 0 8px; font-size: calc(22px * var(--fs-scale, 1))">{{ note.title }}</h1>
      <div class="row wrap">
        <span v-for="t in note.tags" :key="t" class="tag">{{ t }}</span>
        <span
          v-for="p in note.partitions"
          :key="p"
          class="tag"
          style="border-color: var(--accent-border)"
        >
          {{ p }}
        </span>
        <span class="dim mono" style="margin-left: auto">
          {{ note.frontmatter?.created || '' }}
        </span>
      </div>
    </div>

    <!-- AI 摘要（上） -->
    <div v-if="note.summary" class="review-block ai">
      <div class="block-head">
        <span>✦</span> AI 摘要
        <span v-if="note.frontmatter?.ai_model" class="badge">
          {{ note.frontmatter.ai_model }}
        </span>
      </div>
      <div class="block-body">
        <div class="md-body md-body--compact" v-html="summaryHtml" @click="onBodyClick"></div>
      </div>
    </div>

    <!-- 个人手稿（下）——B 层笔记这里是主内容；空的时候给出补写入口 -->
    <div v-if="note.manuscript || note.level === 'processed'" class="review-block human">
      <div class="block-head">
        <span>✎</span> 个人手稿
        <span v-if="!note.manuscript" class="badge warn">待补</span>
        <div class="spacer" style="flex: 1"></div>
        <button v-if="!editingManuscript" class="btn ghost sm" @click="startEditManuscript">
          {{ note.manuscript ? '编辑手稿' : '补写手稿' }}
        </button>
      </div>
      <div v-if="editingManuscript" class="block-body">
        <MarkdownEditor
          v-model="manuscriptDraft"
          compact
          min-height="160px"
          placeholder="写下你的理解、疑问、行动点（/ 插入块，[[ 引用笔记）"
          @save="saveManuscript"
        />
        <div class="row" style="margin-top: 8px">
          <button class="btn primary" :disabled="savingManuscript" @click="saveManuscript">
            {{ savingManuscript ? '保存中…' : '保存手稿' }}
          </button>
          <button class="btn ghost" @click="editingManuscript = false">取消</button>
        </div>
      </div>
      <div v-else class="block-body">
        <div
          v-if="note.manuscript"
          class="md-body md-body--compact"
          v-html="manuscriptHtml"
          @click="onBodyClick"
        ></div>
        <div v-else class="dim">还没有写手稿。</div>
      </div>
    </div>

    <!-- 正文（Markdown 渲染；[[双链]] 可点） -->
    <div v-if="note.body?.trim()" class="card">
      <div class="card-title">正文</div>
      <div class="md-body" v-html="bodyHtml" @click="onBodyClick"></div>
    </div>

    <!-- 回查原文 -->
    <div v-if="note.frontmatter?.source_inbox" class="review-block plain">
      <div class="block-head">
        <span>▤</span> 回查原文
        <span class="dim mono">{{ note.frontmatter.source_inbox }}</span>
        <div class="spacer" style="flex: 1"></div>
        <button class="btn ghost sm" @click="openSource">
          {{ showSource ? '收起' : '展开' }}
        </button>
      </div>
      <div v-if="showSource" class="block-body">
        <div v-if="sourceContent" class="mono" style="white-space: pre-wrap; line-height: 1.7">
          {{ sourceContent.body }}
        </div>
        <div v-else class="dim">加载中……</div>
      </div>
    </div>

    <!-- 反链 -->
    <div class="card">
      <div class="card-title">⛓ 引用关系</div>
      <div class="grid-2">
        <div>
          <label>被引用（反链）</label>
          <div v-if="note.backlinks?.length">
            <RouterLink
              v-for="b in note.backlinks"
              :key="b.note_path"
              :to="noteRoute(b.note_path)"
              class="list-item"
              style="text-decoration: none; color: inherit"
            >
              <div class="grow">
                <div class="title">{{ b.title }}</div>
                <div class="sub">{{ b.kind === 'citation' ? '正文引用' : '确认关联' }}</div>
              </div>
            </RouterLink>
          </div>
          <div v-else class="dim">还没有笔记引用它</div>
        </div>
        <div>
          <label>引用了</label>
          <div v-if="note.outlinks?.length">
            <RouterLink
              v-for="o in note.outlinks"
              :key="o.note_path"
              :to="noteRoute(o.note_path)"
              class="list-item"
              style="text-decoration: none; color: inherit"
            >
              <div class="grow">
                <div class="title">{{ o.title }}</div>
                <div class="sub">{{ o.kind === 'citation' ? '正文引用' : '确认关联' }}</div>
              </div>
            </RouterLink>
          </div>
          <div v-else class="dim">没有引用其他笔记</div>
        </div>
      </div>

      <div v-if="showGraph" ref="graphEl" style="height: 320px; margin-top: 14px"></div>
    </div>
  </div>

  <div v-else-if="!loading" class="empty">
    <div class="icon">▤</div>
    <div>笔记不存在或已被删除</div>
  </div>
</template>
