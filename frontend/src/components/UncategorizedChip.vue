<script setup>
/**
 * 未归类入口（任务条内，「待审阅」与「失败」之间）。
 *
 * 用户要求（v45）：「将『未归类』放在『待审阅』和『失败』的列表之间，并统一样式」。
 *
 * 与其它分组的差异只剩**数据源**（未归类是 notes，其它是 items.status），
 * 外观与交互全部对齐：
 *   · 胶囊复用同一套 `.gtb-chip` 基础样式（scoped 拿不到父级，故在下方补一份
 *     与 GlobalTaskBar 完全相同的规则）；
 *   · 悬停展开浮层、180ms 延迟关闭（浮层里有可点条目，鼠标穿过去不能收）；
 *   · 浮层尺寸 / 行高 / 列表高度上限与 TaskGroupPop 逐项相同。
 *
 * 点击也展开：触摸屏没有 hover，只靠悬停会出现「手机上点不开」。
 */
import { computed, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { noteRoute } from '../api/client'
import { uncategorizedApi } from '../api/taxonomy'

const props = defineProps({
  /** 未归类的数量（跟着全局 stats 轮询走，不另打接口） */
  count: { type: Number, default: 0 }
})
const count = computed(() => props.count)

const router = useRouter()

const open = ref(false)
const items = ref([])
const loading = ref(false)
const fetched = ref(false)

/** 展开时拉一次列表；已经拉过就不重复打接口。 */
async function ensureList() {
  if (fetched.value || loading.value) return
  loading.value = true
  try {
    const d = await uncategorizedApi.list(50)
    items.value = d.items || []
    fetched.value = true
  } catch {
    items.value = []
  } finally {
    loading.value = false
  }
}

/**
 * 悬停展开 + 延迟收起。
 *
 * 与 GlobalTaskBar 的 openPop/scheduleClose 行为一致（180ms）：
 * 鼠标从胶囊移到浮层之间有几像素间隙，纯 CSS :hover 会在路上就收起。
 */
let closeTimer = null

function openPop() {
  if (closeTimer) {
    clearTimeout(closeTimer)
    closeTimer = null
  }
  open.value = true
  ensureList()
}

function scheduleClose() {
  if (closeTimer) clearTimeout(closeTimer)
  closeTimer = setTimeout(() => {
    open.value = false
    closeTimer = null
  }, 180)
}

/** 点击切换（触屏没有 hover）。 */
function toggle() {
  if (open.value) {
    open.value = false
    return
  }
  openPop()
}

/**
 * 点一条未归类的笔记 → 进阅读页。
 *
 * v68 修（用户报「未归类出错了」）：
 * 这里原来用 `it.note_path`，而 `/api/notes/uncategorized` 返回的 `note_path`
 * 是**绝对路径**（`D:/.../ChaoNaoKu/03_Notes/xxx.md`）—— 直接拼进路由就变成
 * `/note/D%3A/AllDocument666/...`，阅读页按库内相对路径解析必然 404。
 *
 * 接口同时给了 `rel_path`（`03_Notes/xxx.md`），优先用它；
 * 万一是老后端没有该字段，再退化成"按 01_Inbox/02_Processed/03_Notes/
 * 99_Archive/_reports 这些已知层名截断"。
 */
function openNote(it) {
  open.value = false
  let path = String(it.rel_path || '').trim()
  if (!path) {
    const raw = String(it.note_path || '').replace(/\\/g, '/')
    const m = raw.match(/(0[123]_[^/]+\/.*|_reports\/.*|99_Archive\/.*)$/)
    path = m ? m[1] : raw
  }
  router.push(noteRoute(path))
}

/**
 * v60（用户要求：「状态栏的未归类要能点进文件管理页面」）。
 *
 * v64 修正：以前跳 `/`（首页），但首页文件树不含未归类笔记，用户点进去
 * 什么也看不到（实测反馈「只跳转到了首页」）。现在直接进独立文件管理页
 * `/files`：按层筛选、搜索、打开、改名、删除都在那一页。
 */
function openManager() {
  open.value = false
  router.push('/files')
}

onUnmounted(() => {
  if (closeTimer) clearTimeout(closeTimer)
})
</script>

<template>
  <div class="gtb-cell" @mouseenter="openPop" @mouseleave="scheduleClose">
    <button
      class="gtb-chip is-uncat"
      :class="{ zero: !count, open }"
      :title="count ? `${count} 篇笔记还没归类，悬停查看` : '所有笔记都已归类'"
      @click="toggle"
    >
      <span class="gtb-num">{{ count }}</span>
      <span class="gtb-label">未归类</span>
    </button>

    <div v-if="open" class="pop" @mouseenter="openPop" @mouseleave="scheduleClose">
      <div class="pop-head">
        <span class="pop-title">未归类</span>
        <span class="dim mono" style="font-size: calc(10.5px * var(--fs-scale, 1))">{{ items.length }} 条</span>
      </div>
      <div class="pop-list">
        <div v-if="loading" class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); padding: 6px 2px">加载中…</div>
        <div v-for="it in items" v-else :key="it.id" class="pop-row" @click="openNote(it)">
          <span class="pop-name" :title="it.title || it.rel_path">
            {{ it.title || '（无标题）' }}
          </span>
        </div>
        <div v-if="!loading && !items.length" class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); padding: 6px 2px">
          所有笔记都已归类
        </div>
      </div>
      <div class="pop-foot">
        <button class="pop-more" title="到文件管理页重命名 / 移动 / 删除" @click="openManager">
          在文件管理里打开 ↗
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
/*
  胶囊与浮层的样式**照抄** GlobalTaskBar 的 `.gtb-chip` 与 TaskGroupPop 的 `.pop`。
  不能省：Vue scoped CSS 不会让父组件的样式作用到子组件根元素，
  少写一条就会与相邻分组长得不一样（这正是用户说的「样式不统一」）。
*/
.gtb-cell {
  position: relative;
  flex: none;
}

