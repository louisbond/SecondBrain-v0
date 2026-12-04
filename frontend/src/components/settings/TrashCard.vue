<script setup>
/**
 * 回收站卡（批次 9）。
 *
 * 用户 2026-11-26 的担心很具体：「脚本误改了你的 id=1 状态，虽然能改回，
 * 但如果是删除就回不来了」。所以删除不再立即丢数据 —— 先留 30 天。
 *
 * 为什么不给回收站单独一个导航项：它是**低频救急**功能，
 * 挂在设置 → 常规设置里就够（和「能力」「自检」并排），
 * 侧边栏再加一项会让本来就长的导航更挤。
 *
 * 列表只显示必要信息：标题、什么时候删的、还剩几天、多大。
 * 恢复和彻底删除都要二次确认（彻底删除不可恢复）。
 */
import { computed, inject, ref } from 'vue'
import { trashApi } from '../../api/client'
import { askConfirm } from '../../composables/useConfirm'
import { emitDataChanged } from '../../composables/dataSync'
import { useGlobalTasks } from '../../composables/useGlobalTasks'

const toast = inject('toast', null)

const entries = ref([])
const loading = ref(false)
const keepDays = ref(30)
const busyId = ref('')
/** 彻底删除的二次确认（不可恢复，必须问） */
const confirmId = ref('')

async function load() {
  loading.value = true
  try {
    const d = await trashApi.list()
    entries.value = d.entries || []
    keepDays.value = Number(d.keep_days ?? 30)
  } catch (e) {
    toast?.(`读取回收站失败：${e.message || e}`, 'error')
  } finally {
    loading.value = false
  }
}

