<script setup>
/**
 * 「启用 NVIDIA GPU 加速」勾选框（v70）。
 *
 * 用户要求：「【保留音频】右边再加个【启用 NVIDIA GPU 加速】（不破坏现有布局），
 * 实现加速功能」。
 *
 * ── 为什么单独成组件 ──
 * 它要自己拉一次"这台机器到底有没有 NVIDIA GPU"，还要处理
 * "勾了但 CUDA 起不来 → 降级 CPU"的提示。这些逻辑塞进 CollectSection
 * 会把那个文件顶破 500 行棘轮（`frontend/tests/frontend_structure_test.py`）。
 *
 * ── 关键语义：勾选 ≠ 生效 ──
 * CUDA 能不能用要看驱动 / cuDNN / 显存，只有真正构造 WhisperModel 才知道。
 * 所以：
 *   · 没有可用 GPU → 勾选框禁用 + 明确提示（不让用户白勾）
 *   · 勾了但初始化失败 → 后端返回 active=cpu + error，这里显示黄字
 * 绝不静默假装在加速 —— 用户最恨的就是"开了没感觉，还以为是心理作用"。
 */
import { computed, inject, onMounted, ref } from 'vue'
import { asrGpuApi } from '../../api/settingsExtra'

const toast = inject('toast', () => {})

const enabled = ref(false)
const available = ref(false)
const active = ref('cpu')
const gpuError = ref('')
const busy = ref(false)
const loaded = ref(false)

/** 勾了但实际没跑在 GPU 上 —— 这种情况必须显式提示。 */
const degraded = computed(() => enabled.value && active.value !== 'cuda')

async function load() {
  try {
    const d = await asrGpuApi.get()
    enabled.value = Boolean(d.enabled)
    available.value = Boolean(d.available)
    active.value = String(d.active || 'cpu')
    gpuError.value = String(d.gpu_error || '')
  } catch {
    /* 拉不到就按"不可用"显示，不拦用户操作 */
    available.value = false
  } finally {
    loaded.value = true
  }
}

async function toggle() {
  if (busy.value) return
  const next = !enabled.value
  // 没有 GPU 时前端已经禁用了，这里再兜一道（防止键盘/脚本触发）
  if (next && !available.value) {
    toast('这台机器没有检测到可用的 NVIDIA GPU', 'warn')
    return
  }
  busy.value = true
  try {
    const d = await asrGpuApi.set(next)
    enabled.value = Boolean(d.enabled)
    active.value = String(d.active || 'cpu')
    gpuError.value = String(d.gpu_error || '')
    if (next && d.active !== 'cuda') {
      toast(
        '已勾选，但 CUDA 起不来，实际仍用 CPU' + (d.gpu_error ? `（${d.gpu_error}）` : ''),
        'warn',
        9000
      )
    } else {
      toast(next ? 'GPU 加速已开启，下一次转写生效' : '已切回 CPU 转写', 'success')
    }
  } catch (e) {
    toast('切换失败：' + (e.message || e), 'error')
  } finally {
    busy.value = false
  }
}

onMounted(load)

defineExpose({ load })
</script>

<template>
  <label
    class="gpu-toggle"
    :class="{ disabled: loaded && !available, degraded }"
    :title="
      !loaded
        ? '正在检测 GPU…'
        : !available
          ? '没有检测到可用的 NVIDIA GPU（需要 nvidia-smi 可用 / 装了 CUDA 版 ctranslate2）'
          : degraded
            ? `已勾选但 CUDA 初始化失败，实际用 CPU${gpuError ? '：' + gpuError : ''}`
            : '用 GPU 跑语音转写（需要 NVIDIA 显卡 + CUDA；不可用时自动用 CPU）'
    "
  >
    <input
      type="checkbox"
      :checked="enabled"
      :disabled="busy || (loaded && !available)"
      @change="toggle"
    />
    <span class="gpu-label">启用 NVIDIA GPU 加速</span>
    <!-- 状态点：绿=真的在 GPU 上，黄=勾了但降级，灰=没开 -->
    <span
      v-if="loaded"
      class="gpu-dot"
      :class="active === 'cuda' ? 'on' : degraded ? 'warn' : ''"
    />
  </label>
</template>

<style scoped>
/*
 * 与「保留音频」(.audio-toggle) **完全同一套尺寸与节奏**，
 * 所以并排放在一起不会高低不齐、也不会让那一行变高。
 */
.gpu-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: var(--ctrl-h-sm, 26px);
  padding-right: 4px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim, #9a9daa);
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
}
.gpu-toggle input {
  margin: 0;
  width: 14px;
  height: 14px;
  accent-color: var(--accent, #6c8cff);
}
.gpu-toggle.disabled {
  opacity: 0.55;
  cursor: default;
}
.gpu-toggle.degraded {
  color: var(--warn);
}
.gpu-label {
  /* 文字不折行：折了会把整行撑高，破坏布局 */
  white-space: nowrap;
}
.gpu-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: transparent;
  border: 1px solid var(--text-dim, #9a9daa);
  flex: none;
}
.gpu-dot.on {
  background: var(--ok, #52c41a);
  border-color: var(--ok, #52c41a);
}
.gpu-dot.warn {
  background: var(--warn);
  border-color: var(--warn);
}
</style>
