<script setup>
/**
 * 任务分组浮层（hover 展开）。
 *
 * 用户要求（2026-11-18）：
 *   · 每一项在鼠标经过时**向下展开**，最多能显示 3 个文件
 *   · 文件名右侧有 ✕：点一下**终止**（非失败组）或**删除**（失败组）
 *   · 失败队列里除 ✕（删除）外还有**重载符号**（重试）
 *   · 浮层内容允许**滚轮向下滑动**
 *   · 底部「查看全部 →」进该组的队列页
 *
 * 为什么单独成组件：主任务条已经 350 行，浮层的状态（悬停、确认删除、
 * 滚动容器）再加进去就要顶破 500 行棘轮。拆开各自都短。
 */
import { ref, computed, inject } from 'vue'
import { useRouter } from 'vue-router'
import { itemsApi, jobsApi } from '../api/client'
import { useGlobalTasks } from '../composables/useGlobalTasks'
import { emitDataChanged } from '../composables/dataSync'
import { queueText, queueTitle } from '../utils/queueText'
import { requestFocusItem } from '../composables/review/focusRequest'

const props = defineProps({
  /** 该分组的关键字（对应 useGlobalTasks 的 STAGES.key） */
  stageKey: { type: String, required: true },
  /** 该组的标签（浮层标题用） */
  label: { type: String, default: '' },
  /** 该组的文件列表 */
  items: { type: Array, default: () => [] },
  /** 最多显示几条（用户要求 3 条） */
  limit: { type: Number, default: 3 }
})

const router = useRouter()
const toast = inject('toast')

/** 正在操作的文件 id：按钮转圈，防止连点 */
const busyId = ref(null)
/** 二次确认：删除是不可恢复操作，✕ 先点一下变「确认?」 */
const confirmId = ref(null)

const shown = computed(() => props.items.slice(0, props.limit))

/** 失败组：✕ 是删除；其它组：✕ 是终止。 */
const isFailed = computed(() => props.stageKey === 'failed')

function short(text) {
  const t = String(text || '').trim()
  return t.length > 22 ? t.slice(0, 22) + '…' : t || '未命名'
}

/** 点「查看全部」→ 进该组的队列页。 */
function viewAll() {
  router.push({ path: '/queue', query: { stage: props.stageKey } })
}

/** 点文件本身 → 进队列页并定位到这条（详情自动展开）。 */
function openItem(it) {
  // v73：同时登记「下次进审阅区时选中这条」—— 与 StatusView 同一口径。
  // 队列页用 ?item= 展开详情；若这条的下一站是加工区，focusRequest 接手。
  requestFocusItem(it.id)
  router.push({ path: '/queue', query: { stage: props.stageKey, item: it.id } })
}

/**
 * 停止 / 删除（v70 重做：两个动作都要有）。
 *
 * 用户原话：「任务栏的删除要有终止任务/删除文件的功能，而非仅仅是删除记录」。
 *
 * 旧实现按分组二选一：失败组只能删、其它组只能终止 ——
 * 于是「正在采集中但我不想采了，同时想把已落盘的文件也清掉」做不到，
 * 只能先终止再去别处删；而失败组想"只清记录、保留文件"也做不到。
 *
 * v70h（用户 2026-11-23）：「任务栏只有一个叉号就行，点击即是清除任务」。
 * 所以合并成**一个 ✕**，点一次变 ? 二次确认，再点执行：
 *   先停 job（避免 worker 在文件删掉后继续写）→ 再删条目 + 原文/音频/成品
 * 以前的「⏹ 终止（保留文件）」作为独立按钮去掉了 —— 用户明确说只需一个。
 */
/**
 * 哪些状态还有**在跑的任务**需要先停掉。
 *
 * v70h：UI 上只留一个 ✕（用户要求），但删之前必须先把 job 停掉 ——
 * 否则正在转写的 worker 会在文件被删后继续写，留下僵尸 job 和
 * "删了又冒出来"的怪象。所以"终止"从独立按钮变成删除的前置步骤。
 */
const RUNNING_STATES = new Set(['queued', 'extracting', 'raw_ready', 'ready_to_parse', 'extracted'])

/** 🗑 删除文件：二次确认后删条目（含 A 层原文、音频、B/C 层成品）。 */
async function onDelete(it) {
  if (busyId.value) return
  if (confirmId.value !== it.id) {
    confirmId.value = it.id
    setTimeout(() => {
      if (confirmId.value === it.id) confirmId.value = null
    }, 3000)
    return
  }
  confirmId.value = null
  busyId.value = it.id
  try {
    // v70h：先停 job 再删。正在转写的任务如果直接删条目，
    // worker 仍会往已删的路径写，留下僵尸 job 和"删了又冒出来"。
    if (RUNNING_STATES.has(String(it.status || ''))) {
      try {
        await jobsApi.terminate(it.id)
      } catch {
        /* 已经结束了就没什么可停的，继续删 */
      }
    }
    const r = await itemsApi.del(it.id)
    const extra = r?.deleted_notes?.length ? `，连带删除 ${r.deleted_notes.length} 个成品` : ''
    // 批次 9：删掉的东西进了回收站，得让用户知道"还能找回来" ——
    // 否则他以为数据没了，会去重新采集一遍。
    const back = r?.recoverable ? '（已放入回收站，30 天内可恢复）' : ''
    toast?.(`已删除「${short(it.title)}」${extra}${back}`, 'success', 6000)
    // 删除会减少任务分组数字，主动推一次让任务栏立刻更新
    useGlobalTasks().refresh()
    // v70h：同时广播给**所有**列表（审阅区 / 任务列表 / 看板）。
    // 只刷任务栏的话，审阅区还挂着那条 = 用户说的"假删除"。
    emitDataChanged('taskbar')
  } catch (e) {
    toast?.('删除失败：' + (e.message || e), 'error')
  } finally {
    busyId.value = null
  }
}

