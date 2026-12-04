<script setup>
/**
 * 3D 力导向图谱（自研轻量引擎，零外部依赖）。
 *
 * - 节点在三维空间里做力导向布局：斥力 + 向心力 + 边弹簧
 * - 透视投影到 2D 画布：绕 Y/X 轴旋转 → 画家算法排序 → 由远及近绘制
 * - 交互：拖拽旋转 / 滚轮缩放 / 点击选中 / 双击跳转
 */
import { ref, onMounted, onUnmounted, watch } from 'vue'

const props = defineProps({
  nodes: { type: Array, default: () => [] },
  edges: { type: Array, default: () => [] },
  /**
   * height=0 表示「撑满父容器」（父容器需要有确定高度）。
   *
   * v71z：默认值从 520 改成 0。
   *
   * 原来默认 520 是个陷阱：整合区的图谱卡片实测可用高度只有 447~490，
   * 组件按 520 画 → 画布溢出卡片 40 多 px，把下面的内容顶出去、
   * 右侧多出一条空黑带（用户 2026-12-01 报的「布局乱了」）。
   *
   * 默认"撑满父容器"才是这类可视化组件的正确语义：高度由布局决定，
   * 不由组件自己拍一个数字。
   */
  height: { type: Number, default: 0 },
  // 外部指定的聚焦笔记路径（点文件树 → 图谱高亮对应节点）
  focusPath: { type: String, default: '' },
  /**
   * v68：显示参数（由 GraphControls 面板驱动）。
   * 全部是纯前端渲染参数，不落库。见 graph/GraphControls.vue 顶部说明。
   */
  view: {
    type: Object,
    default: () => ({
      q: '',
      showTags: true,
      showAttachments: true,
      showOrphans: true,
      arrows: true,
      textOpacity: 0.85,
      labelScale: 1,
      nodeScale: 1,
      linkWidth: 1,
      // v70：「力度」四项，数值口径对齐 Obsidian（用户给的参考图：
      // 图谱向心力 0.52 / 节点间排斥力 10.00 / 相连节点间吸引力 1.00 /
      // 连线长度 250）。这几个值**真的会传进物理引擎**。
      centerForce: 0.52,
      repelForce: 10,
      linkForce: 1,
      linkDistance: 250,
      playToken: 0,
      // v69d：颜色组（见 graph/ColorGroups.vue）
      colorGroups: [],
      partitionColors: []
    })
  }
})
const emit = defineEmits(['select', 'open'])

const canvasRef = ref(null)
const hovered = ref(null)
const selected = ref(null)
const stats = ref({ fps: 0, nodes: 0, links: 0 })

import { buildGraphData, stepSimulation } from './graph/forceSim'
import { project, clampZoom } from './graph/camera'
import { filterGraph, fingerprint, buildAdjacency } from './graph/visibility'

import { paintBackground, paintEdges, paintNodes } from './graph/paint'
import { useGroupColors } from './graph/useGroupColors'

let raf = null
let running = false
let sim = { pts: [], edges: [], links: [] }
let rotY = 0.6
let rotX = -0.25
let zoom = 1
let dragging = false
let lastX = 0
let lastY = 0
let dpr = 1

// ---------------- 布局 ----------------
let dataFingerprint = ''

// 邻接表 / 过滤 / 指纹都在 graph/visibility.js（v70 抽出，本文件有 500 行棘轮）
let adj = new Map()

function buildSim(force = false) {
  const { nodes, edges } = filterGraph(props.nodes, props.edges, props.view)
  // 数据没变就不重建——重建会让所有节点重新随机分布（用户看到的"乱跳"）
  const fp = fingerprint(nodes, edges)
  if (!force && fp === dataFingerprint && sim.pts.length) return
  dataFingerprint = fp
  const { pts, links } = buildGraphData(nodes, edges)
  sim = { pts, links }
  adj = buildAdjacency(links)
  settled = false
  startedAt = performance.now()
  stats.value = { ...stats.value, nodes: pts.length, links: links.length }
  // 图重建后点集换了，颜色表要跟着重建（否则新节点拿不到颜色）
  rebuildColorMap()
}

/**
 * v69d：颜色组 → id 色表（逻辑在 graph/useGroupColors.js）。
 *
 * 必须用 ref + 显式 rebuild 而不是 computed：`sim` 是普通对象，
 * computed 追踪不到 `sim.pts` 变化，会出现"选了颜色但节点没变色"。
 */
const { colorMap: groupColorMap, rebuild: rebuildColorMap } = useGroupColors(
  () => props.view,
  () => sim.pts
)

// ---------------- 渲染 ----------------
// 投影数学在 graph/camera.js（v70 抽出，本文件有 500 行棘轮）。
// 相机角度/缩放仍是本组件的热状态（每帧读写，放模块里反而绕）。
const cam = { rotY, rotX, zoom }

