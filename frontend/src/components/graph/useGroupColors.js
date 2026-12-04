/**
 * 图谱颜色组 → 每个节点的颜色（v69d 从 Graph3D 抽出，守 500 行棘轮）。
 *
 * 为什么是 composable 而不是 computed：
 * Graph3D 里的 `sim` 是**普通对象**（不是 reactive），computed 追踪不到
 * `sim.pts` 的变化。用 computed 的话，buildSim 重建图之后颜色表不会重算，
 * 表现就是「选了颜色、选中态也打勾了，但画布上的节点没变色」——
 * 2026-11-22 就是这么踩的，只有验 canvas 像素才查得出来。
 *
 * 所以这里用 ref + 显式 rebuild()：调用方在「图重建」和「规则变化」时各调一次。
 */
import { ref } from 'vue'

import { buildGroupColors, buildPartitionColors } from './palette'

/**
 * @param {() => object} getView 取当前 `view` 参数（颜色组规则在这里面）
 * @param {() => Array} getPts   取当前点集（需要每个点的 id / label / path / partition）
 */
export function useGroupColors(getView, getPts) {
  const colorMap = ref(new Map())

  /** 重算颜色表。手写规则优先，分区色兜底。 */
  function rebuild() {
    const v = getView() || {}
    const pts = getPts() || []
    const manual = buildGroupColors(v.colorGroups, pts)
    const byPart = buildPartitionColors(pts, v.partitionColors)
    if (!byPart.size) {
      colorMap.value = manual
      return manual
    }
    // 手写规则的优先级更高：覆盖分区色
    for (const [id, c] of manual) byPart.set(id, c)
    colorMap.value = byPart
    return byPart
  }

  return { colorMap, rebuild }
}
