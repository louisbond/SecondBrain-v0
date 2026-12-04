/**
 * 素材状态 → 界面文案（单一出处）。
 *
 * 为什么单独一个文件：状态码到中文的映射原来散在 useReview 里，
 * 只覆盖 4 个状态，最常见的 `extracted` 落进兜底分支，
 * 界面上直接显示 `EXTRACTED`（英文状态码）。
 * 抽出来之后，任何页面要用「人话状态」都从这里取，不再各写一份。
 *
 * 值：{ text: 中文短语, cls: badge 配色（accent/warn/ok/空） }
 *
 * ── 四层模型与三条链路的「入库」──
 * 用户口径（2026-11-21 明确）：
 *   **采集与加工的最后一步都包含入库操作，只是一条入 A 层、一条入 B 层；
 *     原创的最后一步则是入 C 层。**
 *
 *   采集链路：抓取 → 原文落 A 层（01_Inbox）           ← raw_ready = 已入 A 层
 *   加工链路：AI 提取 → 核准 → 摘要落 B 层（02_Processed） ← reviewed  = 已入 B 层
 *   原创链路：编辑器保存 → 笔记落 C 层（03_Notes）        ← 无 items 状态，直接写文件
 *
 * 所以文案里必须点明**哪一层**：否则「已入库」在三个页面上指的是三件不同的事，
 * 用户（和后来的维护者）都会误判进度。
 */
export const STAGE_HINTS = {
  queued: { text: '排队中', cls: 'accent' },
  extracting: { text: '抓取中', cls: 'accent' },
  // v70：采集完的东西在 `cache/review` 里等审阅，**还没写 A 层**。
  // 以前这里写「原文就绪 · 未入 A 层」还算对，但「原文就绪」容易被理解成
  // "已经可用了"；改叫「待审阅」与任务栏的组名统一。
  extracted: { text: '待审阅 · 未入 A 层', cls: 'accent' },
  // 审阅通过 = A 层 md 已写入（01_Inbox），进 AI 总结候选
  raw_ready: { text: '已入 A 层 · 待 AI 总结', cls: 'ok' },
  ready_to_parse: { text: '已入 A 层 · 待加工', cls: 'accent' },
  ai_processing: { text: 'AI 生成中', cls: 'accent' },
  pending_review: { text: 'AI 已提取 · 等你核准', cls: '' },
  ai_failed: { text: 'AI 提取失败 · 可重试', cls: 'warn' },
  extract_failed: { text: '抓取失败 · 可重试', cls: 'warn' },
  // 加工链路的终点：B 层 md 已写入（02_Processed）
  reviewed: { text: '已入 B 层', cls: 'ok' },
  archived: { text: '已归档', cls: '' }
}

/** 取状态文案；未知状态原样返回（加「未知状态」前缀，避免裸英文）。 */
export function stageHint(status) {
  if (!status) return { text: '加载中', cls: '' }
  return STAGE_HINTS[status] || { text: `未知状态（${status}）`, cls: 'warn' }
}

/** 这条状态能不能「重新分析」（与后端 /api/items/{id}/retry 的分支对齐）。 */
export const REANALYZABLE = ['pending_review', 'ai_failed', 'extract_failed']

/**
 * 三条链路的入库目标层（单一出处，别处不要各写一份）。
 *
 * 为什么要有这张表：三层目录名、完成态状态码、按钮文案以前散落在
 * 五六个文件里，改一处忘一处就会出现「采集区说已入库、加工区说未入库」
 * 这种自相矛盾的界面。要判断某条链路走到哪，只查这里。
 */
export const INGEST_LAYER = {
  collect: { layer: 'A', dir: '01_Inbox', doneStatus: 'raw_ready', label: '入 A 层' },
  process: { layer: 'B', dir: '02_Processed', doneStatus: 'reviewed', label: '入 B 层' },
  original: { layer: 'C', dir: '03_Notes', doneStatus: null, label: '入 C 层' }
}
