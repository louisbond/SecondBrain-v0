<script setup>
/**
 * 各平台登录态 Cookie（v70）。
 *
 * 用户要求：「常规设置加个配置 cookie 的，解决拿不到字幕的问题，
 * 最好方便点，例如能扫码导入的」。
 *
 * ── 为什么 Cookie 决定"有没有字幕" ──
 * B 站 `x/player/v2` 返回的 `subtitle.subtitles` 在**未登录时恒为空数组** ——
 * 字幕是登录态资源。所以之前采集的 B 站视频都只能走 ASR 语音转写
 * （A 层 md 里 `extractor: ytdlp_asr`，用户看到的"每次都是语音转写"）。
 * 配好 Cookie → 下一条采集就能拿到字幕，比转写又快又准。
 *
 * ── 两种录入方式 ──
 *   ① 直接粘贴（桌面最快）
 *   ② **扫码登录**（v70 第二版，照 video-to-note 的实现）：
 *      起一个独立 profile 的浏览器窗口，里面就是平台登录页（带二维码），
 *      用户手机扫一下 → CDP 直接取回 cookie。**不用复制粘贴任何东西。**
 *      为什么不读日常浏览器的 cookie：文件被浏览器锁住，且 Chrome 127+
 *      起是 app-bound 加密，脱离浏览器进程解不开。
 *
 * 安全：只存在本机 secrets.json（Windows 走 DPAPI 加密），
 * 界面只显示**脱敏摘要**，永不回显原文。
 */
import { onMounted, onUnmounted, ref } from 'vue'
import { askConfirm } from '../../composables/useConfirm'
import { inject } from 'vue'
import { cookiesApi } from '../../api/settingsExtra'

const toast = inject('toast', () => {})

const items = ref([])
const loading = ref(false)
const saving = ref('')
const drafts = ref({}) // platform -> 粘贴框内容
const expanded = ref('') // 当前展开的平台
const errorText = ref({})

// ---- 扫码登录（v70 第二版，照 video-to-note）----
//
// 不是"生成一张二维码让手机扫码再粘 Cookie"，而是：
//   后端起一个**独立 profile 的浏览器窗口** → 里面就是平台登录页（带二维码）
//   → 用户手机扫一下 → 程序通过 CDP 直接取回 Cookie。
// 用户全程不用复制粘贴任何东西。
const scan = ref(null) // { platform, state, message, saved, error }
// 正在等待后端开窗（浏览器冷启动 3–5 秒）—— 按钮要显示"打开中"并禁用，
// 否则用户会连点，起出好几个浏览器窗口
const scanning = ref('')
let pollTimer = null

async function startScan(platform) {
  if (scanning.value) return
  scanning.value = platform
  try {
    const d = await cookiesApi.scanStart(platform)
    if (d.ok === false) {
      toast(d.error || '无法打开登录窗口', 'error', 8000)
      return
    }
    scan.value = {
      platform,
      state: d.state || 'waiting',
      message: d.message || '请在弹出的浏览器窗口里扫码登录',
      browser: d.browser || ''
    }
    stopPoll()
    // 1.5 秒一次：扫码成功后要尽快关掉窗口并刷新状态
    pollTimer = setInterval(() => pollScan(platform), 1500)
  } catch (e) {
    toast('打开登录窗口失败：' + (e.message || e), 'error', 8000)
  } finally {
    scanning.value = ''
  }
}

async function pollScan(platform) {
  if (!scan.value || scan.value.platform !== platform) return
  try {
    const d = await cookiesApi.scanStatus()
    scan.value = {
      ...scan.value,
      state: d.state || 'waiting',
      message: d.message || '',
      saved: Boolean(d.saved),
      saveError: d.save_error || ''
    }
    if (d.state === 'ready') {
      stopPoll()
      if (d.saved) toast('登录成功，已保存（下一条采集立刻带登录态）', 'success')
      else toast('登录成功，但保存失败：' + (d.save_error || '未知'), 'warn', 9000)
      await load()
      // 停两秒让用户看到成功提示再收起
      setTimeout(() => {
        scan.value = null
      }, 2000)
    } else if (d.state === 'failed' || d.state === 'timeout') {
      stopPoll()
      toast(d.message || '扫码未完成', 'warn', 7000)
    }
  } catch (e) {
    stopPoll()
    scan.value = null
    toast(e.message || '查询扫码状态失败', 'warn')
  }
}

/** 换账号：清掉浏览器 profile 强制重扫。 */
async function restartScan() {
  const platform = scan.value?.platform
  if (!platform) return
  stopPoll()
  scan.value = null
  try {
    const d = await cookiesApi.scanStart(platform, true)
    scan.value = {
      platform,
      state: d.state || 'waiting',
      message: d.message || '请在新窗口里重新扫码'
    }
    pollTimer = setInterval(() => pollScan(platform), 1500)
  } catch (e) {
    toast('重新登录失败：' + (e.message || e), 'error')
  }
}

