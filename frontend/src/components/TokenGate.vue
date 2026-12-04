<script setup>
/**
 * 局域网访问口令入口（v0.7.6）。
 *
 * 背景：手机端经常不是从「带 ?token= 的完整链接」进来的 —— 手输 IP、
 * 微信/QQ 内置浏览器吞掉 query、清理过存储、换过标签页，都会让 /api 全部 401。
 * 旧行为是每个卡片各甩一条红字「token 无效或缺失」，用户完全不知道该怎么办。
 *
 * 现在由 client.js 在 401/403 时广播 sb:auth-required，这里弹一个统一入口：
 * 粘贴完整链接或口令 → 写 localStorage + cookie → 刷新，一次解决。
 *
 * v72b：后端现在会给出三种不同原因（LAN 未开 / 口令未生成 / 口令错误）。
 * 这里原样展示，并兼容旧版字符串 detail。
 */
import { ref, onMounted, onUnmounted } from 'vue'
import { setToken } from '../api/client'

const visible = ref(false)
const input = ref('')
const error = ref('')
const reason = ref('')
const code = ref('')
const origin = window.location.origin
let dismissedUntil = 0

function onAuthRequired(e) {
  const d = e?.detail
  const nextCode = typeof d === 'object' && d ? String(d.code || '') : ''
  const message =
    typeof d === 'object' && d ? String(d.message || '') : typeof d === 'string' ? d : ''
  // 原因变了就立刻重弹：LAN 未开时先提示开 LAN，开了之后口令错误再提示粘口令。
  // 同一原因才走 5 秒抑制，避免关掉后立刻被同一批并发请求弹回来。
  if (Date.now() < dismissedUntil && nextCode === code.value) return
  code.value = nextCode
  reason.value = message || '页面能打开，但数据请求被拒绝。'
  visible.value = true
}

function close() {
  visible.value = false
  error.value = ''
  // 5 秒抑制足够挡住同一批并发请求，又不至于让用户关掉后一直空白无提示。
  dismissedUntil = Date.now() + 5000
}

/** 既接受完整链接，也接受光秃秃的口令；粘贴错东西要给出可操作的提示。 */
function extractToken(text) {
  const raw = (text || '').trim()
  if (!raw) return ''
  try {
    const url = new URL(raw)
    return url.searchParams.get('token') || ''
  } catch {
    // 不是 URL：当成口令本体（允许有空格，自动去掉）
    return raw.replace(/\s+/g, '')
  }
}

function submit() {
  error.value = ''
  const raw = (input.value || '').trim()
  // v72b：删掉了「链接 host 必须等于当前页面 host」的校验。
  // token 本身就是唯一凭据；电脑显示的 IP / 端口 / IPv6 写法与手机地址栏
  // 略有差异是常态，拿 host 做比较只会把合法链接判成「另一台设备」。
  let looksLikeUrl = false
  try {
    new URL(raw)
    looksLikeUrl = true
  } catch {
    /* 不是 URL，当纯口令处理 */
  }
  const token = extractToken(raw)
  if (!token) {
    error.value = looksLikeUrl
      ? '这个链接没带口令。请回电脑重新点「复制带 token 的手机链接」，整条粘贴。'
      : '没读到口令。请粘贴完整链接（含 ?token=...），或直接粘贴口令本身。'
    return
  }
  setToken(token)
  window.location.reload()
}

onMounted(() => window.addEventListener('sb:auth-required', onAuthRequired))
onUnmounted(() => window.removeEventListener('sb:auth-required', onAuthRequired))
</script>

<template>
  <div v-if="visible" class="gate-mask">
    <div class="gate-card">
      <div class="gate-icon">▣</div>
      <h2>需要访问口令</h2>
      <button class="gate-x" title="关闭（5 秒内不再弹出）" @click="close">✕</button>
      <div class="gate-lead">页面能打开，但数据请求被拒绝。按下面的原因处理。</div>
      <div v-if="reason" class="gate-reason">{{ reason }}</div>

      <div class="gate-how">
        <div class="gate-how-title">在电脑上拿到链接（3 步）</div>
        <div>① 设置 → 常规设置 → 网络</div>
        <div>② 点「复制带 token 的手机链接」</div>
        <div>③ 整条粘贴到下面，保存即可</div>
      </div>

      <input
        v-model="input"
        type="text"
        class="gate-input"
        placeholder="粘贴完整链接或口令"
        inputmode="url"
        autocomplete="off"
        autocapitalize="off"
        spellcheck="false"
        @keyup.enter="submit"
      />
      <div v-if="error" class="gate-error">{{ error }}</div>

      <button class="btn gate-submit" @click="submit">保存口令并重新加载</button>

      <div class="gate-origin">当前地址：{{ origin }}</div>
      <div class="dim" style="font-size: calc(10.5px * var(--fs-scale, 1)); margin-top: 6px">
        一直 401 / 连不上？让电脑管理员按设置页的「手机连不上？」检查防火墙。
        公共设备用完请清除本机口令。
      </div>
    </div>
  </div>
</template>

<style scoped>
.gate-mask {
  position: fixed;
  inset: 0;
  z-index: 10000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  background: rgba(8, 10, 14, 0.86);
  backdrop-filter: blur(4px);
}

.gate-card {
  width: 100%;
  max-width: 420px;
  max-height: 92vh;
  overflow-y: auto;
  padding: 22px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-light, #363c4d);
  background: var(--bg-panel, #161920);
  box-shadow: var(--shadow, 0 8px 28px rgba(0, 0, 0, 0.45));
}

.gate-icon {
  font-size: calc(28px * var(--fs-scale, 1));
}

.gate-card {
  position: relative;
}
h2 {
  margin: 8px 0 8px;
  font-size: calc(18px * var(--fs-scale, 1));
}
.gate-x {
  position: absolute;
  top: 10px;
  right: 10px;
  border: 0;
  background: transparent;
  color: var(--text-dim);
  font-size: calc(16px * var(--fs-scale, 1));
  cursor: pointer;
}

.gate-lead {
  margin: 0 0 14px;
  font-size: calc(13px * var(--fs-scale, 1));
  line-height: 1.7;
  color: var(--text-muted, #9aa2b4);
}

.gate-how {
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--bg-elevated, rgba(255, 255, 255, 0.03));
  border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.7;
  color: var(--text-muted, #9aa2b4);
}

.gate-reason {
  margin: 0 0 12px;
  padding: 8px 10px;
  border-left: 2px solid var(--accent, #4c8bf5);
  border-radius: 4px;
  background: var(--accent-soft, rgba(76, 139, 245, 0.12));
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.6;
  color: var(--text, #e6e8ee);
}
.gate-how-title {
  font-weight: 600;
  color: var(--text, #e6e8ee);
  margin-bottom: 2px;
}

.gate-input {
  width: 100%;
  margin-top: 14px;
  padding: 11px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border, #2a2f3d);
  background: var(--bg-input, #11141a);
  color: var(--text, #e6e8ee);
  font-size: calc(16px * var(--fs-scale, 1)); /* iOS 聚焦不自动放大 */
  outline: none;
}

.gate-input:focus {
  border-color: var(--accent-border, rgba(108, 140, 255, 0.35));
}

.gate-error {
  margin-top: 8px;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--danger);
  line-height: 1.6;
}

.gate-submit {
  width: 100%;
  margin-top: 12px;
  min-height: 40px;
}

.gate-origin {
  margin-top: 12px;
  font-size: calc(11px * var(--fs-scale, 1));
  text-align: center;
  color: var(--text-dim, #6b7387);
  word-break: break-all;
}
</style>
