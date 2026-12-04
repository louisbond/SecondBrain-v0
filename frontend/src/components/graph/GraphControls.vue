<script setup>
/**
 * 知识图谱控制面板（v68），参照 Obsidian 的 Graph View 设置。
 *
 * 用户要求：「知识图谱……要有 obsidian 的如图模块（笔记部分去掉）」，
 * 截图里那一列是：
 *   搜索文件… / 标签 / 附件 / 仅显示已创建的笔记 / 孤立文件 /
 *   颜色组 → 新建颜色组 / 外观（箭头 · 文本透明度 · 节点大小 · 连线粗细）/
 *   播放动画 / 力度
 *
 * 所以这里做同一套开关，**但去掉截图里"笔记"那个开关**（用户明确说笔记部分去掉）。
 *
 * 设计取舍：这些都是**纯前端显示参数**，不写库、不打接口。
 * 用户调完当场生效，下次进页面回到默认 —— 图谱是"看一眼"的工具，
 * 把它的 12 个滑块持久化反而是负担（真需求出现再加）。
 */

const props = defineProps({
  /** 图谱里实际存在的类型，用于决定哪些开关可用 */
  kinds: { type: Object, default: () => ({}) },
  /** 当前设置（由父组件持有，便于父组件也读） */
  modelValue: { type: Object, required: true },
  /** 库里实际存在的分区路径（颜色组「按分区上色」用） */
  partitions: { type: Array, default: () => [] }
})
const emit = defineEmits(['update:modelValue'])

/** 折叠状态（搜索框常驻，其余分组可收起）。 */
import { ref } from 'vue'

import ColorGroups from './ColorGroups.vue'

// v72b：三组默认全收起，只留搜索框常驻 —— 用户明确要简化（旧版三组展开
// 占半屏）。需要调的时候点分组标题即可，功能一个没删。
const openGroups = ref({ filter: false, color: false, appearance: false, force: false })

function toggleGroup(k) {
  openGroups.value = { ...openGroups.value, [k]: !openGroups.value[k] }
}

/** 改一个字段（统一出口，避免各处 {...modelValue} 写错）。 */
function set(key, value) {
  emit('update:modelValue', { ...props.modelValue, [key]: value })
}

/**
 * 数值显示（v70）。
 *
 * 以前直接 `modelValue.repel.toFixed(2)` —— 一旦老数据里没这个字段
 * （升级后 view 还是旧结构）就抛 TypeError 把整块面板炸掉。
 * 这里给默认值兜底，顺便按位数格式化。
 */
function fmt(value, digits, fallback) {
  const n = Number(value)
  const v = Number.isFinite(n) ? n : fallback
  return digits > 0 ? v.toFixed(digits) : String(Math.round(v))
}
/** 面板是否收起（v70k，用户要求可隐藏） */
const collapsed = ref(false)
</script>