async function stopScan() {
  stopPoll()
  scan.value = null
  try {
    await cookiesApi.scanCancel()
  } catch {
    /* 关窗失败不影响界面 */
  }
}

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function load() {
  loading.value = true
  try {
    const d = await cookiesApi.list()
    items.value = d.items || []
  } catch (e) {
    toast('读取登录态失败：' + (e.message || e), 'error')
  } finally {
    loading.value = false
  }
}

function toggle(platform) {
  expanded.value = expanded.value === platform ? '' : platform
  if (expanded.value === platform) {
    drafts.value[platform] = ''
    errorText.value[platform] = ''
  }
}

async function save(platform) {
  const value = String(drafts.value[platform] || '').trim()
  if (!value) {
    errorText.value[platform] = '先粘贴 Cookie 再保存'
    return
  }
  saving.value = platform
  try {
    const d = await cookiesApi.save(platform, value)
    if (d.warning) {
      // 校验不过也保存（用户的字段组合可能特殊），但要说清风险
      toast('已保存，但可能无效：' + d.warning, 'warn', 9000)
      errorText.value[platform] = d.warning
    } else {
      toast('登录态已保存，下一条采集立即生效', 'success')
      errorText.value[platform] = ''
      drafts.value[platform] = ''
      expanded.value = ''
    }
    await load()
  } catch (e) {
    toast('保存失败：' + (e.message || e), 'error')
  } finally {
    saving.value = ''
  }
}

async function clear(platform) {
  if (
    !(await askConfirm({
      title: '清除登录态',
      lines: String('清除这个平台的登录态？（不影响已采集的内容）').split('\n'),
      danger: true
    }))
  )
    return
  saving.value = platform
  try {
    await cookiesApi.clear(platform)
    toast('已清除', 'success')
    await load()
  } catch (e) {
    toast('清除失败：' + (e.message || e), 'error')
  } finally {
    saving.value = ''
  }
}

onMounted(load)
onUnmounted(stopPoll)
</script>

