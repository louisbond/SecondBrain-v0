/**
 * 界面设置持久化（v69f）。
 *
 * 用户要求（2026-11-22）：
 *   「颜色组要持久化，不仅如此，所有的设置都应该具有上一次改动的记忆，
 *     而不是用完一次就回归默认设置，并且不受软件重启的影响。」
 *
 * 所以：**凡是用户手动调过的显示参数，都要记住上次的值**。
 * 这类参数分散在各页面（图谱过滤/颜色组、看板时间窗口、列表筛选、排序方式…），
 * 如果各组件自己写 localStorage，键名会各不相同、清理时漏掉、默认值各写一份，
 * 很快就乱。所以统一走这里：
 *   · 键名统一 `sb:ui:<name>`，便于一次性枚举与清理；
 *   · 读写都 try/catch（隐私模式/配额满时 localStorage 会抛错，
 *     不能让"记不住设置"变成"页面白屏"）；
 *   · `usePersisted` 返回的 ref 直接可用，watch 自动落盘（防抖）。
 *
 * 与主题/字号那批（`sb:theme` 等）的关系：那批在 main.js 里**首帧前同步应用**
 * 以防闪白，不适合走防抖，所以保留原样；这里管的是"页面内参数"。
 */
import { ref, watch } from 'vue'

const PREFIX = 'sb:ui:'

/** 深拷贝默认值，避免返回的对象被调用方改动后污染模块级常量。 */
function clone(v) {
  if (v === null || typeof v !== 'object') return v
  try {
    return JSON.parse(JSON.stringify(v))
  } catch {
    return v
  }
}

/**
 * 读一个持久化值；没有/损坏就返回默认值。
 *
 * 为什么要把"损坏"也当没有：老版本可能存过结构不同的对象
 * （比如图谱参数从 12 个字段扩到 14 个），读到半截对象会让
 * 子组件拿不到字段而报错。校验失败就整条丢掉更安全。
 *
 * @param {string} name 不含前缀的逻辑名（如 `graph.view`）
 * @param {any} fallback 默认值
 * @param {(v:any)=>boolean} [validate] 可选校验器
 */
export function loadUiSetting(name, fallback, validate) {
  try {
    const raw = localStorage.getItem(PREFIX + name)
    if (raw === null) return clone(fallback)
    const parsed = JSON.parse(raw)
    if (validate && !validate(parsed)) return clone(fallback)
    // 对象型默认值做「浅合并」：老存档缺新字段时补上默认值，
    // 避免加了新参数后老用户读到 undefined（比如新加 colorGroups）
    if (
      parsed &&
      typeof parsed === 'object' &&
      !Array.isArray(parsed) &&
      fallback &&
      typeof fallback === 'object' &&
      !Array.isArray(fallback)
    ) {
      return { ...clone(fallback), ...parsed }
    }
    return parsed
  } catch {
    return clone(fallback)
  }
}

/** 写一个持久化值（失败静默：存不下不影响当次使用）。 */
export function saveUiSetting(name, value) {
  try {
    localStorage.setItem(PREFIX + name, JSON.stringify(value))
  } catch {
    /* 隐私模式 / 配额满：忽略，当次会话内仍然生效 */
  }
}

/** 清掉所有界面设置（「恢复默认」按钮用）。 */
export function clearUiSettings() {
  try {
    const keys = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (k && k.startsWith(PREFIX)) keys.push(k)
    }
    keys.forEach((k) => localStorage.removeItem(k))
  } catch {
    /* ignore */
  }
}

/**
 * 一个持久化的 ref：初始化时读存档，变了自动写回（防抖 300ms）。
 *
 * 防抖的理由：图谱的滑块每帧都会改值，直接写 localStorage 会明显卡顿
 * （同步 IO，且会触发 storage 事件）。
 *
 * `omit` 用来排除**不该记住**的字段。典型例子是 `playToken`：
 * 它是「播放动画」的计数器，存下来会导致下次进页面自动播一次动画，
 * 用户没点却动了，看起来像 bug。
 *
 * @template T
 * @param {string} name 逻辑名
 * @param {T} fallback 默认值
 * @param {object} [opts]
 * @param {(v:T)=>boolean} [opts.validate]
 * @param {boolean} [opts.deep] 深监听（对象/数组需要 true，默认 true）
 * @param {string[]} [opts.omit] 不落盘的字段名（对象型才有意义）
 * @returns {import('vue').Ref<T>}
 */
export function usePersisted(name, fallback, opts = {}) {
  const state = ref(loadUiSetting(name, fallback, opts.validate))
  const omit = opts.omit || []
  let timer = null

  watch(
    state,
    (v) => {
      if (timer) clearTimeout(timer)
      timer = setTimeout(() => {
        timer = null
        let payload = v
        if (omit.length && v && typeof v === 'object' && !Array.isArray(v)) {
          payload = { ...v }
          for (const k of omit) delete payload[k]
        }
        saveUiSetting(name, payload)
      }, 300)
    },
    { deep: opts.deep !== false }
  )

  return state
}
