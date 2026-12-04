/**
 * 图谱 canvas 绘制（v68 从 Graph3D.vue 抽出）。
 *
 * 抽出的原因：Graph3D 加完控制面板参数后到 558 行，超了前端 500 行棘轮。
 * 这一整块是**纯绘制**（输入 ctx + 点位 + 焦点，输出像素），
 * 与组件生命周期无关，抽出来正好也让主组件回到"只管交互与状态"。
 *
 * 参数 `view` 来自控制面板（graph/GraphControls.vue），全部是纯前端显示参数。
 */

import { COLORS, hexAlpha } from './palette'

/** 背景：径向渐变 + 细网格（网格给旋转一个参照，否则分不清图在转还是背景没动）。 */
export function paintBackground(ctx, w, h) {
  const grad = ctx.createRadialGradient(w / 2, h / 2, 10, w / 2, h / 2, Math.max(w, h))
  grad.addColorStop(0, '#12161d')
  grad.addColorStop(1, '#0b0e13')
  ctx.fillStyle = grad
  ctx.fillRect(0, 0, w, h)

  ctx.strokeStyle = 'rgba(120, 150, 190, 0.045)'
  ctx.lineWidth = 1
  const GAP = 48
  ctx.beginPath()
  for (let x = (w % GAP) / 2; x < w; x += GAP) {
    ctx.moveTo(x, 0)
    ctx.lineTo(x, h)
  }
  for (let y = (h % GAP) / 2; y < h; y += GAP) {
    ctx.moveTo(0, y)
    ctx.lineTo(w, y)
  }
  ctx.stroke()
}

/**
 * 画边。
 *
 * @param {object} p
 * @param {CanvasRenderingContext2D} p.ctx
 * @param {Array} p.pts      原始点（含 z 深度，用于排序/淡化）
 * @param {Array} p.proj     投影后的坐标
 * @param {Array} p.links    边
 * @param {Set|null} p.neighborSet
 * @param {number} p.focusIdx
 * @param {object} p.view    控制面板参数
 */
export function paintEdges({ ctx, pts, proj, links, focusIdx, view }) {
  const hasFocus = focusIdx >= 0
  const lw = Number(view?.linkWidth) || 1

  for (const l of links) {
    const pa = proj[l.a]
    const pb = proj[l.b]
    const inFocus = hasFocus && (l.a === focusIdx || l.b === focusIdx)
    let alpha = Math.max(0.05, Math.min(0.5, 0.42 - Math.abs(pa.z - pb.z) / 2600))
    if (hasFocus) alpha = inFocus ? 0.85 : alpha * 0.22

    let stroke
    if (l.kind === 'hierarchy') {
      stroke = `rgba(245,165,36,${inFocus ? 0.9 : alpha})`
    } else {
      // 普通边：按两端节点色做渐变（一眼看出这条边连的是什么类型）
      const ca = COLORS[pts[l.a]?.kind] || COLORS.note
      const cb = COLORS[pts[l.b]?.kind] || COLORS.note
      const g = ctx.createLinearGradient(pa.x, pa.y, pb.x, pb.y)
      g.addColorStop(0, hexAlpha(ca, alpha))
      g.addColorStop(1, hexAlpha(cb, alpha))
      stroke = g
    }
    ctx.strokeStyle = stroke
    ctx.lineWidth = (inFocus ? 2 : l.kind === 'hierarchy' ? 1.4 : 0.8) * lw
    ctx.beginPath()
    ctx.moveTo(pa.x, pa.y)
    ctx.lineTo(pb.x, pb.y)
    ctx.stroke()
  }
}

/**
 * 画节点 + 标签。
 *
 * @param {object} p
 * @param {CanvasRenderingContext2D} p.ctx
 * @param {Array} p.pts      节点
 * @param {Array} p.proj     投影坐标
 * @param {Array} p.order    由远到近的绘制顺序
 * @param {Set|null} p.neighborSet
 * @param {number} p.focusIdx
 * @param {object} p.hovered
 * @param {object} p.selected
 * @param {object} p.view
 * @param {Map<string,string>|null} p.groupColors  id → 覆盖色（颜色组）
 */

/**
 * 量一段文字在当前 ctx 字体下的实际像素宽度。
 *
 * 为什么要真量：标签避让靠矩形相交判断，宽度估小了就判不出重叠。
 * 中文 11px 的汉字实际接近 11px 宽，而按 `字数 × 字号 × 0.95` 会低估
 * 长标题（18 个汉字 → 实际 ~198px，估成 188px），累积误差让中间区域叠字。
 *
 * 上限 260px：超长标题截断显示后不需要更宽的占位，否则一个长标题
 * 会把整片区域占掉、周边标签全被挤掉。
 */
