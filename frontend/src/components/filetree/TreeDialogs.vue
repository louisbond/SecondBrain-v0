<script setup>
/**
 * 文件树的三个弹窗（v67 从 FileTreeFourLayers 抽出）。
 *
 * 抽出的原因：四层树组件一次装进「编辑 / 删除确认 / 移动确认」三个弹窗后
 * 到了 601 行，超过仓库 500 行棘轮上限。
 *
 * 三件事的共同点：**都必须先让用户看清影响范围，再动手**。
 *   · 编辑：改标题会连带改文件名（后端 update 里处理），这里只负责改内容
 *   · 删除：列出"有 N 篇笔记引用了它"，删完这些 [[链接]] 会失效
 *   · 移动：说明"会自动更新引用它的相对位置"（后端 move 里处理）
 *
 * 全部是受控组件：状态由父组件持有，这里只渲染 + 发事件。
 */

import { computed } from 'vue'

const props = defineProps({
  /** 编辑弹窗：{ open, path, title, body, loading, saving } */
  editor: { type: Object, required: true },
  /** 删除弹窗：{ open, path, refs, loading, busy } */
  del: { type: Object, required: true },
  /** 移动弹窗：{ open, path, toDir, refs, loading, busy } */
  move: { type: Object, required: true },
  /** 可选的目标目录 [{ label, value }] */
  dirOptions: { type: Array, default: () => [] },
  /**
   * v68：禁用「编辑」弹窗。
   * 用户要求整合区的知识库"去掉小窗口"——双击文件改为进居中阅读页，
   * 这里就只剩删除/移动两个确认框。
   */
  editorDisabled: { type: Boolean, default: false }
})

const emit = defineEmits([
  'update:editor',
  'update:del',
  'update:move',
  'save-editor',
  'do-delete',
  'do-move'
])

/** 库内相对路径（去掉到四层目录前的所有前缀）。绝对路径太长会把标题挤变形。 */
const shortPath = computed(() => {
  const raw = String(props.editor.path || '')
  // 匹配第一层已知目录，从这里开始截
  const m = raw.match(/(0[123]_[^/]+\/.*|_reports\/.*|99_Archive\/.*)$/)
  return m ? m[1] : raw
})

/** 关闭某个弹窗（统一走这里，避免各处重复写 open = false）。 */
function close(which) {
  emit(`update:${which}`, { ...(which === 'editor' ? {} : {}), open: false })
}
</script>

