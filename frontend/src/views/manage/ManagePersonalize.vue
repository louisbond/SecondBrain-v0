<script setup>
/**
 * 个性化（v45 扩展）：主题 / 密度 / 字号 / 圆角 / 动效。
 *
 * 主题实现：`html[data-theme="xxx"]` 覆盖 main.css 的 CSS 变量，
 * 不需要给每个组件写主题样式 —— 全部走 var(--xxx)。
 * 所有选择都存在 localStorage，下次启动由 main.js 先应用再挂载（防闪烁）。
 *
 * v45 新增：
 *   · 牛皮纸护眼主题（暖色纸感，长时间读写不刺眼）
 *   · 字号缩放 / 直角模式 / 关闭动效 —— 都是"看着不舒服"时最常想调的三个开关
 */
import { ref, onMounted } from 'vue'
import { inject } from 'vue'

const toast = inject('toast')

const THEMES = [
  { key: 'dark', label: '深色', desc: '桌面常驻，长时间看不刺眼' },
  { key: 'light', label: '浅色', desc: '白天/投影环境更清楚' },
  { key: 'kraft', label: '牛皮纸', desc: '暖色纸感，护眼，适合长文读写' },
  { key: 'auto', label: '跟随系统', desc: '随 Windows 的深浅模式自动切换' }
]

const DENSITIES = [
  { key: 'comfortable', label: '舒适', desc: '默认间距，适合大屏' },
  { key: 'compact', label: '紧凑', desc: '卡片留白、行高、控件高度一起收紧' }
]

const FONTS = [
  { key: 'small', label: '小', desc: '整体缩到 86%' },
  { key: 'normal', label: '标准', desc: '100%' },
  { key: 'large', label: '大', desc: '放大到 116%' },
  { key: 'xlarge', label: '特大', desc: '放大到 132%（老花镜/投影用）' }
]

const RADII = [
  { key: 'round', label: '圆角', desc: '默认，柔和' },
  { key: 'square', label: '直角', desc: '硬边界，信息密度更高' }
]

const ACCENTS = [
  { key: '', label: '默认紫', desc: '应用原本的主色' },
  { key: 'blue', label: '蓝', desc: '更冷静' },
  { key: 'green', label: '绿', desc: '偏自然' },
  { key: 'orange', label: '橙', desc: '偏暖，配牛皮纸更协调' },
  { key: 'rose', label: '玫红', desc: '更醒目' },
  { key: 'ai', label: 'AI 紫', desc: '连 AI 内容的紫一起换' }
]

const MOTIONS = [
  { key: 'on', label: '完整动效', desc: '过渡与呼吸点正常播放' },
  { key: 'reduced', label: '减弱动效', desc: '保留过渡反馈，关掉循环动画（呼吸点、进度旋转）' },
  { key: 'off', label: '关闭动效', desc: '完全静止，低性能设备或不喜欢闪动时用' }
]

const theme = ref('dark')
const density = ref('comfortable')
const font = ref('normal')
const radius = ref('round')
const motion = ref('on')
const accent = ref('')

function applyTheme(v) {
  const root = document.documentElement
  if (v === 'auto') {
    const dark = window.matchMedia('(prefers-color-scheme: dark)').matches
    root.dataset.theme = dark ? 'dark' : 'light'
  } else {
    root.dataset.theme = v
  }
}

function applyAll() {
  const root = document.documentElement
  applyTheme(theme.value)
  root.dataset.density = density.value
  root.dataset.font = font.value
  root.dataset.radius = radius.value
  root.dataset.motion = motion.value
  if (accent.value) root.dataset.accent = accent.value
  else delete root.dataset.accent
}

/**
 * 通用 setter：写 localStorage + 立即应用 + 提示。
 *
 * **不能把 ref 当参数从模板传进来**（v49 修复）：
 * `<script setup>` 的模板里 ref 会自动解包 ——
 * `@click="setOpt('font', f.key, font, ...)"` 传进来的 `font` 是
 * **字符串**（如 'normal'），不是 ref 对象。原来的 `refObj.value = value`
 * 就变成给字符串加属性 →
 * `TypeError: Cannot create property 'value' on string 'normal'`。
 * 这正是设置页点字号/边角时右下角连弹「界面出错了」的原因。
 *
 * 现在只传 key，函数内部按 key 找到对应的 ref。
 */
const OPTION_REFS = { density, font, radius, accent, motion }

function setOpt(key, value, opts, label) {
  const target = OPTION_REFS[key]
  if (!target) return
  target.value = value
  localStorage.setItem(`sb:${key}`, value)
  applyAll()
  const found = opts.find((o) => o.key === value)
  toast?.(`${label}：${found?.label || value}`, 'success')
}

function setTheme(v) {
  theme.value = v
  localStorage.setItem('sb:theme', v)
  applyAll()
  toast?.(`已切换为「${THEMES.find((t) => t.key === v)?.label}」`, 'success')
}

