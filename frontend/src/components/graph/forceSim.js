/**
 * 3D 力导向布局的物理核心（从 Graph3D.vue 抽出，便于独立维护与测试）。
 *
 * 纯函数：不依赖组件状态，输入 nodes/edges，输出点集与连接索引。
 * 坐标系约定：分区节点固定在半径 210 的圆周上作为聚类中心，
 * 其余节点靠 note→partition 的弹簧被拉过去。
 */

/** 球面随机初始分布（斐波那契格点，同一份数据每次布局一致）。 */
function initPoint(node, i) {
  const t = (i * 0.6180339887) % 1
  const phi = Math.acos(1 - 2 * t)
  const theta = Math.PI * (1 + Math.sqrt(5)) * i
  const r = 120 + (i % 7) * 14
  return {
    id: node.id,
    kind: node.kind,
    label: node.kind === 'manuscript' ? `手稿·${node.note_title || node.label || ''}` : node.label,
    path: node.path,
    // v69d：颜色组按分区上色要用（后端 graph_service 已回填）
    partition: node.partition || '',
    size: node.size || 1,
    x: r * Math.sin(phi) * Math.cos(theta),
    y: r * Math.sin(phi) * Math.sin(theta) * 0.6,
    z: r * Math.cos(phi),
    vx: 0,
    vy: 0,
    vz: 0,
    deg: 0
  }
}

/**
 * 由原始 nodes/edges 构建模拟数据。
 * @returns {{ pts: Array, links: Array }}
 */
export function buildGraphData(nodes, edges) {
  const n = nodes.length
  const pts = new Array(n)
  for (let i = 0; i < n; i++) pts[i] = initPoint(nodes[i], i)

  // 分区节点固定到圆周，作为聚类中心
  const partNodes = pts.filter((x) => x.kind === 'partition')
  const RING = 210
  partNodes.forEach((p, k) => {
    const ang = (k / Math.max(1, partNodes.length)) * Math.PI * 2
    p.x = Math.cos(ang) * RING
    p.y = ((k % 3) - 1) * 26
    p.z = Math.sin(ang) * RING
    p.fixed = true
    p.vx = p.vy = p.vz = 0
  })

  const index = new Map(pts.map((p, i) => [p.id, i]))
  const links = []
  for (const e of edges) {
    const a = index.get(e.source)
    const b = index.get(e.target)
    if (a === undefined || b === undefined) continue
    links.push({ a, b, kind: e.kind || 'link' })
  }
  return { pts, links }
}

/**
 * 单步力模拟：中心引力 + 库仑斥力 + 弹簧 + 阻尼。
 *
 * 注意类型注释：`pts` 是**点数组**，不是单个点。
 * 之前写成 `{fixed?: boolean}`（单点形状）导致 tsc 报
 * "Property 'length' does not exist" / "must have Symbol.iterator"。
 * 用 `Array<...>` 才对得上下面 `pts.length` 与 `for (const p of pts)`。
 *
 * ── v70：参数化（用户 2026-11-22「照着这个改」）──
 *
 * 以前这四行是**硬编码常量**：
 *     const REPULSION = 2600 / CENTER = 0.0022 / SPRING = 0.012 / REST = 78
 * 而控制面板上的「斥力 / 连线长度」两个滑块只写进 `view` 对象，
 * **从来没传进来**——拖滑块界面数字在变，图一动不动，是个假控件。
 *
 * 现在四项全部来自面板，且数值口径对齐 Obsidian 的力导向参数
 * （用户给的参考图：向心力 0.52 / 排斥力 10.00 / 吸引力 1.00 / 连线长度 250）。
 * 内部再映射成模拟用的系数，这样面板上的数字是"人话"、物理量是对的。
 *
 * @param {Array<{x:number,y:number,z:number,vx:number,vy:number,vz:number,fixed?:boolean}>} pts
 * @param {Array<{a:number,b:number,kind?:string}>} links
 * @param {number} dt
 * @param {{centerForce?:number, repelForce?:number, linkForce?:number, linkDistance?:number}} [opts]
 */
