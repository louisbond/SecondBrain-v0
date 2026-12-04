<script setup>
/**
 * 配图工具栏（从 ParseSection 抽出）。
 * 数据与动作都来自 useWorkbench 注入上下文，与解析区共享同一状态。
 */
import { computed, ref } from 'vue'
import { useWorkbench } from '../../composables/useWorkbench'

const { shots, shotCaption, shotUrl, shotFile, shotBusy, onPickFile, insertShot, removeShot } =
  useWorkbench()

// 原生 <input type="file"> 的「选择文件 / 未选择文件」按钮跟整站风格不搭，
// 且不同浏览器长得不一样。隐藏真控件，用普通按钮触发，再把选中的文件名回显出来。
const fileEl = ref(null)
const fileLabel = computed(() => shotFile.value?.name || '')

function pickFile() {
  fileEl.value?.click()
}
</script>

<template>
  <!-- 配图工具栏（v35 并进同一张卡；v36 保留一行） -->
  <div class="shot-bar">
    <span class="shot-label">⊞ 配图 {{ shots.length }}</span>
    <!--
      v67：去掉了「第 [n] 段」输入框（用户要求「把配图第几段那一行删去」）。
      段落序号对用户是不可理解的概念：他看到的是一段连续正文，
      没有"第几段"的标尺，填错就插到莫名其妙的位置。
      现在统一**追加到末尾**（position = -1），插完在正文最后能看到，
      想挪位置就在编辑模式里剪切粘贴 —— 那才是他熟悉的操作。
    -->
    <input v-model="shotCaption" type="text" placeholder="图注" class="shot-in" />
    <input v-model="shotUrl" type="text" placeholder="图片地址 / 选文件" class="shot-in" />
    <input
      ref="fileEl"
      type="file"
      accept="image/*"
      class="shot-file-hidden"
      @change="onPickFile"
    />
    <button
      class="btn ghost sm shot-pick"
      :class="{ picked: !!fileLabel }"
      :title="fileLabel || '选择本地图片（也可直接粘贴图片地址）'"
      @click="pickFile"
    >
      {{ fileLabel ? `⊞ ${fileLabel}` : '⊞ 选择图片' }}
    </button>
    <button class="btn sm" :disabled="shotBusy" @click="insertShot">
      {{ shotBusy ? '插入中…' : '插入' }}
    </button>
  </div>
  <div v-if="shots.length" class="shot-chips">
    <span
      v-for="(s, i) in shots"
      :key="i"
      class="badge"
      style="cursor: pointer"
      @click="removeShot(i)"
    >
      {{ s }} ×
    </span>
  </div>
</template>

<style scoped>
.shot-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 8px;
  align-items: center;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--line);
  flex: 0 0 auto;
}
.shot-label {
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim);
  flex: 0 0 auto;
}
.shot-pos {
  margin: 0;
  flex: 0 0 auto;
  font-size: calc(12px * var(--fs-scale, 1));
}
.shot-pos input {
  width: 46px;
}
.shot-in {
  flex: 1 1 130px;
  min-width: 0;
}

/* 真控件藏起来只做触发；外观交给 .shot-pick 按钮 */
.shot-file-hidden {
  display: none;
}

.shot-pick {
  flex: 0 1 auto;
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 选到文件后给个可辨识状态（文件名回显在按钮上） */
.shot-pick.picked {
  color: var(--accent);
  border-color: var(--accent-border, var(--accent));
}
.shot-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
</style>