<template>
  <div class="gctl" :class="{ 'gctl--collapsed': collapsed }">
    <!--
      v70k（用户 2026-11-23）：「如图调节区域要可以隐藏」。
      面板有十来个滑块，占掉半屏、挡住画布。加一个折叠开关，
      收起后只剩右边这一个小把手，想看再点开。
    -->
    <button
      class="gctl-fold"
      :title="collapsed ? '展开调节面板' : '收起调节面板'"
      @click="collapsed = !collapsed"
    >
      {{ collapsed ? '‹' : '›' }}
    </button>

    <div v-show="!collapsed" class="gctl-body">
      <!-- ① 过滤节点：按名字过滤图谱节点（不是全库搜索，只影响这张图） -->
      <div class="gctl-search">
        <span class="gctl-ico">⌕</span>
        <input
          :value="modelValue.q"
          type="text"
          placeholder="过滤图谱节点…"
          @input="set('q', $event.target.value)"
        />
      </div>

      <!-- ② 显示开关 -->
      <div class="gctl-sec">
        <button class="gctl-h" @click="toggleGroup('filter')">
          <span class="gctl-caret">{{ openGroups.filter ? '▾' : '▸' }}</span> 筛选
        </button>
        <div v-if="openGroups.filter" class="gctl-body">
          <label class="gctl-row">
            <span>标签</span>
            <input
              type="checkbox"
              :checked="modelValue.showTags"
              @change="set('showTags', $event.target.checked)"
            />
          </label>
          <label class="gctl-row">
            <span>附件</span>
            <input
              type="checkbox"
              :checked="modelValue.showAttachments"
              @change="set('showAttachments', $event.target.checked)"
            />
          </label>
          <label class="gctl-row">
            <span>孤立文件</span>
            <input
              type="checkbox"
              :checked="modelValue.showOrphans"
              @change="set('showOrphans', $event.target.checked)"
            />
          </label>
        </div>
      </div>

      <!-- ③ 颜色组（v69d，仿 Obsidian 的 Groups） -->
      <div class="gctl-sec">
        <button class="gctl-h" @click="toggleGroup('color')">
          <span class="gctl-caret">{{ openGroups.color ? '▾' : '▸' }}</span> 颜色组
        </button>
        <div v-if="openGroups.color" class="gctl-body">
          <ColorGroups
            :model-value="modelValue"
            :partitions="partitions"
            @update:model-value="emit('update:modelValue', $event)"
          />
        </div>
      </div>

      <!-- ④ 外观 -->
      <div class="gctl-sec">
        <button class="gctl-h" @click="toggleGroup('appearance')">
          <span class="gctl-caret">{{ openGroups.appearance ? '▾' : '▸' }}</span> 外观
        </button>
        <div v-if="openGroups.appearance" class="gctl-body">
          <label class="gctl-row">
            <span>箭头</span>
            <input
              type="checkbox"
              :checked="modelValue.arrows"
              @change="set('arrows', $event.target.checked)"
            />
          </label>

          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>文本透明度</span><b>{{ fmt(modelValue.textOpacity, 2, 0.85) }}</b>
            </div>
            <input
              type="range"
              min="0"
              max="1"
              step="0.05"
              :value="modelValue.textOpacity"
              @input="set('textOpacity', Number($event.target.value))"
            />
          </div>

          <!--
          v71g（用户 2026-11-28）：「可以再加一项【文本大小】」。
          放在「节点大小」**之前** —— 先调字再看点，符合"先读内容后看结构"
          的习惯；而且两个滑块挨着，调比例时视线不用来回跳。
        -->
          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>文本大小</span><b>{{ fmt(modelValue.labelScale, 2, 1) }}</b>
            </div>
            <input
              type="range"
              min="0.6"
              max="2"
              step="0.05"
              :value="modelValue.labelScale ?? 1"
              @input="set('labelScale', Number($event.target.value))"
            />
          </div>

          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>节点大小</span><b>{{ fmt(modelValue.nodeScale, 2, 1) }}</b>
            </div>
            <input
              type="range"
              min="0.4"
              max="2.2"
              step="0.05"
              :value="modelValue.nodeScale"
              @input="set('nodeScale', Number($event.target.value))"
            />
          </div>

          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>连线粗细</span><b>{{ fmt(modelValue.linkWidth, 2, 1) }}</b>
            </div>
            <input
              type="range"
              min="0.3"
              max="3"
              step="0.1"
              :value="modelValue.linkWidth"
              @input="set('linkWidth', Number($event.target.value))"
            />
          </div>
        </div>
      </div>

      <!-- ④ 力度（力导向参数）-->
      <!--
      v70（用户 2026-11-22「照着这个改」，参考图是 Obsidian 的力度面板）：
      原来只有「斥力 / 连线长度」两项，且**两个滑块都是假的** ——
      值只写进 view 对象，没传进 stepSimulation（见 forceSim.js 的说明）。
      现在补齐四项，数值口径与参考图一致：
        图谱向心力 0.52 / 节点间的排斥力 10.00 / 相连节点间的吸引力 1.00 / 连线长度 250
    -->
      <div class="gctl-sec">
        <button class="gctl-h" @click="toggleGroup('force')">
          <span class="gctl-caret">{{ openGroups.force ? '▾' : '▸' }}</span> 力度
        </button>
        <div v-if="openGroups.force" class="gctl-body">
          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>图谱向心力</span><b>{{ fmt(modelValue.centerForce, 2, 0.52) }}</b>
            </div>
            <input
              type="range"
              min="0"
              max="1"
              step="0.01"
              :value="modelValue.centerForce"
              title="越大，整张图越往中心收"
              @input="set('centerForce', Number($event.target.value))"
            />
          </div>

          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>节点间的排斥力</span><b>{{ fmt(modelValue.repelForce, 2, 10) }}</b>
            </div>
            <input
              type="range"
              min="0"
              max="20"
              step="0.1"
              :value="modelValue.repelForce"
              title="越大，节点之间推得越开"
              @input="set('repelForce', Number($event.target.value))"
            />
          </div>

          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>相连节点间的吸引力</span><b>{{ fmt(modelValue.linkForce, 2, 1) }}</b>
            </div>
            <input
              type="range"
              min="0"
              max="3"
              step="0.05"
              :value="modelValue.linkForce"
              title="越大，有连线的节点拉得越近"
              @input="set('linkForce', Number($event.target.value))"
            />
          </div>

          <div class="gctl-slider">
            <div class="gctl-slider-h">
              <span>连线长度</span><b>{{ fmt(modelValue.linkDistance, 0, 250) }}</b>
            </div>
            <input
              type="range"
              min="50"
              max="600"
              step="10"
              :value="modelValue.linkDistance"
              title="相连节点的目标间距"
              @input="set('linkDistance', Number($event.target.value))"
            />
          </div>
        </div>
      </div>

      <button class="gctl-play" @click="set('playToken', (modelValue.playToken || 0) + 1)">
        ▶ 播放动画
      </button>
    </div>
  </div>