function syncCam() {
  cam.rotY = rotY
  cam.rotX = rotX
  cam.zoom = zoom
}

let lastFrame = 0
let frameCount = 0
let fpsTimer = 0
let startedAt = 0

function draw() {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  const dprNow = window.devicePixelRatio || 1
  const w = canvas.clientWidth
  const h = canvas.clientHeight
  if (canvas.width !== w * dprNow || canvas.height !== h * dprNow) {
    canvas.width = w * dprNow
    canvas.height = h * dprNow
    dpr = dprNow
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, w, h)

  // 背景与网格（v68 抽到 graph/paint.js）
  paintBackground(ctx, w, h)

  const { pts, links } = sim
  if (!pts.length) {
    ctx.fillStyle = 'rgba(200,210,225,0.5)'
    ctx.font = '13px system-ui'
    ctx.textAlign = 'center'
    ctx.fillText('暂无图谱数据', w / 2, h / 2)
    return
  }

  syncCam()
  const proj = pts.map((p) => project(p, w, h, cam))
  const order = pts.map((_, i) => i).sort((a, b) => proj[b].z - proj[a].z)

  // 焦点（悬停优先于选中）与其一跳邻居：有焦点时其它节点压暗，
  // 400 个节点全亮时用户找不到"我刚点的那个"。
  const focusNode = hovered.value || selected.value
  const focusIdx = focusNode ? pts.findIndex((p) => p.id === focusNode.id) : -1
  const neighborSet = focusIdx >= 0 ? adj.get(focusIdx) || new Set() : null

  paintEdges({ ctx, pts, proj, links, focusIdx, view: props.view })
  paintNodes({
    ctx,
    pts,
    proj,
    order,
    neighborSet,
    focusIdx,
    hovered: hovered.value,
    selected: selected.value,
    view: props.view,
    groupColors: groupColorMap.value
  })
}
let settled = false

/** 总动能：衡量布局是否已稳定。 */
function kinetic() {
  let e = 0
  for (const p of sim.pts) e += p.vx * p.vx + p.vy * p.vy + p.vz * p.vz
  return e
}

function loop(ts) {
  if (!running) return
  const dt = Math.min(32, ts - (lastFrame || ts)) / 16.67
  lastFrame = ts
  // 收敛即冻结：布局稳定后不再模拟，节点纹丝不动（用户转视角/缩放不影响布局）
  if (!settled) {
    const iterations = sim.pts.length > 120 ? 1 : 2
    // v70：力度参数真正传给物理引擎（以前滑块只写 view，从没进 stepSimulation，
    // 拖动时面板数字变了、图纹丝不动 —— 假控件）。
    const force = {
      centerForce: props.view.centerForce,
      repelForce: props.view.repelForce,
      linkForce: props.view.linkForce,
      linkDistance: props.view.linkDistance
    }
    for (let i = 0; i < iterations; i++) stepSimulation(sim.pts, sim.links, dt, force)
    // 动能低于阈值 → 冻结；同时给一个最长收敛时间（8 秒）兜底
    if (kinetic() < 0.35 || ts - startedAt > 8000) settled = true
    frameCount++
    if (ts - fpsTimer > 1000) {
      stats.value = { ...stats.value, fps: frameCount }
      frameCount = 0
      fpsTimer = ts
    }
  }
  draw()
  raf = requestAnimationFrame(loop)
}

// ---------------- 交互 ----------------
// 按下时的坐标与位移：用来区分「拖动视角」和「点选节点」。
// 浏览器在 pointerup 之后还会补一个 click —— 不拦的话，
// 每次旋转完松手都会顺手选中一个节点。
let downX = 0
let downY = 0
let moved = 0
/** v71z：手写双击判定用的上一次按下时间/位置（见 onPointerDown） */
let lastDownAt = 0
let lastDownX = 0
let lastDownY = 0

function onPointerDown(e) {
  // v71z：手写双击判定。
  //
  // 为什么不用 @dblclick：用户点第一个节点时，操作面板会**浮在画布上**弹出，
  // 第二次点击很容易落在面板上而不是画布 → 浏览器不会派发 dblclick 给
  // canvas，表现为"双击没反应"。这里在 pointerdown 层面自己数连续两次。
  const now = performance.now()
  const sameSpot = Math.abs(e.clientX - lastDownX) < 6 && Math.abs(e.clientY - lastDownY) < 6
  if (now - lastDownAt < 380 && sameSpot) {
    lastDownAt = 0
    const hit = hitTest(e.clientX, e.clientY)
    if (hit) emit('open', hit)
    return
  }
  lastDownAt = now
  lastDownX = e.clientX
  lastDownY = e.clientY

  dragging = true
  lastX = e.clientX
  lastY = e.clientY
  downX = e.clientX
  downY = e.clientY
  moved = 0
}