<template>
  <!--
    v70c（用户 2026-11-23）：「登录态 cookie 的样式和全局不统一」。
    以前这里自造 `.ck-head / .ck-title / .ck-sub`，而同一页的
    「本地模型设置」「索引维护」都用全局 `card` + `card-title` + `badge`。
    现在整块换成同一套，标题字号/间距/分隔线/徽标位置全部对齐。
  -->
  <div class="card">
    <div class="card-title">
      <span>⚿</span>登录态 Cookie
      <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1)); font-weight: 400; text-transform: none">
        配了才能拿到平台字幕（B 站匿名请求不返回字幕，只能走语音转写）
      </span>
      <div class="spacer" style="flex: 1"></div>
      <span v-if="loading" class="badge">读取中…</span>
    </div>

    <div v-for="(it, idx) in items" :key="it.platform" class="ck-row" :class="{ first: idx === 0 }">
      <div class="ck-line">
        <span class="ck-name">{{ it.label }}</span>
        <!-- 已配置显示脱敏摘要；未配置给灰色提示 -->
        <!-- v70z：已配置 ≠ 有效。失效的 cookie 要明确标出来，
             否则用户以为登录还是好的（实测 B站 SESSDATA 被作废，
             界面照样显示"已配置"，采集一直拿不到字幕）。 -->
        <span v-if="it.configured && it.valid === false" class="badge danger"> 已失效 </span>
        <span v-else-if="it.configured" class="badge ok">已配置</span>
        <span v-else class="badge">未配置</span>
        <span v-if="it.configured" class="dim mono ck-preview">{{ it.preview }}</span>
        <div class="spacer" style="flex: 1"></div>

        <button class="btn ghost sm" @click="toggle(it.platform)">
          {{ expanded === it.platform ? '收起' : it.configured ? '更新' : '配置' }}
        </button>
        <button
          class="btn ghost sm"
          :disabled="saving === it.platform || !!scanning"
          title="打开登录窗口：在弹出的浏览器里扫码登录，程序自动取回登录态（不用手工复制 Cookie）"
          @click="startScan(it.platform)"
        >
          {{ scanning === it.platform ? '正在打开…' : '▣ 扫码登录' }}
        </button>
        <button
          v-if="it.configured"
          class="btn ghost sm danger"
          :disabled="saving === it.platform"
          @click="clear(it.platform)"
        >
          清除
        </button>
      </div>

      <!-- 展开区：粘贴框 -->
      <div v-if="expanded === it.platform" class="ck-edit">
        <div class="dim ck-hint">{{ it.hint }}</div>
        <textarea
          v-model="drafts[it.platform]"
          rows="3"
          spellcheck="false"
          placeholder="粘贴 Cookie 整行（形如 SESSDATA=xxx; bili_jct=yyy; …）"
        ></textarea>
        <div v-if="errorText[it.platform]" class="ck-err">{{ errorText[it.platform] }}</div>
        <div class="row" style="gap: 8px; margin-top: 6px">
          <div class="spacer" style="flex: 1"></div>
          <button class="btn ghost sm" @click="toggle(it.platform)">取消</button>
          <button
            class="btn primary sm"
            :disabled="saving === it.platform"
            @click="save(it.platform)"
          >
            {{ saving === it.platform ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>

      <!-- 扫码登录浮层（v70）：说明现在发生什么 + 可取消/换账号 -->
      <div v-if="scan && scan.platform === it.platform" class="ck-scan">
        <div class="ck-scan-box">
          <div class="ck-scan-icon">{{ scan.state === 'ready' ? '✓' : '▣' }}</div>
          <div class="ck-scan-title">
            {{ scan.state === 'ready' ? '登录成功' : `正在登录 ${it.label}` }}
          </div>
          <div class="ck-scan-msg" :class="{ ok: scan.state === 'ready' }">
            {{ scan.message }}
          </div>
          <div v-if="scan.browser" class="dim ck-hint">
            登录窗口用的是独立浏览器配置（{{ scan.browser }}），不影响你日常浏览器的登录状态。
          </div>
          <div v-if="scan.state !== 'ready'" class="dim ck-hint">
            窗口里就是 {{ it.label }} 的登录页，用手机扫码即可。扫完这里会自动收起。
          </div>
          <div class="row" style="gap: 8px; margin-top: 10px">
            <div class="spacer" style="flex: 1"></div>
            <button
              v-if="scan.state !== 'ready'"
              class="btn ghost sm"
              title="清掉登录窗口的缓存，换一个账号重新扫码"
              @click="restartScan"
            >
              ↻ 换账号重扫
            </button>
            <button class="btn ghost sm" @click="stopScan">
              {{ scan.state === 'ready' ? '关闭' : '取消' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <div class="dim ck-foot">
      只保存在本机（Windows 下 DPAPI 加密），不上传任何服务器；界面只显示脱敏摘要。
    </div>
  </div>
</template>

<style scoped>
/*
  v70c：只保留列表行内的必要样式。
  标题 / 徽标 / 按钮 / 卡片边框全部用全局类（card / card-title / badge / btn），
  以前那套 .ck-head / .ck-title / .ck-sub 已删 —— 它让这块与同页邻居对不上。
*/
.ck-row {
  position: relative;
  border-top: 1px solid var(--line, #2a2c34);
  padding: 8px 0;
}
/* 第一行不画上分隔线：否则卡片标题下面会多一条多余的横线 */
.ck-row.first {
  border-top: none;
  padding-top: 2px;
}
.ck-line {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
}
.ck-name {
  font-size: calc(12.5px * var(--fs-scale, 1));
  min-width: 42px;
}
.ck-preview {
  font-size: calc(11px * var(--fs-scale, 1));
  max-width: 190px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ck-edit {
  margin-top: 6px;
  padding: 8px 10px;
  border-radius: var(--radius-md, 8px);
  background: var(--bg-input, #14161c);
  border: 1px solid var(--border, #33353d);
}
.ck-hint {
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.7;
  margin-bottom: 6px;
}
textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 9px;
  border-radius: 6px;
  border: 1px solid var(--border, #33353d);
  background: var(--bg, #14161c);
  color: inherit;
  font-family: ui-monospace, Consolas, monospace;
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
  resize: vertical;
}
.ck-err {
  margin-top: 5px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
  color: var(--warn);
}
.ck-foot {
  margin-top: 8px;
  font-size: calc(11px * var(--fs-scale, 1));
  line-height: 1.7;
}

/* 「清除」的危险色用类表达，不再写行内 style —— 好统一、也好被全局覆盖 */
.btn.ghost.danger {
  color: var(--danger);
}

/* 扫码浮层：绝对定位盖在卡片上，**不占布局空间**（用户要求别破坏布局） */
.ck-scan {
  position: fixed;
  inset: 0;
  z-index: 90;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(0, 0, 0, 0.55);
}
.ck-scan-box {
  width: 300px;
  max-width: calc(100vw - 40px);
  padding: 16px;
  border-radius: 12px;
  background: var(--bg-elevated, #1b1e26);
  border: 1px solid var(--border-light, #3a3d47);
  text-align: center;
}
.ck-scan-icon {
  font-size: calc(30px * var(--fs-scale, 1));
  color: var(--accent, #6c8cff);
  margin-bottom: 4px;
}
.ck-scan-title {
  font-size: calc(14px * var(--fs-scale, 1));
  font-weight: 600;
  margin-bottom: 6px;
}
.ck-scan-msg {
  font-size: calc(12px * var(--fs-scale, 1));
  line-height: 1.7;
  color: var(--text-dim, #9a9daa);
  word-break: break-all;
}
.ck-scan-msg.ok {
  color: var(--ok, #52c41a);
}
</style>
