<script setup>
/**
 * 原创区 · 空模板条（v46 抽出）。
 *
 * 从 `OriginalView.vue` 拆出来的原因：主文件加完模板增删后到 626 行，
 * 超过前端 500 行单文件硬上限。这里只负责「一排模板按钮 + 加号 + 叉号」，
 * 套用逻辑仍留在主文件（它要改标题、标签、分区，属于页面状态）。
 *
 * 用户要求：「空模板右边还要有个加号实现添加模板的功能，
 * 列表中的各模板名右边要有叉号实现删除模板的功能。」
 */
import { computed, inject, ref } from 'vue'
import { askConfirm } from '../../composables/useConfirm'
import { noteTemplatesApi } from '../../api/taxonomy'
import SettingsDrawer from '../../components/SettingsDrawer.vue'
import ManageNoteTemplates from '../manage/ManageNoteTemplates.vue'

const props = defineProps({
  templates: { type: Array, default: () => [] },
  /** 当前套用的模板 id */
  active: { type: [String, Number], default: '' }
})
const emit = defineEmits(['pick', 'changed'])

const toast = inject('toast', null)

const menuOpen = ref(false)
const activeName = computed(
  () => props.templates.find((t) => t.id === props.active)?.name || '选模板'
)
const adding = ref(false)
// v46 自检：模板正文的编辑界面原来只在无路由的设置页上，实际改不了正文。
// 这里补一个「管理」入口（增删已在本组件内完成）。
const managing = ref(false)
const name = ref('')
const busy = ref(false)

/** 只有真正落库的模板能删（`blank` 是兜底项，不是数据库记录）。 */
function deletable(tpl) {
  return typeof tpl.id === 'number'
}

async function remove(tpl) {
  if (!deletable(tpl) || busy.value) return
  if (
    !(await askConfirm({
      title: '删除模板',
      lines: String(`删除模板「${tpl.name}」？`).split('\n'),
      danger: true
    }))
  )
    return
  busy.value = true
  try {
    await noteTemplatesApi.remove(tpl.id)
    toast?.(`模板「${tpl.name}」已删除`, 'success')
    emit('changed')
  } catch (e) {
    toast?.('删除失败：' + (e.message || e), 'error')
  } finally {
    busy.value = false
  }
}

async function create() {
  const n = name.value.trim()
  if (!n || busy.value) return
  busy.value = true
  try {
    await noteTemplatesApi.create({ name: n, body: '', description: '' })
    name.value = ''
    adding.value = false
    toast?.(`模板「${n}」已添加`, 'success')
    emit('changed')
  } catch (e) {
    toast?.('添加失败：' + (e.message || e), 'error')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="tpl-row">
    <span class="dim tpl-lead">空模板：</span>

    <!-- v72b：默认只显示当前模板；「换模板」展开全部，避免十几个按钮铺满一行 -->
    <template v-if="menuOpen">
      <div v-for="tpl in templates" :key="tpl.id" class="tpl-item">
        <button
          class="btn ghost sm"
          :class="{ primary: active === tpl.id }"
          @click="emit('pick', tpl)"
        >
          {{ tpl.name }}
        </button>
        <button
          v-if="deletable(tpl)"
          class="tpl-del"
          title="删除这个模板"
          @click.stop="remove(tpl)"
        >
          ✕
        </button>
      </div>
      <button class="btn ghost sm tpl-add" title="添加模板" @click="adding = !adding">＋</button>
      <button class="btn ghost sm" title="管理模板：改名字与正文骨架" @click="managing = true">
        管理
      </button>
      <button class="btn ghost sm" title="收起模板列表" @click="menuOpen = false">▴ 收起</button>
    </template>
    <template v-else>
      <button class="btn ghost sm" title="展开全部模板" @click="menuOpen = true">
        {{ activeName }} ▾ 换模板
      </button>
    </template>

    <!--
      v71g（用户 2026-11-28）：「稿件入库放管理一行，靠右」。
      这个插槽放在「管理」之后、由调用方塞库存动作进来（原创区放"稿件入库"）。
      `margin-left:auto` 把它推到整行最右，与「管理」同排但分开对齐。
    -->
    <div class="tpl-right-slot">
      <slot name="right" />
    </div>

    <SettingsDrawer v-model:open="managing" title="创作模板管理" width="760px">
      <ManageNoteTemplates />
    </SettingsDrawer>

    <div v-if="adding" class="tpl-new">
      <input
        v-model="name"
        class="tpl-new-input"
        placeholder="新模板名称"
        @keydown.enter="create"
        @keydown.esc="adding = false"
      />
      <button class="btn sm" :disabled="busy" @click="create">添加</button>
      <button class="btn ghost sm" @click="adding = false">取消</button>
    </div>
  </div>
</template>

<style scoped>
.tpl-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.tpl-lead {
  font-size: calc(11.5px * var(--fs-scale, 1));
}
.tpl-item {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}
.tpl-del {
  width: 18px;
  height: 18px;
  padding: 0;
  border: none;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-dim);
  font-size: calc(10px * var(--fs-scale, 1));
  line-height: 1;
  cursor: pointer;
  opacity: 0.55;
}
.tpl-item:hover .tpl-del {
  opacity: 1;
}
.tpl-del:hover {
  background: color-mix(in srgb, var(--danger) 18%, transparent);
  color: var(--danger);
}
.tpl-add {
  min-width: 30px;
  font-size: calc(14px * var(--fs-scale, 1));
  line-height: 1;
}
.tpl-new {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1 1 100%;
  margin-top: 4px;
}
.tpl-new-input {
  flex: 1;
  min-width: 120px;
  height: 26px;
  padding: 0 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  font-size: calc(11.5px * var(--fs-scale, 1));
}

/* v71g：模板行最右侧的自有动作（原创区的「稿件入库」）。
   margin-left:auto 把它推到行尾；gap 由父级 .tpl-row 控制。 */
.tpl-right-slot {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
</style>