.gtb-chip {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--text-dim);
  cursor: pointer;
  font-size: calc(11.5px * var(--fs-scale, 1));
  white-space: nowrap;
  flex: none;
}

.gtb-chip:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--text);
}

.gtb-chip.zero {
  opacity: 0.55;
  cursor: default;
}

.gtb-num {
  font-variant-numeric: tabular-nums;
  font-weight: 650;
  color: var(--text);
}

/* 未归类：待整理的笔记 —— 与「待审阅 / 待加工」同色系（警示色） */
.gtb-chip.is-uncat:not(.zero) {
  border-color: var(--warn);
}
.gtb-chip.is-uncat:not(.zero) .gtb-num {
  color: var(--warn);
}
.gtb-chip.is-uncat.open {
  border-color: var(--accent);
}

/* 浮层：尺寸 / 内边距 / 圆角 / 阴影与 TaskGroupPop 逐项一致 */
.pop {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 60;
  min-width: 300px;
  max-width: 420px;
  padding: 8px;
  border-radius: var(--radius);
  border: 1px solid var(--border-light);
  background: var(--bg-elevated);
  box-shadow: var(--shadow);
}
.pop-head {
  display: flex;
  align-items: baseline;
  gap: 7px;
  padding: 0 4px 6px;
  border-bottom: 1px dashed var(--line);
}
.pop-title {
  font-size: calc(11.5px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text);
}

/* 3 条的高度上限 = 3 × 22px + 间距，与 TaskGroupPop 相同 */
.pop-list {
  max-height: 74px;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 4px 0;
}
.pop-row {
  display: flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 3px;
  border-radius: var(--radius-xs);
  cursor: pointer;
}
.pop-row:hover {
  background: var(--bg-hover);
}
.pop-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.pop-row:hover .pop-name {
  color: var(--text);
}

/* v60：浮层底部入口 —— 去首页文件树里做真正的文件管理 */
.pop-foot {
  margin-top: 4px;
  padding: 6px 2px 0;
  border-top: 1px dashed var(--line);
}
.pop-more {
  width: 100%;
  padding: 4px 6px;
  border: 1px solid transparent;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-dim);
  font-size: calc(11px * var(--fs-scale, 1));
  text-align: left;
  cursor: pointer;
}
.pop-more:hover {
  border-color: var(--accent);
  background: var(--bg-hover);
  color: var(--text);
}
</style>