/** 屏幕坐标 → 命中的节点（把 onPointerMove 里那段抽出来复用）。 */
function hitTest(clientX, clientY) {
  const canvas = canvasRef.value
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  const mx = clientX - rect.left
  const my = clientY - rect.top
  const w = canvas.clientWidth
  const h = canvas.clientHeight
  syncCam()
  const proj = sim.pts.map((p) => project(p, w, h, cam))
  let best = null
  let bestD = 18 * 18
  proj.forEach((s, i) => {
    const d = (s.x - mx) ** 2 + (s.y - my) ** 2
    if (d < bestD) {
      bestD = d
      best = sim.pts[i]
    }
  })
  return best
}
function onPointerMove(e) {
  const canvas = canvasRef.value
  if (!canvas) return
  if (dragging) {
    rotY += (e.clientX - lastX) * 0.008
    rotX -= (e.clientY - lastY) * 0.006
    rotX = Math.max(-1.35, Math.min(1.35, rotX))
    lastX = e.clientX
    lastY = e.clientY
    moved = Math.max(moved, Math.hypot(e.clientX - downX, e.clientY - downY))
    return
  }
  // 命中检测（逻辑在 hitTest，双击判定也复用它）
  const best = hitTest(e.clientX, e.clientY)
  hovered.value = best
  canvas.style.cursor = best ? 'pointer' : 'grab'
}
function onPointerUp() {
  dragging = false
}
function onClick() {
  // 拖动过视角（位移 > 4px）就不算点选
  if (moved > 4) return
  if (!hovered.value) return
  selected.value = hovered.value
  emit('select', hovered.value)
}

/**
 * 双击节点 → 打开这篇笔记（v71z，用户 2026-12-01）。
 *
 * 用户原话：「知识图谱中的节点无法双击进行操作」。
 *
 * 以前只有 `@click`（选中 → 弹操作面板），双击等于连点两次单击，
 * 面板只是显隐反复切换，看起来就是"双击没反应"。
 *
 * 现在两个动作分开：
 *   · 单击 → 选中 + 展开操作面板（改名 / 移动 / 连关系 / 删除）
 *   · 双击 → 直接进阅读页（最常用的那个动作，不该埋进面板里两步）
 *
 * 实现在 `onPointerDown` 里手写判定，**不用 @dblclick**：
 * 单击弹出的操作面板是浮在画布上的，第二次点击很可能落在面板上，
 * 浏览器就不会给 canvas 派 dblclick —— 那样双击永远失效。
 */
function onWheel(e) {
  e.preventDefault()
  zoom = clampZoom(zoom * (e.deltaY > 0 ? 0.92 : 1.08))
}
function resetView() {
  rotY = 0.6
  rotX = -0.25
  zoom = 1
}

// 文件树里点了某篇笔记 → 图谱把对应节点设为选中（高亮）
watch(
  () => props.focusPath,
  (p) => {
    if (!p || !sim || !sim.pts || !sim.pts.length) return
    const hit = sim.pts.find((x) => x.path === p)
    if (hit) selected.value = hit
  }
)

onMounted(() => {
  buildSim()
  running = true
  raf = requestAnimationFrame(loop)
})
onUnmounted(() => {
  running = false
  if (raf) cancelAnimationFrame(raf)
})
watch(
  () => props.nodes,
  () => buildSim()
)
watch(
  () => props.edges,
  () => buildSim()
)

/**
 * v68：控制面板改了就重建图。
 *
 * 只有"影响图结构"的参数才需要 rebuild（筛选开关、搜索词）；
 * 纯视觉参数（透明度、线宽、缩放）只触发重绘即可 ——
 * 每次都重建会让所有节点重新随机分布，滑块一拖图就乱跳。
 */
const STRUCTURAL = ['q', 'showTags', 'showAttachments', 'showOrphans']
watch(
  () => STRUCTURAL.map((k) => (props.view || {})[k]).join('|'),
  () => {
    buildSim(true)
    settled = false
    startedAt = performance.now()
  }
)

// 纯视觉参数：不需要做什么，draw 每帧都读 props.view，自动生效。
// 颜色组例外：`groupColorMap` 是 computed，规则一变它自己重算，
// 下一帧 draw 就读到新颜色 —— 但模拟可能已经 settled（不再重绘），
// 所以这里显式把 settled 置 false 让渲染循环再跑几帧。
watch(
  () => JSON.stringify((props.view || {}).colorGroups || []),
  () => {
    rebuildColorMap()
    settled = false
    startedAt = performance.now()
  }
)
watch(
  () => JSON.stringify((props.view || {}).partitionColors || []),
  () => {
    rebuildColorMap()
    settled = false
    startedAt = performance.now()
  }
)

