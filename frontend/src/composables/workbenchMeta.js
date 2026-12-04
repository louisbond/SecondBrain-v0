/**
 * 采集区的展示口径：平台标签 / 状态配色。
 *
 * 从 useWorkbench 抽出的原因有两条：
 *   1. 那个文件已到 500 行棘轮上限；
 *   2. 这是**纯展示映射**，和采集状态机没有关系，混在状态管理里不好复用。
 */

export const PLATFORM_META = {
  bilibili: { label: 'B站', color: 'var(--bilibili)' },
  douyin: { label: '抖音', color: 'var(--douyin)' },
  kuaishou: { label: '快手', color: 'var(--kuaishou)' },
  xiaohongshu: { label: '小红书', color: 'var(--xiaohongshu)' },
  web: { label: '网页', color: 'var(--web)' },
  quick_note: { label: '速记', color: 'var(--ok)' },
  local: { label: '本地文件', color: 'var(--web)' }
}

export function platformOf(platform) {
  return PLATFORM_META[platform] || { label: platform || '未知来源', color: 'var(--web)' }
}

/** 状态 → badge 配色（run=进行中 / done=完成 / fail=失败 / wait=等待）。 */
export function stateClass(state) {
  return { run: 'accent', done: 'ok', fail: 'danger', wait: '' }[state] || ''
}

/**
 * 采集阶段的条目状态。
 *
 * 只有这几个状态属于采集区；入库（raw_ready）之后归加工区管。
 * 采集区自动选中时必须按它过滤 —— 否则会选中一条已入库的素材，
 * 右栏显示原文却没有任何可做的动作，看起来像"采集区空了"。
 */
export const COLLECT_STAGE = ['queued', 'extracting', 'asr', 'extracted']

export function firstCollectable(list) {
  return (list || []).find((s) => COLLECT_STAGE.includes(s.status))
}