function humanSize(bytes) {
  const n = Number(bytes || 0)
  if (n <= 0) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`
}

function whenText(iso) {
  const s = String(iso || '')
  if (!s) return ''
  // 后端给的是 ISO；只显示到分钟就够（回收站不要求秒级）
  return s.replace('T', ' ').slice(0, 16)
}

function leftText(e) {
  const d = e.days_left
  if (d === null || d === undefined) return '永久保留'
  if (d <= 0) return '即将清理'
  return `还剩 ${d} 天`
}

async function restore(e) {
  if (busyId.value) return
  busyId.value = e.trash_id
  try {
    const r = await trashApi.restore(e.trash_id)
    const warns = r.warnings || []
    if (r.ok) {
      toast?.(
        warns.length ? `已恢复，但：${warns.join('；')}` : '已恢复到原位置',
        warns.length ? 'warn' : 'success',
        7000
      )
    } else {
      toast?.(`恢复失败：${warns.join('；') || '未知原因'}`, 'error', 9000)
    }
    // 恢复会改变条目数/状态，任务栏与各列表都要跟上
    useGlobalTasks().refresh()
    emitDataChanged('taskbar')
    await load()
  } catch (err) {
    toast?.(`恢复失败：${err.message || err}`, 'error')
  } finally {
    busyId.value = ''
  }
}

async function purge(e) {
  if (busyId.value) return
  if (confirmId.value !== e.trash_id) {
    confirmId.value = e.trash_id
    setTimeout(() => {
      if (confirmId.value === e.trash_id) confirmId.value = ''
    }, 4000)
    return
  }
  confirmId.value = ''
  busyId.value = e.trash_id
  try {
    await trashApi.purge(e.trash_id)
    toast?.('已彻底删除（不可恢复）', 'success')
    await load()
  } catch (err) {
    toast?.(`删除失败：${err.message || err}`, 'error')
  } finally {
    busyId.value = ''
  }
}

const totalSize = computed(() => entries.value.reduce((n, e) => n + Number(e.size || 0), 0))

/*
 * ---------------- 展开 / 收起（v71j）----------------
 *
 * 用户 2026-11-29：「回收站 114 项全平铺，太占页面了」。
 *
 * 回收站是**低频救急**功能，绝大多数时候是空或几条。114 条平铺会把
 * 设置页撑到好几屏，把下面日常要用的卡片全挤下去。
 * 所以默认收起，只留一行标题（带条目数），要看才点开。
 *
 * 状态放组件内而不是 localStorage：这是"本次看一眼"的临时意图。
 * 记住它反而糟 —— 上次看过一次，以后每次进设置页都展开 114 行。
 */
const open = ref(false)

/** 已勾选的 trash_id（Set 而不是数组：判重 O(1)，语义就是"集合"） */
const checked = ref(new Set())

/** 全选判据：当前**全部**条目都已勾选 */
const allChecked = computed(
  () => entries.value.length > 0 && checked.value.size === entries.value.length
)

function toggleOpen() {
  open.value = !open.value
  // 收起时清空勾选：收着还记着"你上次勾了 7 条"，会让下次展开时
  // 「删除选中」带着用户看不见的目标 —— 这是危险的默认值。
  if (!open.value) checked.value = new Set()
}

function isChecked(id) {
  return checked.value.has(id)
}

function toggleOne(id) {
  // Set 是可变对象：必须换一个新 Set 才会触发 ref 的依赖
  const next = new Set(checked.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  checked.value = next
}

function toggleAll() {
  checked.value = allChecked.value ? new Set() : new Set(entries.value.map((e) => e.trash_id))
}

/** 批量彻底删除中（按钮转圈防连点 —— 逐条删几十个要一会儿） */
const purging = ref(false)

async function purgeChecked() {
  if (purging.value) return
  const ids = entries.value.filter((e) => checked.value.has(e.trash_id)).map((e) => e.trash_id)
  if (!ids.length) return
  const okGo = await askConfirm({
    title: `彻底删除 ${ids.length} 项`,
    lines: [
      `将从回收站删除 ${ids.length} 项，**不可恢复**。`,
      '如果只是想放回原位置，用每行的「恢复」。'
    ],
    okText: `删除 ${ids.length} 项`,
    danger: true
  })
  if (!okGo) return
  purging.value = true
  let ok = 0
  const failed = []
  // 逐条调接口：后端只有 `DELETE /api/trash/{id}`，没有批量端点
  // （见 app/api/routes/trash.py 顶部注释，那里明确说了为什么不做批量）。
  // 逐条的好处是单条失败不影响别的；代价是 N 次往返，量级可接受。
  for (const id of ids) {
    try {
      await trashApi.purge(id)
      ok += 1
    } catch (e) {
      failed.push({ id, error: String(e?.message || e) })
    }
  }
  purging.value = false
  // 部分失败**必须点名**：否则用户以为全删了，实际漏了几条
  if (failed.length) {
    const names = failed
      .slice(0, 2)
      .map((f) => f.id)
      .join('、')
    const more = failed.length > 2 ? ` 等 ${failed.length} 项` : ''
    toast?.(`已删除 ${ok} 项；失败 ${names}${more}：${failed[0].error}`, 'warn', 9000)
  } else {
    toast?.(`已彻底删除 ${ok} 项（不可恢复）`, 'success')
  }
  checked.value = new Set()
  await load()
}

load()
</script>

<template>
  <div class="card">
    <!--
      标题行整行可点（v71j）：展开 / 收起。
      用 <button> 不用 <div @click> —— 键盘 Tab 能聚焦、Enter/Space 能触发，
      读屏念成"按钮"而不是一段文字。
    -->
    <div class="card-title">
      <button
        class="tr-head"
        type="button"
        :aria-expanded="open ? 'true' : 'false'"
        :title="open ? '收起回收站' : '展开回收站'"
        @click="toggleOpen"
      >
        <span class="tr-caret" aria-hidden="true">{{ open ? '▾' : '▸' }}</span>
        <span class="tr-icon" aria-hidden="true">✕</span>
        <span>回收站</span>
        <span v-if="entries.length" class="badge">{{ entries.length }} 项</span>
        <span v-else class="tr-empty-hint">空</span>
      </button>

      <div class="spacer" style="flex: 1"></div>

      <!-- 删除选中：只在展开且真的勾了东西时出现（没勾时它只是个误导的按钮） -->
      <button
        v-if="open && checked.size"
        class="btn ghost sm tr-purge-batch"
        :disabled="purging"
        :title="`彻底删除已勾选的 ${checked.size} 项（不可恢复）`"
        @click="purgeChecked"
      >
        {{ purging ? '删除中…' : `删除选中 ${checked.size} 项` }}
      </button>
      <button class="btn ghost sm" :disabled="loading" @click="load">
        {{ loading ? '读取中…' : '⟳ 刷新' }}
      </button>
    </div>

    <!-- 收起态且是空的：一句话说明（空的时候不值得让人点开看） -->
    <div v-if="!open && !entries.length" class="dim" style="font-size: calc(12px * var(--fs-scale, 1)); padding: 2px 0">
      回收站是空的。删除素材或笔记后会先放这里{{ keepDays > 0 ? `，保留 ${keepDays} 天` : '' }}。
    </div>

    <template v-if="open">
      <div v-if="!entries.length" class="dim" style="font-size: calc(12px * var(--fs-scale, 1)); padding: 4px 0">
        回收站是空的。删除素材或笔记后会先放这里{{ keepDays > 0 ? `，保留 ${keepDays} 天` : '' }}。
      </div>

      <template v-else>
        <!-- 全选行：114 条靠逐个点勾不现实 -->
        <div class="tr-bulk">
          <label class="tr-check">
            <input type="checkbox" :checked="allChecked" @change="toggleAll" />
            <span>全选（{{ entries.length }} 项）</span>
          </label>
          <span v-if="checked.size" class="dim tr-picked">已选 {{ checked.size }} 项</span>
        </div>

        <div v-for="e in entries" :key="e.trash_id" class="tr-row">
          <input
            type="checkbox"
            class="tr-row-check"
            :checked="isChecked(e.trash_id)"
            :aria-label="`选择「${e.title || '无标题'}」`"
            @change="toggleOne(e.trash_id)"
          />
          <span class="tr-dot" :class="e.kind" />
          <span class="tr-title" :title="e.title">{{ e.title || '（无标题）' }}</span>
          <span class="tr-meta dim mono">{{ whenText(e.deleted_at) }}</span>
          <span class="tr-meta dim">{{ humanSize(e.size) }}</span>
          <span class="tr-left" :class="{ soon: e.days_left !== null && e.days_left <= 3 }">
            {{ leftText(e) }}
          </span>
          <button
            class="btn ghost sm"
            :disabled="busyId === e.trash_id"
            title="恢复到原位置（会重建索引）"
            @click="restore(e)"
          >
            {{ busyId === e.trash_id ? '恢复中…' : '恢复' }}
          </button>
          <button
            class="btn ghost sm tr-del"
            :class="{ confirm: confirmId === e.trash_id }"
            :disabled="busyId === e.trash_id"
            :title="
              confirmId === e.trash_id ? '再点一次彻底删除（不可恢复）' : '彻底删除（不可恢复）'
            "
            @click="purge(e)"
          >
            {{ confirmId === e.trash_id ? '确认删除?' : '✕' }}
          </button>
        </div>
        <div class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); margin-top: 6px">
          共 {{ humanSize(totalSize) }}。<template v-if="keepDays > 0">
            超过 {{ keepDays }} 天的记录会自动清理，之后无法恢复。 </template
          ><template v-else>当前设为永久保留，不会自动清理。</template>
        </div>
      </template>
    </template>

    <div class="card-note">
      删除的素材与笔记会先放这里，文件原样保留（含 A 层原文、音频、B 层成品）。
      恢复会按快照重建条目与索引；如果原位置已有同名文件，会以「-恢复」后缀放回， 不会覆盖新内容。
    </div>
  </div>
</template>

<style scoped>
/* `.card-note` 是设置页的局部样式，组件里要自己写一份 */
.card-note {
  margin-top: 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
  color: var(--text-dim);
}
/* 标题行做成按钮：整行可点，但视觉上仍是标题（不要按钮底色/边框） */
.tr-head {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  font-weight: inherit;
  cursor: pointer;
  text-align: left;
}
.tr-head:hover .tr-caret {
  color: var(--accent);
}
/* 展开指示：只占 9px，比换图标省视觉噪音 */
.tr-caret {
  display: inline-block;
  width: 9px;
  font-size: calc(9px * var(--fs-scale, 1));
  line-height: 1;
  color: var(--text-muted);
}
.tr-icon {
  opacity: 0.8;
}
.tr-empty-hint {
  font-size: calc(11px * var(--fs-scale, 1));
  font-weight: 400;
  color: var(--text-muted);
}

/* 批量操作行（全选 + 已选数） */
.tr-bulk {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 0 6px;
  border-bottom: 1px solid var(--line);
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.tr-picked {
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}

/* checkbox + 文字（全选那个）；行内的只有框，靠 aria-label 说明 */
.tr-check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
  color: var(--text-dim);
}
.tr-check input,
.tr-row-check {
  margin: 0;
  width: 13px;
  height: 13px;
  flex: none;
  accent-color: var(--accent, #6c8cff);
  cursor: pointer;
}

.tr-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  font-size: calc(12px * var(--fs-scale, 1));
  border-bottom: 1px dashed var(--line);
}
.tr-row:last-of-type {
  border-bottom: none;
}
.tr-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-muted);
}
.tr-dot.item {
  background: var(--accent);
}
.tr-dot.note {
  background: var(--ok, #4caf7d);
}
.tr-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
}
.tr-meta {
  flex: none;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-muted);
}
.tr-left {
  flex: none;
  font-size: calc(11px * var(--fs-scale, 1));
  color: var(--text-dim);
  min-width: 62px;
  text-align: right;
}
.tr-left.soon {
  color: var(--warn);
}
.tr-del.confirm {
  color: var(--danger);
  border-color: color-mix(in srgb, var(--danger) 45%, transparent);
  font-weight: 700;
}
/* 批量删除：危险动作，用危险色描边（与逐条 ✕ 的二次确认态同色系） */
.tr-purge-batch {
  color: var(--danger);
  border-color: color-mix(in srgb, var(--danger) 45%, transparent);
}
.tr-purge-batch:hover:not(:disabled) {
  background: color-mix(in srgb, var(--danger) 12%, transparent);
}
</style>