/** 失败组的 ↻：重试这条。 */
async function onReload(it) {
  if (busyId.value) return
  busyId.value = it.id
  try {
    await itemsApi.retry(it.id)
    toast?.(`已重新排队「${short(it.title)}」`, 'success')
    // 重试会改状态（extract_failed → queued），各列表都要跟上
    emitDataChanged('taskbar')
  } catch (e) {
    toast?.('重试失败：' + (e.message || e), 'error')
  } finally {
    busyId.value = null
  }
}
</script>

<template>
  <div class="pop">
    <div class="pop-head">
      <span class="pop-title">{{ label }}</span>
      <span class="dim mono" style="font-size: calc(10.5px * var(--fs-scale, 1))">{{ items.length }} 条</span>
    </div>

    <!--
      最多 3 条，但**允许滚轮上下滑**：
      用户明确要求「最多能显示 3 个文件」但「允许滚轮向下滑动」——
      也就是 3 条是视口高度，不是条数上限。超出部分滚动查看。
    -->
    <div class="pop-list">
      <div
        v-for="it in shown"
        :key="it.id"
        class="pop-row"
        :class="{ failed: it.status === 'extract_failed' || it.status === 'ai_failed' }"
        @click="openItem(it)"
      >
        <span class="pop-name" :title="it.title || ''">{{ short(it.title) }}</span>

        <!-- 批次 4：排队位置 + 预计等待（`#3 · 约 2 分钟`）-->
        <span
          v-if="queueText(it)"
          class="pop-q"
          :class="{ head: Number(it.queue_position) === 1 }"
          :title="queueTitle(it)"
        >
          {{ queueText(it) }}
        </span>

        <!-- 失败组：↻ 重试（这条还值得再试一次） -->
        <button
          v-if="isFailed"
          class="pop-btn reload"
          :disabled="busyId === it.id"
          title="重新排队这条"
          @click.stop="onReload(it)"
        >
          ↻
        </button>

        <!-- v70：⏹ 终止（保留文件）—— 只在还有任务可停时出现 -->
        <!--
          v70h（用户 2026-11-23）：「任务栏只有一个叉号就行，点击即是清除任务」。
          以前有两个按钮（⏹ 终止 / 🗑 删除文件），用户觉得多余且语义混乱 ——
          他想要的语义只有一个：**清掉这条任务**。
          所以合成一个 ✕：点一次变 ? 二次确认，再点执行"真删除"
          （条目 + A 层原文 + 音频 + B/C 层成品 + jobs，后端 delete_item 已保证）。
        -->
        <button
          class="pop-btn del"
          :class="{ confirm: confirmId === it.id }"
          :disabled="busyId === it.id"
          :title="
            confirmId === it.id
              ? '再点一次确认清除（含原文/音频/成品，不可恢复）'
              : '清除这条任务（含原文与音频，不可恢复）'
          "
          @click.stop="onDelete(it)"
        >
          {{ confirmId === it.id ? '?' : '✕' }}
        </button>
      </div>

      <div v-if="!items.length" class="dim" style="font-size: calc(11px * var(--fs-scale, 1)); padding: 6px 2px">
        这一组暂时没有文件
      </div>
    </div>

    <button class="pop-more" @click="viewAll">查看全部 {{ items.length }} 条 →</button>
  </div>
</template>

<style scoped>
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

/*
  3 条的高度上限 = 3 × 22px + 间距。
  再多就滚动（用户要求「允许滚轮向下滑动」）。
*/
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
.pop-row.failed .pop-name {
  color: var(--danger);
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
/* 排队位置：等宽数字 + 极淡，不跟文件名抢注意力。
   队首（正在跑/下一个）用强调色，一眼能看出"谁在动"。 */
.pop-q {
  flex: none;
  font-size: calc(10px * var(--fs-scale, 1));
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  opacity: 0.85;
}
.pop-q.head {
  color: var(--accent);
  opacity: 1;
}
.pop-btn {
  flex: none;
  width: 17px;
  height: 17px;
  padding: 0;
  border-radius: var(--radius-xs);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-dim);
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1;
  cursor: pointer;
}
.pop-btn:hover:not(:disabled) {
  background: var(--bg-panel);
  border-color: var(--border-light);
  color: var(--text);
}
.pop-btn.del:hover:not(:disabled) {
  color: var(--danger);
  border-color: color-mix(in srgb, var(--danger) 45%, transparent);
}
.pop-btn.del.confirm {
  background: color-mix(in srgb, var(--danger) 22%, transparent);
  border-color: var(--danger);
  color: var(--danger);
  font-weight: 700;
}
.pop-btn.reload:hover:not(:disabled) {
  color: var(--accent);
  border-color: var(--accent-border);
}
/* v70：⏹ 终止 —— 用警示黄，与删除（红）区分：终止不毁数据，删除会毁 */
.pop-btn.stop:hover:not(:disabled) {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 45%, transparent);
}
.pop-btn:disabled {
  opacity: 0.4;
  cursor: default;
}
.pop-more {
  width: 100%;
  padding: 4px 0 2px;
  border: 0;
  border-top: 1px dashed var(--line);
  background: transparent;
  color: var(--accent);
  font-size: calc(11px * var(--fs-scale, 1));
  text-align: left;
  cursor: pointer;
}
.pop-more:hover {
  color: var(--accent-hover);
}
</style>
