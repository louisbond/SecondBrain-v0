<script setup>
/**
 * 搜索结果列表（v68 从 HomeView 抽出）。
 *
 * 抽出的原因：HomeView 加完「智能检索」与「图谱控制面板」后到 530 行，
 * 超了前端 500 行棘轮。这个列表是纯展示（标题 + 摘要 + 删除按钮），
 * 与页面状态无关，抽出来正好。
 *
 * 同时兼容三种结果的形态：
 *   · 关键词搜索：`snippet` 是命中片段
 *   · 智能检索：`snippet` 是「命中词附近的摘录」，另外带 `hits`（命中了哪些词）
 *     —— 命中词高亮出来，用户才知道"为什么这条会被召回"。
 *   · v70av 普通搜索接向量后：多带 `rank_reason`（"语义相近"、"标题命中"…）
 *     和 `engine`。**语义召回的条目必须标出来**，否则用户会疑惑
 *     「我搜的词它正文里根本没有，为什么排第一」。
 */
import { computed } from 'vue'
import { useCapabilities } from '../../composables/useCapabilities'
defineProps({
  results: { type: Array, default: () => [] },
  /** 是否智能检索模式（决定是否显示命中词） */
  smart: { type: Boolean, default: false },
  /**
   * 是否"已经搜过一次了"（v70ab）。
   *
   * 用户 2026-11-25：搜了一个词，结果 0 条，**页面上一点反应都没有** ——
   * 分不清"没搜到"和"搜索没执行"。这里用 searched 区分：
   *   · 还没搜过 → 不显示任何空态（别一进页面就说"没找到"）
   *   · 搜过了但 0 条 → 明确说「没有找到」
   */
  searched: { type: Boolean, default: false },
  /** 本次搜索用的词（空态里回显，让用户知道搜的是什么） */
  keyword: { type: String, default: '' }
})
const emit = defineEmits(['open', 'remove'])

// 批次 8：语义检索降级时，空态要说明"只按关键词匹配" ——
// 否则用户会以为「我明明有这个内容，怎么搜不到」，却不知道向量这次没参与。
const { caps } = useCapabilities()
const vectorDown = computed(() => caps.value?.embedding?.available === false)
const vectorReason = computed(() => String(caps.value?.embedding?.reason || ''))

/**
 * 这条是不是靠语义（而不是字面）被找出来的。
 *
 * `engine === 'vector'` = 关键词一条都没有，纯语义命中。
 * 这种条目**摘要里不会有高亮**（因为查询词根本不在正文里），
 * 不标注的话用户看着像"随便给的结果"。
 */
function semanticOnly(r) {
  return r?.engine === 'vector'
}
</script>

<template>
  <!-- v70ab：搜过了但 0 条 → 必须给一句话，否则用户以为"点了没反应" -->
  <div v-if="searched && !results.length" class="sr sr-empty">
    <span class="dim">没有找到匹配的内容</span>
    <span v-if="keyword" class="dim">—— 关键词「{{ keyword }}」</span>
    <span class="dim sr-tip">试试更短的词，或换个说法；也可以在下方文件树里按目录找。</span>
    <!-- 批次 8：搜不到时最容易被误会成"功能坏了"。语义检索降级要说明白，
         否则用户不知道这次只走了关键词匹配。 -->
    <span v-if="vectorDown" class="dim sr-tip sr-warn">
      语义检索当前不可用（{{ vectorReason }}），这次只按关键词匹配。
    </span>
  </div>
  <div v-else-if="results.length" class="sr">
    <div v-for="r in results" :key="r.note_path" class="sr-row" @click="emit('open', r.note_path)">
      <div class="sr-grow">
        <div class="sr-title">
          <span v-if="semanticOnly(r)" class="sr-sem" title="关键词没命中，这条是按语义找到的"
            >语义</span
          >
          {{ r.title || r.note_path }}
        </div>
        <div class="sr-sub">{{ r.snippet || '（无预览）' }}</div>
        <div v-if="smart && r.hits && r.hits.length" class="sr-hits">
          <span class="dim">命中：</span>
          <span v-for="h in r.hits" :key="h" class="sr-hit">{{ h }}</span>
          <span v-if="r.score" class="dim">· 相关度 {{ r.score }}</span>
        </div>
        <!-- v70av：普通搜索也走向量了。不智能检索模式时给一行"为什么召回"，
             否则用户看到"搜的词正文里没有却排第一"会以为搜坏了。 -->
        <div v-else-if="!smart && (r.rank_reason || semanticOnly(r))" class="sr-hits">
          <span class="dim">{{ r.rank_reason || '语义相近' }}</span>
          <span v-if="r.score != null" class="dim">· 相关度 {{ r.score }}</span>
        </div>
      </div>
      <button class="sr-del" title="删除这篇笔记" @click.stop="emit('remove', r)">✕</button>
    </div>
  </div>
</template>

<style scoped>
.sr-empty {
  flex-direction: column;
  gap: 3px;
  padding: 10px 2px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
}
.sr-tip {
  opacity: 0.75;
}
/* 降级说明用告警色但保持小字：既要说清楚，又不能压过"没有找到"本身 */
.sr-warn {
  color: var(--warn);
  opacity: 0.9;
}
.sr {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 6px;
}
.sr-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 8px;
  border-radius: var(--radius-sm, 6px);
  cursor: pointer;
}
.sr-row:hover {
  background: var(--bg-input);
}
.sr-grow {
  flex: 1;
  min-width: 0;
}
.sr-title {
  font-size: calc(12.5px * var(--fs-scale, 1));
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* v70av：语义召回的标记。用虚线框 + 主题色，与智能检索的命中词标签同风格
   （同类信息同一种视觉，用户不用记两套语义）。 */
.sr-sem {
  display: inline-block;
  margin-right: 5px;
  font-size: calc(10px * var(--fs-scale, 1));
  font-weight: 500;
  padding: 0 4px;
  border-radius: 999px;
  border: 1px dashed var(--accent);
  color: var(--accent);
  vertical-align: 1px;
}
.sr-sub {
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
  color: var(--text-dim);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.sr-hits {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  margin-top: 3px;
  font-size: calc(10.5px * var(--fs-scale, 1));
}
.sr-hit {
  border: 1px dashed var(--accent);
  color: var(--accent);
  border-radius: 999px;
  padding: 0 6px;
}
.sr-del {
  flex: none;
  border: 0;
  background: transparent;
  color: var(--danger);
  opacity: 0.55;
  cursor: pointer;
  font-size: calc(12px * var(--fs-scale, 1));
  padding: 2px 4px;
}
.sr-row:hover .sr-del {
  opacity: 1;
}
</style>
