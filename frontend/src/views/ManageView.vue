<script setup>
/**
 * 设置（v37 管理区 + 设置合并；v41 拆成页签子组件）。
 *
 * 拆分前 952 行：6 个页签的状态、接口调用、模板全挤在一个 setup 里，
 * 而且 `<style>` 里整段样式被重复贴了两遍。
 *
 * 现在这里只做三件事：画页签、切页签、缓存页签。
 * 每个页签是 `views/manage/` 下的自治组件：自己持有状态、自己拉数据。
 *
 * 为什么用 KeepAlive：
 *   · 原来父组件一次性拉 7 个接口，切 tab 不重新加载 → 编辑草稿不丢。
 *     KeepAlive 复刻了这个行为，还让首屏只拉当前 tab 的数据。
 *   · 不加 onActivated 刷新：刷新会清掉正在编辑的模板草稿。
 *     settings 的 watch(refreshSignal) 会在外部刷新信号到来时更新。
 */
import { computed, ref } from 'vue'
import ManageGeneral from './manage/ManageGeneral.vue'
import ManagePersonalize from './manage/ManagePersonalize.vue'
import ManageComponents from './manage/ManageComponents.vue'

/*
  v0.12（2026-11-18 用户要求「去掉提示词模板，里面的东西放到常规设置」）：
  「提示词模板」不再是独立页签 —— 整块并入「常规设置」。
  组件 ManagePrompts.vue 一行没改，只是挂载位置变了。
*/
const tabs = [
  { key: 'personalize', label: '个性化' },
  { key: 'components', label: '组件' },
  { key: 'ops', label: '常规设置' }
]

const panels = {
  personalize: ManagePersonalize,
  components: ManageComponents,
  ops: ManageGeneral
}

const section = ref('ops')
const activePanel = computed(() => panels[section.value])
</script>

<template>
  <div class="manage-page">
    <div class="row" style="margin-bottom: 14px; flex: 0 0 auto">
      <div class="tabs">
        <button
          v-for="t in tabs"
          :key="t.key"
          class="tab"
          :class="{ active: section === t.key }"
          @click="section = t.key"
        >
          {{ t.label }}
        </button>
      </div>
      <div class="spacer" style="flex: 1"></div>
    </div>

    <div class="manage-body">
      <KeepAlive>
        <component :is="activePanel" />
      </KeepAlive>
    </div>
  </div>
</template>

<style scoped>
.tabs {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.manage-page {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

/* 页签内容区吃掉剩余高度；子组件根节点 .manage-section 自带 flex:1 + 内部滚动 */
.manage-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
</style>