function measureLabel(ctx, text, fontSize) {
  const prev = ctx.font
  ctx.font = `${fontSize}px system-ui`
  let w = ctx.measureText(text).width
  ctx.font = prev
  if (!Number.isFinite(w) || w <= 0) w = text.length * fontSize
  return Math.min(260, w + 2)
}

export function paintNodes({
  ctx,
  pts,
  proj,
  order,
  neighborSet,
  focusIdx,
  hovered,
  selected,
  view,
  groupColors
}) {
  const hasFocus = focusIdx >= 0
  const nscale = Number(view?.nodeScale) || 1
  const topRaw = Number(view?.textOpacity)
  const topA = Number.isFinite(topRaw) ? topRaw : 0.85
  const showAllLabels = pts.length <= 60

  // 已占用的标签矩形（屏幕坐标）。用于逐条避让，避免标签互相压成一团。
  /** @type {Array<{x:number,y:number,w:number,h:number}>} */
  const placed = []
  /** 第二轮才真正绘制的标签候选 */
  /** @type {Array<any>} */
  const labelCandidates = []
  // 画布边界（CSS 像素）。注意不能在 ctx 上做 dpr 变换时用 canvas.width ——
  // 那是设备像素，Retina 下会是 CSS 宽度的 2 倍，边界判断就失真了。
  const W = ctx.canvas?.clientWidth || 0
  const H = ctx.canvas?.clientHeight || 0

  for (const i of order) {
    const p = pts[i]
    const s = proj[i]
    /*
     * v71f（用户 2026-11-28）：「粒子大小 3:1:2:2」。
     *
     * 原来的公式是 `3.2 + (size-1)*1.4` —— 有一个 3.2 的常数量偏移，
     * 它把四类节点的真实比例**压平**了：
     *     分区 size=12 → 3.2+15.4 = 18.6
     *     文件 size=1  → 3.2+0    = 3.2   ← 差 5.8 倍，但看起来不悬殊
     *     标签 size=8  → 3.2+9.8  = 13
     * 加上常数项后比例变成 5.8:1:4.1，与后端给的 3:1:2:2 完全不符 ——
     * 所以"改了后端 size，界面看不出变化"。
     *
     * 现在直接线性映射：**size 就是半径基数**（单位 px，经投影缩放）。
     * 后端给的 12/4/8/8 会原样呈现为 3:1:2:2。
     * 取 max(2.6, ...) 兜底：来不及更新 size 的老数据仍然可见。
     */
    const r = Math.max(2.6, p.size || 1) * Math.max(0.45, s.scale) * nscale
    // 颜色组命中时优先用组色，否则按节点类型取默认色。
    // 组色是**纯覆盖**：不改大小/形状，只换颜色，和 Obsidian 一致。
    const color = (groupColors && groupColors.get(p.id)) || COLORS[p.kind] || COLORS.note
    const isSel = selected && selected.id === p.id
    const isHov = hovered && hovered.id === p.id
    const isNeighbor = neighborSet ? neighborSet.has(i) : false
    const dimmed = hasFocus && !isSel && !isHov && !isNeighbor

    if (isSel || isHov) {
      // 双层光晕：内圈实色 + 外圈柔光，比单层圆环更"亮"
      ctx.beginPath()
      ctx.arc(s.x, s.y, r + 10, 0, Math.PI * 2)
      ctx.fillStyle = hexAlpha(color, 0.16)
      ctx.fill()
      ctx.beginPath()
      ctx.arc(s.x, s.y, r + 5, 0, Math.PI * 2)
      ctx.fillStyle = hexAlpha(color, 0.3)
      ctx.fill()
    } else if (isNeighbor) {
      ctx.beginPath()
      ctx.arc(s.x, s.y, r + 4, 0, Math.PI * 2)
      ctx.strokeStyle = hexAlpha(color, 0.55)
      ctx.lineWidth = 1.2
      ctx.stroke()
    }

    ctx.beginPath()
    ctx.arc(s.x, s.y, r, 0, Math.PI * 2)
    ctx.fillStyle = dimmed ? hexAlpha(color, 0.22) : color
    ctx.fill()
    ctx.lineWidth = 1
    ctx.strokeStyle = dimmed ? 'rgba(255,255,255,0.08)' : 'rgba(255,255,255,0.35)'
    ctx.stroke()

    // 标签：选中 / 悬停 / 邻居 一定画；其余按**屏幕空间避让**决定。
    //
    // v69e 修：原来的判据是 `pts.length <= 60` 就全画标签。
    // 实测 24 个节点在 1440×700 的画布里已经密集到**标签互相重叠、糊成一片**
    // （截图里「为什么我的文章读起来很累」和别的标题叠在一起看不清）。
    // 节点数量少 ≠ 屏幕上有位置 —— 还要看布局收缩后每个节点占多少面积。
    //
    // 现在改成逐条避让：先给"必须画"的（选中/悬停/邻居）占位，
    // 再按从近到远为其它节点尝试放置，**只要矩形和已占位相交就跳过**。
    // 用 estimated 宽度（中文按 11px×字数、英文按 6px/字符）足够判断重叠。
    const wantLabel =
      isSel || isHov || isNeighbor || (!hasFocus && (showAllLabels || s.scale > 1.15))
    if (wantLabel) {
      // v71g（用户 2026-11-28）：加「文本大小」滑块（`labelScale`）。
      // 默认 1 = 原来的 11px / 选中 12.5px。范围 0.6~2 → 6.6~25px。
      const _ls = Math.max(0.4, Number(view?.labelScale) || 1)
      const fs = (isSel ? 12.5 : 11) * _ls
      // 估算宽度：用**实测**宽度而不是按字数乘系数。
      //
      // 踩过的坑：原来按 `字数 × 字号 × 0.95` 估，中文（11px 汉字≈11px 宽）
      // 估得偏小 → 矩形比实际文字窄 → 避让判不出重叠 → 中间区域仍然叠字
      // （截图实证：「为什么我的文章读起来很累」压在别的标题上）。
      // 这里直接建一个临时测量节点拿真实宽度，每帧多一次 measureText 的代价
      // 远小于"标签糊成一片"的体验损失。
      const wScale = Math.max(0.7, Math.min(1, s.scale))
      const estW = measureLabel(ctx, p.label, fs) * wScale
      labelCandidates.push({
        p,
        s,
        r,
        fs,
        text: p.label,
        lx: s.x + r + 4,
        estW,
        // 排序权重：必须显示的最优先（0），其余按屏幕纵深（越近越小）
        prio: isSel ? -2 : isHov || isNeighbor ? -1 : s.z,
        dimmed,
        topA
      })
    }
  }

  // 第二轮：按优先级放置标签。
  //
  // 为什么要分两轮：节点是按"由远到近"画的（远的先画、近的盖住远的），
  // 如果标签也在同一轮里避让，远处节点会先占掉位置，导致**近处节点反而没标签**
  // ——和人眼期望相反（近的才该清楚）。所以先把候选收集起来，
  // 按"必须显示的 → 屏幕更近的"排序，再逐个尝试放置。
  labelCandidates.sort((a, b) => a.prio - b.prio)

  // v70n（用户 2026-11-24）：「笔记数量还是和节点不匹配」。
  //
  // 真实原因不是数量算错，是**有的节点没画出名字**：标签避让算法把
  // "和已放置标签重叠"的直接 continue 掉，节点一少、视角一拉近，
  // 几个标签正好撞在一起 → 只剩一个带字，其余的成了"光点"，
  // 用户自然觉得"节点和数量对不上"。
  //
  // 节点很少时（≤ 12 个）本来就不可能挤，直接全显示 —— 那种场景下
  // 少画一个名字的损失远大于"可能略微重叠"。
  const dense = labelCandidates.length > 12
  for (const c of labelCandidates) {
    const rect = { x: c.lx - 1, y: c.s.y - c.fs * 0.6, w: c.estW + 2, h: c.fs + 2 }
    const must = c.prio < 0 || !dense
    if (!must) {
      let clash = false
      for (const o of placed) {
        if (
          rect.x < o.x + o.w &&
          rect.x + rect.w > o.x &&
          rect.y < o.y + o.h &&
          rect.y + rect.h > o.y
        ) {
          clash = true
          break
        }
      }
      // 画布边界外也不画（W/H 为 0 时跳过这项检查，避免误杀）
      if (clash) continue
      if (W && H && (rect.x + rect.w > W || rect.y < 0 || rect.y + rect.h > H)) continue
    }
    placed.push(rect)

    ctx.font = `${c.fs}px system-ui`
    ctx.fillStyle = c.dimmed
      ? `rgba(225,232,242,${Math.min(0.3, c.topA * 0.4)})`
      : c.prio <= -2
        ? '#ffffff'
        : `rgba(225,232,242,${c.topA})`
    ctx.textAlign = 'left'
    ctx.fillText(c.text, c.lx, c.s.y + 4)
  }
}
