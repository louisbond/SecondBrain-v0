/**
 * 图谱的可见性过滤（v70 从 Graph3D.vue 抽出）。
 *
 * 抽出的原因：Graph3D.vue 曾到 525 行，超过前端单文件 500 行硬上限
 * （`backend/tests/frontend_structure_test.py` 棘轮）。
 *
 * **过滤必须发生在建图之前，而不是渲染时跳过**：
 *   力导向会为被隐藏的节点白算位置，而且它们的引力会把可见节点拉散 ——
 *   只"不画"会让布局照样被看不见的东西影响，用户会觉得图总是偏。
 */

/**
 * 按控制面板的开关过滤节点与边。
 *
 * @param {Array} nodes 原始节点
 * @param {Array} edges 原始边
 * @param {object} view 面板设置（q / showTags / showAttachments / showOrphans）
 * @returns {{nodes: Array, edges: Array}}
 */
export function filterGraph(nodes, edges, view) {
  const v = view || {}
  const q = String(v.q || '')
    .trim()
    .toLowerCase()

  let kept = (nodes || []).filter((n) => {
    if (n.kind === 'tag' && v.showTags === false) return false
    if (n.kind === 'attachment' && v.showAttachments === false) return false
    if (
      q &&
      !String(n.label || '')
        .toLowerCase()
        .includes(q)
    )
      return false
    return true
  })

  let keptEdges = edges || []

  // 孤立文件：没有任何边的节点。关掉时剔除
  // （"只想看有关联的东西"时很有用）
  if (v.showOrphans === false) {
    const linked = new Set()
    for (const e of keptEdges) {
      linked.add(e.source)
      linked.add(e.target)
    }
    // 分区节点是聚类中心，没有边也该留（否则整张图散架）
    kept = kept.filter((n) => linked.has(n.id) || n.kind === 'partition')
  }

  // 节点被过滤掉后，指向它的边也要去掉，否则画面上会出现悬空的线
  const alive = new Set(kept.map((n) => n.id))
  keptEdges = keptEdges.filter((e) => alive.has(e.source) && alive.has(e.target))

  return { nodes: kept, edges: keptEdges }
}

/**
 * 数据指纹：用来判断"要不要重建布局"。
 *
 * 只看数量和首元素是不够严谨的，但重建的代价是所有节点重新随机分布
 * （用户看到"图乱跳"），所以这里刻意选择**保守触发**：
 * 筛选/搜索这类结构性改动会改变数量或首元素，纯视觉参数根本不参与。
 *
 * @returns {string}
 */
export function fingerprint(nodes, edges) {
  return `${nodes.length}:${edges.length}:${nodes[0]?.id || ''}:${edges[0]?.source || ''}`
}

/**
 * 邻接表：选中/悬停某节点时高亮它的一跳邻居。
 *
 * 在数据重建时算一次，不在每帧里遍历 links —— 400 节点 / 800 边时
 * 每帧重建 Map 会明显掉帧。
 *
 * @param {Array<{a:number,b:number}>} links
 * @returns {Map<number, Set<number>>}
 */
export function buildAdjacency(links) {
  const adj = new Map()
  for (const l of links) {
    if (!adj.has(l.a)) adj.set(l.a, new Set())
    if (!adj.has(l.b)) adj.set(l.b, new Set())
    adj.get(l.a).add(l.b)
    adj.get(l.b).add(l.a)
  }
  return adj
}