<template>
  <!-- ===== 编辑弹窗 ===== -->
  <div v-if="!editorDisabled && editor.open" class="ft4-mask" @click.self="close('editor')">
    <div class="ft4-modal">
      <div class="ft4-mhead">
        <span class="ft4-mtitle">✎ 编辑</span>
        <!--
          v68：这里以前直接显示 `notesApi.get` 返回的 note_path，
          而它有时是**绝对路径**（`D:/.../ChaoNaoKu/01_Inbox/xxx.md`），
          长到把「编辑」二字挤成两行（用户截图里就是「编」在上「辑」在下）。
          现在：① 只显示库内相对路径（去掉库根前缀）；
                ② 强制 nowrap + 省略号，绝不换行。
        -->
        <span class="dim mono ft4-mpath" :title="editor.path">{{ shortPath }}</span>
        <span class="spacer" style="flex: 1"></span>
        <button class="btn ghost sm" @click="close('editor')">取消</button>
        <button
          class="btn primary sm"
          :disabled="editor.saving || editor.loading"
          @click="emit('save-editor')"
        >
          {{ editor.saving ? '保存中…' : '保存' }}
        </button>
      </div>
      <div v-if="editor.loading" class="ft4-mloading">正在打开…</div>
      <div v-else class="ft4-mbody">
        <input
          :value="editor.title"
          class="ft4-title"
          placeholder="标题"
          @input="emit('update:editor', { ...editor, title: $event.target.value })"
        />
        <textarea
          :value="editor.body"
          class="ft4-text"
          spellcheck="false"
          @input="emit('update:editor', { ...editor, body: $event.target.value })"
        ></textarea>
      </div>
    </div>
  </div>

  <!-- ===== 删除确认（含引用清单）===== -->
  <div v-if="del.open" class="ft4-mask" @click.self="close('del')">
    <div class="ft4-modal narrow">
      <div class="ft4-mhead">
        <span style="color: var(--danger)">✕ 删除确认</span>
      </div>
      <div class="ft4-mbody">
        <p class="ft4-warn">
          确定删除 <b>{{ del.path }}</b> 吗？文件会从知识库中移除，<b>不可恢复</b>。
        </p>
        <div v-if="del.loading" class="dim">正在查引用关系…</div>
        <template v-else-if="del.refs.length">
          <p class="ft4-warn">
            有 <b>{{ del.refs.length }}</b> 篇笔记引用了它，删除后这些
            <code>[[链接]]</code> 会变成失效链接：
          </p>
          <ul class="ft4-refs">
            <li v-for="r in del.refs" :key="r.note_path">
              {{ r.title || r.note_path }}
              <span class="dim">· {{ r.level === 'processed' ? 'B 层' : 'C 层' }}</span>
            </li>
          </ul>
        </template>
        <p v-else class="dim">没有其它笔记引用它，可以放心删。</p>
      </div>
      <div class="ft4-mfoot">
        <button class="btn ghost sm" @click="close('del')">取消</button>
        <button class="btn danger sm" :disabled="del.busy" @click="emit('do-delete')">
          {{ del.busy ? '删除中…' : '确认删除' }}
        </button>
      </div>
    </div>
  </div>

  <!-- ===== 移动确认 ===== -->
  <div v-if="move.open" class="ft4-mask" @click.self="close('move')">
    <div class="ft4-modal narrow">
      <div class="ft4-mhead"><span>⇄ 移动到</span></div>
      <div class="ft4-mbody">
        <p class="ft4-warn">
          把 <b>{{ move.path }}</b> 移到：
        </p>
        <select
          :value="move.toDir"
          class="ft4-select"
          @change="emit('update:move', { ...move, toDir: $event.target.value })"
        >
          <option v-for="o in dirOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
        </select>
        <template v-if="move.refs.length">
          <p class="ft4-warn" style="margin-top: 10px">
            有 <b>{{ move.refs.length }}</b> 篇笔记引用了它。移动会更新
            <code>[[链接]]</code> 的常见形态；别名、锚点与跨层引用正在完善中，
            移动后请抽查反链面板。
          </p>
        </template>
      </div>
      <div class="ft4-mfoot">
        <button class="btn ghost sm" @click="close('move')">取消</button>
        <button class="btn primary sm" :disabled="move.busy" @click="emit('do-move')">
          {{ move.busy ? '移动中…' : '确认移动' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ft4-mask {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.55);
  display: grid;
  place-items: center;
  z-index: 950;
  padding: 24px;
}
.ft4-modal {
  width: min(820px, 100%);
  /*
   * v68：从 `max-height: 80vh` 改成**固定高度**。
   * 只给 max-height 时，弹窗高度由内容决定：loading → 有内容 → 用户滚动，
   * 每次内容变化高度都会跳一下，视觉上就是"窗口闪烁"（用户反馈）。
   * 固定 78vh 后三种状态（加载中 / 正常 / 出错）尺寸完全一致。
   */
  height: min(78vh, 760px);
  max-height: 78vh;
  display: flex;
  flex-direction: column;
  background: var(--bg-elevated);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg, 12px);
  overflow: hidden;
}
.ft4-modal.narrow {
  width: min(520px, 100%);
  /* 确认类弹窗内容少，固定中等高度即可；同样避免"按内容伸缩"的跳动 */
  height: auto;
  max-height: 62vh;
}
/* v68：标题与路径都不许被长路径挤压（截图里「编辑」被挤成两行） */
.ft4-mtitle {
  flex: none;
  white-space: nowrap;
}
.ft4-mpath {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ft4-mhead {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--border);
  font-size: calc(13px * var(--fs-scale, 1));
  font-weight: 600;
  flex: none;
}
.ft4-mbody {
  padding: 12px 14px;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ft4-mloading {
  padding: 32px;
  text-align: center;
  color: var(--text-dim);
  font-size: calc(12.5px * var(--fs-scale, 1));
}
.ft4-mfoot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 10px 14px;
  border-top: 1px solid var(--border);
  flex: none;
}
.ft4-title {
  width: 100%;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm, 6px);
  padding: 7px 9px;
  color: inherit;
  font: inherit;
  font-size: calc(13px * var(--fs-scale, 1));
  font-weight: 600;
}
.ft4-text {
  width: 100%;
  flex: 1;
  min-height: 320px;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm, 6px);
  padding: 9px;
  color: inherit;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: calc(12.5px * var(--fs-scale, 1));
  line-height: 1.75;
  resize: vertical;
}
.ft4-warn {
  font-size: calc(12.5px * var(--fs-scale, 1));
  line-height: 1.75;
  margin: 0;
}
.ft4-refs {
  margin: 0;
  padding-left: 18px;
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.8;
  max-height: 180px;
  overflow-y: auto;
}
.ft4-select {
  width: 100%;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm, 6px);
  padding: 7px 9px;
  color: inherit;
  font: inherit;
  font-size: calc(12.5px * var(--fs-scale, 1));
}
</style>
