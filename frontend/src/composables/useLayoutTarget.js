/**
 * 当前排版目标（v48）。
 *
 * 采集区的「排版提示词」在「保留音频」那一行，而要排版的素材是
 * **审阅区里选中的那条** —— 两个组件是兄弟，没法直接传 props。
 *
 * 用模块级 ref 共享：审阅区选中时写进来，排版器读出去。
 * 单用户本地应用，用全局状态最简单，也不会因为布局调整而失效。
 */
import { ref } from 'vue'

/** 当前选中、待排版的素材 id（null = 没选中） */
export const layoutTargetId = ref(null)

/**
 * 排版版本号：每次排版完成 +1。
 *
 * 审阅区 watch 它来重新拉正文与排版结果 —— 排版器在采集区那一行、
 * 审阅区在另一个组件里，用版本号通知比事件冒泡更省事。
 */
export const layoutVersion = ref(0)

export function bumpLayout() {
  layoutVersion.value += 1
}

export function useLayoutTarget() {
  return { layoutTargetId, layoutVersion, bumpLayout }
}
