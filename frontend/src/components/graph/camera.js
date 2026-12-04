/**
 * 3D 投影与相机状态（v70 从 Graph3D.vue 抽出）。
 *
 * 抽出的原因：Graph3D.vue 到 525 行，超过前端单文件 500 行硬上限
 * （`backend/tests/frontend_structure_test.py` 棘轮）。
 *
 * 这里只放**纯数学**：世界坐标 → 屏幕坐标、滚轮缩放的边界、
 * 以及"这次 pointerup 算点击还是拖拽"的判定。
 * 组件那边只留状态与调用，逻辑搬到这儿更容易单独读懂。
 */

/** 相机的球坐标角度（弧度）与缩放。 */
export const CAMERA = {
  rotY: 0.6,
  rotX: -0.25,
  zoom: 1,
  /** 焦点距离：越大透视越弱（接近正交）。900/700 是手调出来的观感。 */
  F: 900,
  DEPTH: 700
}

/** 缩放范围：太小成一团，太大会飞出画布。 */
export const ZOOM_MIN = 0.35
export const ZOOM_MAX = 3.2

/**
 * 世界坐标 → 屏幕坐标（带透视）。
 *
 * 旋转顺序：先绕 Y（水平转头），再绕 X（俯仰）。顺序反了会导致
 * "上下拖变成左右转"，手感完全不对。
 *
 * @param {{x:number,y:number,z:number}} p
 * @param {number} w 画布 CSS 宽
 * @param {number} h 画布 CSS 高
 * @param {{rotY:number,rotX:number,zoom:number}} cam
 */
export function project(p, w, h, cam) {
  const cy = Math.cos(cam.rotY)
  const sy = Math.sin(cam.rotY)
  const x = p.x * cy - p.z * sy
  let z = p.x * sy + p.z * cy
  const cx = Math.cos(cam.rotX)
  const sx = Math.sin(cam.rotX)
  const y = p.y * cx - z * sx
  z = p.y * sx + z * cx
  const f = CAMERA.F
  const scale = f / (f + z + CAMERA.DEPTH)
  return {
    x: w / 2 + x * scale * cam.zoom,
    y: h / 2 + y * scale * cam.zoom,
    z,
    scale
  }
}

/** 滚轮缩放：夹到安全范围，避免滚到 0 或无限放大。 */
export function clampZoom(v) {
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, v))
}

/**
 * 这次 pointerup 算不算"点了一下"。
 *
 * 为什么需要：拖拽旋转视角后松手，浏览器还会补一个 click ——
 * 不拦的话每次转完视角都会顺手选中一个节点，用户莫名其妙。
 * 阈值 4px：手指点击天然有几像素抖动，取太小会把点击误判成拖拽。
 */
export const CLICK_SLOP = 4

export function isClick(ev) {
  const dx = Number(ev?.__sbDx || 0)
  const dy = Number(ev?.__sbDy || 0)
  return Math.abs(dx) <= CLICK_SLOP && Math.abs(dy) <= CLICK_SLOP
}