export function stepSimulation(pts, links, dt, opts = {}) {
  const n = pts.length
  if (!n) return

  // 面板数值 → 物理系数（默认值等于改造前的行为，老视觉不变）
  //
  //  · centerForce：向心力。Obsidian 是 0~1，0.52 为默认。直接当乘子用。
  //  · repelForce ：排斥力。Obsidian 是 0~20，10 为默认。
  //    库仑常数按 proportion 缩放：值是相对"默认 10"的倍率。
  //  · linkForce  ：连线吸引力（弹簧刚度）。1.00 为默认。
  //  · linkDistance：连线长度（像素级）。250 为默认，映射到世界坐标的静止长度。
  const centerForce = num(opts.centerForce, 0.52)
  const repelForce = num(opts.repelForce, 10)
  const linkForce = num(opts.linkForce, 1)
  const linkDistance = num(opts.linkDistance, 250)

  // 向心力：0.0022 是旧常量，按 Obsidian 的 0.52 对齐（0.52 → 0.0022）
  const CENTER = 0.0022 * (centerForce / 0.52)
  // 斥力：旧常量 2600 对应 Obsidian 的 10
  const REPULSION = 2600 * (repelForce / 10)
  // 弹簧刚度：旧常量 0.012 对应 1.00
  const SPRING = 0.012 * linkForce
  // 静止长度：旧常量 78（世界坐标）对应 250（面板值）
  const REST = 78 * (linkDistance / 250)
  const DAMP = 0.86

  for (let i = 0; i < n; i++) {
    const p = pts[i]
    if (p.fixed) continue
    let fx = -p.x * CENTER
    let fy = -p.y * CENTER
    let fz = -p.z * CENTER
    for (let j = i + 1; j < n; j++) {
      const q = pts[j]
      let dx = p.x - q.x
      let dy = p.y - q.y
      let dz = p.z - q.z
      let d2 = dx * dx + dy * dy + dz * dz
      if (d2 < 1) {
        // 完全重合时给个确定性的微小偏移，避免除零
        dx = ((i % 7) - 3) * 0.6 + 0.1
        dy = ((j % 5) - 2) * 0.6 + 0.1
        dz = 0.5
        d2 = dx * dx + dy * dy + dz * dz
      }
      if (d2 > 90000) continue
      const f = REPULSION / d2
      fx += dx * f
      fy += dy * f
      fz += dz * f
    }
    p.vx += fx * dt
    p.vy += fy * dt
    p.vz += fz * dt
  }

  for (const l of links) {
    const a = pts[l.a]
    const b = pts[l.b]
    const dx = b.x - a.x
    const dy = b.y - a.y
    const dz = b.z - a.z
    const dist = Math.sqrt(dx * dx + dy * dy + dz * dz) || 1
    // 连到分区节点的边：更短的距离 + 更硬的弹簧 → 笔记明显聚在分区周围
    const toPart = a.fixed || b.fixed
    const rest = toPart ? REST * 0.56 : REST
    const spring = toPart ? SPRING * 2.2 : SPRING
    const f = (dist - rest) * spring
    const ux = (dx / dist) * f
    const uy = (dy / dist) * f
    const uz = (dz / dist) * f
    a.vx += ux
    a.vy += uy
    a.vz += uz
    b.vx -= ux
    b.vy -= uy
    b.vz -= uz
  }

  for (const p of pts) {
    if (p.fixed) continue
    p.vx *= DAMP
    p.vy *= DAMP
    p.vz *= DAMP
    p.x += p.vx * dt
    p.y += p.vy * dt
    p.z += p.vz * dt
  }
}

/** 取有限数值，非法/缺失时回落到默认（滑块的字符串值也能吃）。 */
function num(v, fallback) {
  const n = Number(v)
  return Number.isFinite(n) ? n : fallback
}
