/**
 * 「什么时候该重拉正文」的纯判定（v70c）。
 *
 * 为什么单独一个文件：`detailLoader.js` 会 import `api/client`（浏览器依赖），
 * 而判定逻辑本身是纯函数，应该能在 node 里直接测 —— 这条规则错过一次
 * （表现就是用户说的"审阅区还是没有内容"），必须有测试锁住。
 *
 * ## 背景
 *
 * 审阅区有两个加载动作：
 *   ① `loadList()`   刷列表（3 秒一次轮询）
 *   ② `loadDetail()` 拉当前条目的正文
 *
 * 以前轮询**只做①**。素材从 `extracting` 变成 `extracted` 时，列表和徽标
 * 都更新了，右边内容框却还是旧的（空态/占位），用户必须手动点一下文件名
 * 才看得到转写结果。
 *
 * 所以用「状态跨过 extracting 边界」作为重拉时机 ——
 * 不是每 3 秒重拉：那会冲掉用户正在编辑的缓冲，几千字正文也白拉。
 */

/**
 * 判断是否需要因状态变化而重拉正文。
 *
 * 只在**同一条**条目、从 `extracting` 跨到非 `extracting` 时返回 true。
 * 切换条目本身由 selectedId 的 watch 负责，不走这里。
 *
 * @param {object} args
 * @param {number|null} args.prevStatusId 上一次观察的条目 id
 * @param {string} args.prevStatus 上一次的状态
 * @param {number|null} args.curId 当前条目 id
 * @param {string} args.curStatus 当前状态
 * @param {number|null} args.loadedId 已加载正文的条目 id
 * @param {boolean} args.saving 是否正在保存（编辑中不重拉，否则冲掉用户改动）
 * @returns {boolean}
 */
export function shouldReloadOnStageChange({
  prevStatusId,
  prevStatus,
  curId,
  curStatus,
  loadedId,
  saving
}) {
  if (saving) return false
  if (!curId) return false
  // 必须是同一条：换条目走 selectedId 的 watch
  if (prevStatusId !== curId) return false
  // 必须已有一份正文加载过，否则本来就要加载
  if (loadedId !== curId) return false
  return prevStatus === 'extracting' && curStatus !== 'extracting'
}
