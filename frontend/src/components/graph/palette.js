/**
 * 图谱调色板与颜色工具（v45 从 Graph3D.vue 拆出）。
 *
 * 拆出来的原因：Graph3D 主组件已经 400+ 行，加完邻接高亮/渐变边/网格后
 * 顶破了前端 500 行的单文件硬上限。这两个都是纯函数/常量，
 * 放在 `graph/` 下与 `forceSim.js` 并列，主组件只负责画。
 */

/**
 * v68：图例改为【分区】【文件】【标签】【附件】——
 * 手稿不再单独成节点（它是笔记的属性，不是独立实体）。
 */
export const COLORS = {
  note: '#4f9cf9', // 文件
  manuscript: '#ffd166', // 兼容老数据（后端已不再产出）
  partition: '#f5a524', // 分区
  tag: '#35c48e', // 标签
  attachment: '#c792ea', // 附件（紫，与其它四色区分明显）
  link: '#4b5a6b'
}

/**
 * 颜色组可选色（v69d，仿 Obsidian）。
 *
 * Obsidian 的颜色组面板给的是一个固定小色板（不是取色器）：
 * 十几个高辨识度的色块，点一下就给这组节点上色。
 * 顺序刻意让相邻色相拉远，避免两个组选了"看起来一样"的蓝。
 */
export const GROUP_COLORS = [
  '#e5534b', // 红
  '#e08a3c', // 橙
  '#e5c33c', // 黄
  '#7fbf4d', // 黄绿
  '#35c48e', // 绿
  '#3cb8c4', // 青
  '#4f9cf9', // 蓝
  '#7c72f2', // 靛
  '#c792ea', // 紫
  '#e56ba8', // 粉
  '#a1887f', // 棕
  '#8b98a8' // 灰
]

/** 未归类节点（没有分区的笔记）在「按分区上色」时的颜色。 */
export const UNCATEGORIZED_COLOR = '#5b6675'

/**
 * 把颜色组规则应用到点上，返回 id → 颜色 的映射。
 *
 * 规则语义（照 Obsidian）：
 *   · 一组 = 一个查询词 + 一个颜色；
 *   · 节点命中多条规则时，**第一条生效**（列表顺序即优先级）；
 *   · 查询词匹配节点 label 或 path 的子串（不区分大小写）；
 *   · `tag:` 前缀表示只按标签名匹配。
 *
 * 为什么用子串而不是正则：Obsidian 那个输入框用户就是打「知识管理」
 * 这种词，做成正则反而要教用户转义。要更强表达力以后再上。
 *
 * @param {Array<{q: string, color: string}>} groups
 * @param {Array<{id: string, label?: string, path?: string, kind?: string}>} pts
 * @returns {Map<string, string>}
 */
export function buildGroupColors(groups, pts) {
  const out = new Map()
  const rules = (groups || [])
    .filter((g) => g && String(g.q || '').trim() && g.color)
    .map((g) => ({ q: String(g.q).trim().toLowerCase(), color: g.color }))
  if (!rules.length) return out

  for (const p of pts || []) {
    const label = String(p.label || '').toLowerCase()
    const path = String(p.path || '').toLowerCase()
    for (const r of rules) {
      if (r.q.startsWith('tag:')) {
        const name = r.q.slice(4)
        if (p.kind === 'tag' && label.includes(name)) {
          out.set(p.id, r.color)
          break
        }
        continue
      }
      if (label.includes(r.q) || path.includes(r.q)) {
        out.set(p.id, r.color)
        break
      }
    }
  }
  return out
}

/**
 * 按分区上色（「颜色组」里最常用的一档，Obsidian 也需要用户手写规则，
 * 这里直接给一个一键开关）。
 *
 * @param {Array<{id: string, partition?: string}>} pts
 * @param {Array<{path: string, color: string}>} groups 用户配置的分区→颜色
 * @returns {Map<string, string>}
 */
export function buildPartitionColors(pts, groups) {
  const out = new Map()
  const byPath = new Map()
  for (const g of groups || []) {
    if (g && g.path && g.color) byPath.set(String(g.path), g.color)
  }
  if (!byPath.size) return out
  for (const p of pts || []) {
    const part = String(p.partition || '')
    if (!part) continue
    // 精确匹配优先；否则用最长前缀（子分区继承父分区颜色）
    let color = byPath.get(part)
    if (!color) {
      let best = ''
      for (const [path, c] of byPath) {
        if (part.startsWith(path + '/') && path.length > best.length) {
          best = path
          color = c
        }
      }
    }
    if (color) out.set(p.id, color)
  }
  return out
}

/**
 * `#rrggbb` + alpha → `rgba(...)`。
 *
 * 之前是 `color + '33'` 拼八位十六进制 —— canvas 在部分旧版 WebView 里
 * 对 #RRGGBBAA 支持不一致，会直接画成不透明黑。显式算 rgba 更稳。
 */
export function hexAlpha(hex, alpha) {
  const h = String(hex || '').replace('#', '')
  if (h.length !== 6) return `rgba(120,140,165,${alpha})`
  const r = parseInt(h.slice(0, 2), 16)
  const g = parseInt(h.slice(2, 4), 16)
  const b = parseInt(h.slice(4, 6), 16)
  return `rgba(${r},${g},${b},${alpha})`
}
