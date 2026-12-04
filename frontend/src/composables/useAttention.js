/**
 * 「用户是否正在看软件」心跳（v70ax）。
 *
 * ## 为什么要它
 *
 * 用户 2026-11-27：「系统提示和软件内提示不同步/有时差/有功能上的重合」。
 *
 * 后端 `notifier.notify()` 需要知道"人此刻在不在看软件"，才能决定：
 *   · 在看 → 不发系统通知（软件内 toast 已经提示了，再弹一个就是重复）
 *   · 不在看 → 发系统通知（否则用户根本不知道后台完成了）
 *
 * 而后端拿不到 webview 的焦点状态（`GetForegroundWindow` 只能拿到
 * 别的程序的句柄，判断不了"用户在看我们"）。
 * `document.visibilityState` 在前端是**准确**的：切标签、最小化立即变 hidden。
 *
 * ## 为什么是心跳而不是"变化时才报"
 *
 * 后端要判"心跳过期"（45 秒没收到就当不在看）。如果只在上报变化时发，
 * 用户切走后前端就再也不发了 —— 后端反而不知道他是"一直看着"还是"早走了"。
 * 定时心跳让"最后活跃时间"始终新鲜。
 */
import { onBeforeUnmount, onMounted } from 'vue'
import { systemApi } from '../api/client'

/** 心跳间隔。后端 TTL 是 45 秒，这里 15 秒 = 连丢两次才判过期。 */
const HEARTBEAT_MS = 15000

/**
 * 启动心跳。返回停止函数（组件卸载时自动调，也可手动调）。
 *
 * 失败**静默**：这只是通知优化，报错弹 toast 反而打扰用户。
 */
export function startAttentionHeartbeat() {
  let timer = null
  let stopped = false
  /** 失败次数（只用于首次失败时打一次 console.warn，避免刷屏）。 */
  let failures = 0

  const report = () => {
    if (stopped) return
    const visible = document.visibilityState === 'visible'
    // 不用 await：心跳不该阻塞任何东西
    Promise.resolve(systemApi.attention(visible))
      .then(() => {
        failures = 0
      })
      .catch((e) => {
        failures += 1
        // **失败要留痕**（v70az）：这个心跳静默失败的后果是
        // "用户在前台也弹系统通知"，而它此前完全不报错、也不打日志 ——
        // 出了问题只能靠翻后端日志数 `system/attention` 的条数才发现。
        // 只打第一次 + 每 20 次打一次，避免刷屏。
        if (failures === 1 || failures % 20 === 0) {
          console.warn('[attention] 上报窗口可见性失败', failures, e?.message || e)
        }
      })
  }

  // 切走/切回时**立刻**报一次，不等下一个周期 ——
  // 用户刚切走就要开始发系统通知，拖 15 秒会漏掉刚完成的那条。
  const onVisibility = () => report()

  onMounted(() => {
    report()
    timer = setInterval(report, HEARTBEAT_MS)
    document.addEventListener('visibilitychange', onVisibility)
  })

  onBeforeUnmount(() => {
    stopped = true
    if (timer) clearInterval(timer)
    document.removeEventListener('visibilitychange', onVisibility)
  })

  return () => {
    stopped = true
    if (timer) clearInterval(timer)
    document.removeEventListener('visibilitychange', onVisibility)
  }
}