onMounted(() => {
  theme.value = localStorage.getItem('sb:theme') || 'dark'
  density.value = localStorage.getItem('sb:density') || 'comfortable'
  font.value = localStorage.getItem('sb:font') || 'normal'
  radius.value = localStorage.getItem('sb:radius') || 'round'
  motion.value = localStorage.getItem('sb:motion') || 'on'
  accent.value = localStorage.getItem('sb:accent') || ''
  applyAll()
})
</script>

<template>
  <div class="personalize-stack">
    <div class="card">
      <div class="card-title"><span>◐</span> 主题</div>
      <div class="opt-grid">
        <button
          v-for="t in THEMES"
          :key="t.key"
          class="opt-card"
          :class="{ active: theme === t.key }"
          @click="setTheme(t.key)"
        >
          <div class="opt-name">{{ t.label }}</div>
          <div class="opt-desc">{{ t.desc }}</div>
        </button>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>≡</span> 界面密度</div>
      <div class="opt-grid">
        <button
          v-for="d in DENSITIES"
          :key="d.key"
          class="opt-card"
          :class="{ active: density === d.key }"
          @click="setOpt('density', d.key, DENSITIES, '界面密度')"
        >
          <div class="opt-name">{{ d.label }}</div>
          <div class="opt-desc">{{ d.desc }}</div>
        </button>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>A</span> 正文字号</div>
      <div class="opt-grid">
        <button
          v-for="f in FONTS"
          :key="f.key"
          class="opt-card"
          :class="{ active: font === f.key }"
          @click="setOpt('font', f.key, FONTS, '字号')"
        >
          <div class="opt-name">{{ f.label }}</div>
          <div class="opt-desc">{{ f.desc }}</div>
        </button>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>□</span> 边角</div>
      <div class="opt-grid two">
        <button
          v-for="r in RADII"
          :key="r.key"
          class="opt-card"
          :class="{ active: radius === r.key }"
          @click="setOpt('radius', r.key, RADII, '边角')"
        >
          <div class="opt-name">{{ r.label }}</div>
          <div class="opt-desc">{{ r.desc }}</div>
        </button>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>◎</span> 强调色</div>
      <div class="opt-grid">
        <button
          v-for="a in ACCENTS"
          :key="a.key || 'default'"
          class="opt-card"
          :class="{ active: accent === a.key }"
          @click="setOpt('accent', a.key, ACCENTS, '强调色')"
        >
          <div class="opt-name">
            <span class="accent-dot" :class="a.key || 'def'"></span>
            {{ a.label }}
          </div>
          <div class="opt-desc">{{ a.desc }}</div>
        </button>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>✧</span> 动效</div>
      <div class="opt-grid two">
        <button
          v-for="m in MOTIONS"
          :key="m.key"
          class="opt-card"
          :class="{ active: motion === m.key }"
          @click="setOpt('motion', m.key, MOTIONS, '动效')"
        >
          <div class="opt-name">{{ m.label }}</div>
          <div class="opt-desc">{{ m.desc }}</div>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.personalize-stack {
  display: flex;
  flex-direction: column;
  gap: 10px; /* v49：原来 14px，六组卡片之间留白过大 */
}

/*
 * v49：卡片按固定最小宽度铺，不再强行均分整行 ——
 * 截图里「界面密度」「边角」只有两项却各占半行宽，
 * 而「主题」「字号」四项又挤在一起，视觉密度不一致。
 * auto-fill + minmax 让每个选项宽度一致，几项就占几格。
 */
.opt-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 8px;
}
.opt-grid.two {
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
}

.opt-card {
  text-align: left;
  padding: 9px 11px;
  border-radius: var(--radius);
  border: 1px solid var(--line);
  background: var(--bg-elevated);
  color: var(--text);
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}

.opt-card:hover {
  border-color: var(--accent-border);
}

.opt-card.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.accent-dot {
  display: inline-block;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  margin-right: 5px;
  vertical-align: middle;
  background: #7c6cf0;
}
.accent-dot.blue {
  background: #4f9cf9;
}
.accent-dot.green {
  background: #35c48e;
}
.accent-dot.orange {
  background: #f5a524;
}
.accent-dot.rose {
  background: #e8657f;
}
.accent-dot.ai {
  background: #7c6cf0;
}

.opt-name {
  font-size: calc(13.5px * var(--fs-scale, 1));
  font-weight: 600;
  margin-bottom: 4px;
}

.opt-desc {
  font-size: calc(11.5px * var(--fs-scale, 1));
  color: var(--text-dim);
  line-height: 1.5;
}

@media (max-width: 900px) {
  .opt-grid {
    grid-template-columns: repeat(2, 1fr);
  }
}

@media (max-width: 720px) {
  .opt-grid,
  .opt-grid.two {
    grid-template-columns: 1fr;
  }
}
</style>