// 纯视觉参数：不需要做什么，draw 每帧都读 props.view，自动生效。
// 「播放动画」按钮只把 playToken +1 —— 这里重新激活模拟让用户看到力导向收敛。
watch(
  () => (props.view || {}).playToken,
  () => {
    settled = false
    startedAt = performance.now()
  }
)

/**
 * v70：力度参数变化 → 重新激活模拟（**不 rebuild**）。
 *
 * 用户拖「排斥力/连线长度」滑块时，力的大小每帧从 props.view 读，
 * 但 `settled` 一旦为 true 渲染循环就不再跑模拟 —— 图会停住，
 * 拖滑块看起来毫无反应。所以必须把 settled 复位让它重新收敛。
 *
 * 为什么不 buildSim(true)：那会把节点重新随机撒一遍，
 * 用户调个斥力就看到整张图跳成另一个形状，完全没法对比效果。
 * 保持当前坐标、只改受力，收敛过程是连续的。
 */
watch(
  () =>
    [
      (props.view || {}).centerForce,
      (props.view || {}).repelForce,
      (props.view || {}).linkForce,
      (props.view || {}).linkDistance
    ].join('|'),
  () => {
    settled = false
    startedAt = performance.now()
  }
)

defineExpose({ resetView })
</script>

<template>
  <div class="graph3d" :style="height > 0 ? { height: height + 'px' } : { height: '100%' }">
    <canvas
      ref="canvasRef"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointerleave="onPointerUp"
      @click="onClick"
      @wheel="onWheel"
    ></canvas>
    <div class="graph-hint dim">
      <!-- 不显示 fps：布局收敛后模拟会冻结（这是刻意的省电设计），
           此时 fps 恒为 0，挂在界面上只会让人以为"图谱卡住了"。 -->
      <span class="mono">{{ stats.nodes }} 节点 / {{ stats.links }} 连线</span>
    </div>
    <!-- v68：图例按用户要求改为【分区】【文件】【标签】【附件】 -->
    <div class="graph-legend">
      <span><i style="background: #f5a524"></i>分区</span>
      <span><i style="background: #4f9cf9"></i>文件</span>
      <span><i style="background: #35c48e"></i>标签</span>
      <span><i style="background: #c792ea"></i>附件</span>
    </div>
    <button class="btn ghost sm graph-reset" @click="resetView">复位视角</button>
  </div>
</template>

<style scoped>
.graph3d {
  position: relative;
  border-radius: var(--radius);
  overflow: hidden;
  border: 1px solid var(--line);
  background: #0b0e13;
}
.graph3d canvas {
  width: 100%;
  height: 100%;
  display: block;
  cursor: grab;
}
.graph-hint {
  position: absolute;
  left: 10px;
  bottom: 8px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: rgba(200, 210, 225, 0.55);
  display: flex;
  gap: 12px;
  align-items: center;
}
.graph-legend {
  position: absolute;
  right: 10px;
  top: 8px;
  /* v71c（用户 2026-11-28）：四项**圆点大小**按 3 : 1 : 2 : 2 分配
     —— 分区 3、文件 1、标签 2、附件 2，表示这四类在图里的占比量级。
     列宽回到 auto（内容自适应），否则大比例列里全是空白，看不出比例。 */
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: calc(11px * var(--fs-scale, 1));
  color: rgba(200, 210, 225, 0.7);
}
.graph-legend > span {
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
}
/* 圆点尺寸：1 份 = 5px → 15 / 5 / 10 / 10。
   取 5px 而不是 8px 做基准：三倍会到 24px，在 11px 字旁边过于抢眼。 */
.graph-legend i {
  display: inline-block;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  margin-right: 5px;
  flex: none;
}
.graph-legend > span:nth-child(1) i {
  width: 15px;
  height: 15px;
}
.graph-legend > span:nth-child(2) i {
  width: 5px;
  height: 5px;
}
.graph-legend > span:nth-child(3) i {
  width: 10px;
  height: 10px;
}
.graph-legend > span:nth-child(4) i {
  width: 10px;
  height: 10px;
}
.graph-reset {
  position: absolute;
  right: 10px;
  bottom: 8px;
}

/* 窄屏下左下角提示与右下角「复位视角」会叠在一起：提示上移一行 */
@media (max-width: 720px) {
  .graph-hint {
    left: 8px;
    right: 8px;
    bottom: 40px;
    flex-wrap: wrap;
    gap: 2px 8px;
    font-size: calc(10px * var(--fs-scale, 1));
  }

  .graph-legend {
    left: 8px;
    right: auto;
    top: 6px;
    gap: 8px;
    font-size: calc(10px * var(--fs-scale, 1));
  }

  .graph-reset {
    right: 8px;
    bottom: 6px;
  }
}
</style>