</template>

<style scoped>
.gctl {
  width: 100%;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text);
  position: relative;
}

/* v70k：折叠把手 —— 收起后只留这一个小按钮，不挡画布 */
.gctl-fold {
  position: absolute;
  top: -4px;
  right: -2px;
  z-index: 2;
  width: 20px;
  height: 20px;
  padding: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm, 6px);
  border: 1px solid var(--border);
  background: var(--bg-elevated, var(--bg-input));
  color: var(--text-dim, var(--text));
  font-size: calc(13px * var(--fs-scale, 1));
  line-height: 1;
  cursor: pointer;
  transition:
    border-color 0.15s,
    color 0.15s;
}
.gctl-fold:hover {
  border-color: var(--accent);
  color: var(--accent);
}

/* 收起态：宽度收成把手的宽度，让旁边的画布拿到空间 */
.gctl--collapsed {
  width: 22px;
  min-height: 20px;
}

.gctl-search {
  display: flex;
  align-items: center;
  gap: 6px;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: var(--radius-md, 8px);
  padding: 5px 8px;
  margin-bottom: 8px;
}
.gctl-search input {
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: calc(12px * var(--fs-scale, 1));
  outline: none;
}
.gctl-ico {
  color: var(--text-dim);
  font-size: calc(13px * var(--fs-scale, 1));
}

.gctl-sec {
  border-top: 1px solid var(--border);
  padding: 4px 0;
}
.gctl-h {
  display: flex;
  align-items: center;
  gap: 5px;
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: calc(12px * var(--fs-scale, 1));
  font-weight: 600;
  padding: 5px 2px;
  cursor: pointer;
  text-align: left;
}
.gctl-caret {
  color: var(--text-dim);
  font-size: calc(10px * var(--fs-scale, 1));
  width: 9px;
}
.gctl-body {
  padding: 2px 2px 6px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.gctl-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim);
}
.gctl-row input[type='checkbox'] {
  appearance: none;
  width: 30px;
  height: 17px;
  border-radius: 999px;
  background: var(--bg-input);
  border: 1px solid var(--border);
  position: relative;
  cursor: pointer;
  flex: none;
  transition: background 0.18s ease;
}
.gctl-row input[type='checkbox']::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: var(--text-dim);
  transition:
    transform 0.18s ease,
    background 0.18s ease;
}
.gctl-row input[type='checkbox']:checked {
  background: var(--accent);
  border-color: var(--accent);
}
.gctl-row input[type='checkbox']:checked::after {
  transform: translateX(13px);
  background: #fff;
}

.gctl-slider-h {
  display: flex;
  justify-content: space-between;
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  margin-bottom: 3px;
}
.gctl-slider-h b {
  color: var(--text);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.gctl-slider input[type='range'] {
  width: 100%;
  accent-color: var(--accent);
  cursor: pointer;
}

.gctl-play {
  width: 100%;
  margin-top: 6px;
  border: 1px solid var(--border);
  background: var(--bg-input);
  color: var(--text);
  font: inherit;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 6px 0;
  border-radius: var(--radius-md, 8px);
  cursor: pointer;
}
.gctl-play:hover {
  border-color: var(--accent);
  color: var(--accent);
}
</style>
