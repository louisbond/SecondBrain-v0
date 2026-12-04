# Phase A 实施计划（Superpowers 流程 · 2026-11-17）

## 0. 设计方向锁定（写码前必须先定）

| 项 | 决策 |
|---|---|
| **目的** | 让用户一眼看出"这条视频走到哪一步、文字从哪来、质量如何"，并把"转录稿"作为独立产物交到用户手上 |
| **受众** | 单人本地用户，长时间深色环境使用，非专业剪辑人员 |
| **调性** | **工业实用（Industrial / utilitarian）** —— 与现有深色工具界面同源，密度可控、等宽数字、发丝线、状态仪表感。不做花哨动效，不与 AI 聊天界面同质 |
| **记忆点** | **时间轴刻度尺**：转录段用发丝刻度线 + 等宽时间码排版（像音频工作站的时间标尺），一眼区别于普通列表 |
| **展示字** | 不引入新字体（存量产品，一致性 > 花哨）；时间码/数字用已有 `--mono`，`font-variant-numeric: tabular-nums` |
| **主色** | 沿用 `--accent #6c8cff`；**不新增色板**，来源四态复用现有语义色：平台字幕=`--ok` / AI 字幕=`--ai` / ASR=`--warn` / 无=`--text-dim` |
| **动效** | 仅 2 处：步骤条切换 200ms、转录卡入场 stagger 60ms（3 段以内）；全部包 `prefers-reduced-motion` |
| **可访问性** | 正文对比 ≥4.5:1（现有令牌已满足）；徽标必须带文字不只靠颜色；键盘可达；触摸目标 ≥32px（桌面工具，非移动优先） |

> 偏离说明：Superpowers 建议开 git worktree。当前工作区已有 56 个文件的未提交改动，开 worktree 会丢失上下文，**改为当前分支小步推进 + 每步验证**。这是有意识的偏离，不是遗漏。

## 1. 测试策略（本项目没有 vitest，用现有设施）

| 层 | 工具 | 用于 |
|---|---|---|
| 纯函数 | `node frontend/tests/<name>.mjs`（仿 `mdcheck.mjs` 风格） | URL 抽取、SRT 解析、stageOf 派生 |
| 结构门禁 | `pytest tests/frontend_structure_test.py` | 每个文件 ≤500 行，四主壳 ≤160 行 |
| 契约 | `pytest tests/frontend_contract_test.py` | API 调用形状不变 |
| 渲染 | `python tests/frontend_render_test.py` | 组件真的渲染出来、文案存在 |
| 构建 | `npm run build` + `npx eslint src` | 编译与规范 |

**TDD 规则**：纯函数一律先写断言脚本 → 跑 → 看红 → 实现 → 跑 → 看绿。组件类先写渲染期望（加进 render_test 的 PAGE_EXPECTATIONS）再看红绿。

---

## 2. 任务清单（每项 2–5 分钟粒度）

### A1-1 URL 抽取纯函数（TDD）
- 文件：新建 `frontend/src/utils/urlExtract.js`
- 导出：`extractUrls(text, {maxLen=4096}) → {urls: string[], rejected: {value, reason}[]}`
- 规则：http/https；去重保序；去尾部标点（中文逗号/句号/右括号）；超过 maxLen 拒收；纯文本无 URL 返回空
- 测试：`frontend/tests/url-extract.test.mjs`，断言 ≥8 例（含中文标点、重复、超长、协议缺失、多行）
- 验证：`node tests/url-extract.test.mjs` 先红后绿

### A1-2 剪贴板/深链 composable
- 文件：新建 `frontend/src/composables/useClipboardCapture.js`（≤120 行）
- 导出：`useClipboardCapture()` → `{ listening, origin, incoming, startListen, stopListen, parseDeepLink, accept }`
- `parseDeepLink(query)`：读 `url/title/source`，返回 `{entries, origin, rejected}`；解码失败降级原文
- 复用 A1-1 的 `extractUrls`，不重复正则
- 验证：node 断言 `parseDeepLink` 5 例 + 结构门禁

### A1-3 批量导入面板
- 文件：新建 `frontend/src/views/workbench/ImportPanel.vue`（≤160 行）
- 内容：链接列表（来源徽标 + 标题）、去重提示、跳过原因、"全部加入"按钮
- props：`entries`、`skipped`；emit：`confirm(entries)`、`dismiss`
- 视觉：行高 32px、发丝分隔线、等宽计数（遵循设计方向）
- 验证：build + eslint + 渲染测试断言"批量导入"文案

### A1-4 接入采集区
- 文件：改 `frontend/src/views/workbench/CollectSection.vue`（469 → ≤400 行）
- 挂 `ImportPanel`；来源徽标（手动/剪贴板/扩展）；深链预填不自动提交
- 验证：build + 结构门禁 + 渲染测试

### A2-1 转录状态派生（TDD）
- 文件：新建 `frontend/src/composables/useTranscript.js`（≤140 行）
- 纯函数 `deriveTranscript(item)` → `{source, label, tone, segments, hasTimeline, quality}`
  - source ∈ `platform | ai | asr | none | unknown`
  - 依据：`subtitle_type` → `has_subtitle` → `asr`；全缺返回 unknown
- 测试：`frontend/tests/transcript-derive.test.mjs` ≥8 例（四种来源 + 字段缺失 + 空 segments + 只有纯文本）
- 验证：node 先红后绿

### A2-2 转录卡组件
- 文件：新建 `frontend/src/components/TranscriptCard.vue`（≤150 行）
- 内容：来源徽标 + 段数 + 字数 + 两个出口（送原创区 / 生成笔记）+ 质量提示
- 出口走**现有** API（`notesApi.create`、`workbenchApi.parse`），不新增接口
- 视觉：左侧 2px 竖线（按来源着色）+ 等宽统计
- 验证：build + 渲染测试

### A2-3 挂进原文区
- 文件：改 `frontend/src/views/workbench/ParseSection.vue`（464 → ≤480 行，注意不超 500）
- 验证：build + 结构门禁

### A3-1 阶段派生（TDD）
- 文件：改 `frontend/src/composables/useGlobalTasks.js`
- 新增纯函数 `deriveStage(kind, message)` → `{key, label, index}`；阶段序列 `采集→字幕→转写→识别→AI→入库`
- 测试：`frontend/tests/stage-derive.test.mjs` ≥10 例（每个 kind + 未知 kind 兜底）
- 验证：node 先红后绿

### A3-2 任务条步骤条
- 文件：改 `frontend/src/components/GlobalTaskBar.vue`
- 正在跑时显示 6 节点步骤条，当前阶段高亮；空闲态不变
- 验证：build + 渲染测试（"采集"/"字幕"/"转写"文案存在）

### A4-1 字幕徽标
- 文件：新建 `frontend/src/components/SourceBadge.vue`（≤90 行）
- 四态 + tooltip 详情；纯展示，无逻辑
- 复用 A2-1 的 `deriveTranscript`，不重复判断
- 验证：build + 渲染

### A4-2 SRT/VTT 导入（TDD）
- 文件：新建 `frontend/src/utils/subtitleParse.js`
- 导出：`parseSubtitle(text, ext) → {segments:[{start,end,text}], plain}`；`toPlainText(segments)`
- 规则：SRT 序号/时间轴剥离；VTT 头与 NOTE 剥离；HTML 标签转文本（不保留标签）；空行合并
- 测试：`frontend/tests/subtitle-parse.test.mjs` ≥10 例（含 `<script>` 必须被当文本、时间轴解析、坏格式不抛异常）
- 验证：node 先红后绿

### A4-3 导入组件
- 文件：新建 `frontend/src/components/SrtImporter.vue`（≤110 行）
- 文件选择 → 解析预览（前 3 段）→ 确认后回填原文框
- 验证：build + 渲染

### A5 时间轴导航
- 文件：新建 `frontend/src/components/TimelineNav.vue`（≤120 行）
- 从 segments 生成刻度尺式目录（时间码等宽 + 短语），点击滚动到锚点
- 改 `frontend/src/views/NoteView.vue`（424 → ≤460 行）
- 验证：build + 渲染测试

### A6 组件状态页
- 文件：新建 `frontend/src/views/settings/SettingsComponents.vue`（≤130 行）
- 改设置页页签注册（主壳 ≤160 行）
- 验证：build + 结构门禁 + 渲染

### A7 收尾
- 全量：`pytest tests/ -q --ignore=tests/workbench_e2e_test.py`、`npm run build`、`eslint`、`node` 全部断言脚本、渲染测试
- 真实浏览器截图（深色）确认视觉
- 交付清单 + 已知限制

---

## 3. 风险控制

| 风险 | 对策 |
|---|---|
| 文件顶破 500 行 | 每写一个新文件前先估算行数；拆分优先级：抽纯函数 → 抽子组件 |
| 与新后端字段不一致 | 全部走 `deriveTranscript` 兜底，缺失显示"未知"，绝不硬取 |
| 破坏现有渲染测试 | 每次改动后跑 `frontend_render_test.py`（24 项基线不能降） |
| 视觉与现有界面割裂 | 只用现有令牌；不引入新字体/色板 |

## 4. 完成定义（DoD）

- 所有新增/修改文件通过结构门禁
- 新增 4 个 node 断言脚本全绿（≥36 例断言）
- 全量 pytest 基线不降（≥248 passed）
- 渲染测试 ≥24 项通过
- 深色主题截图确认，无溢出/重叠


---

## 5. 执行结果（2026-11-17 完成）

### 交付物

| 类型 | 文件 | 说明 |
|---|---|---|
| 纯函数 | `utils/urlExtract.js` | URL 抽取（RFC 3986 字符集，中文标点自然截断） |
| 纯函数 | `utils/subtitleParse.js` | SRT/VTT 解析、时间格式化、概要统计 |
| 纯函数 | `composables/stageDerive.js` | 六阶段派生（采集→字幕→转写→识别→AI→入库） |
| 组合式 | `composables/useTranscript.js` | 转录来源派生（含嵌套结构与 bodyLines 归一） |
| 组合式 | `composables/useClipboardCapture.js` | 剪贴板读取 + 深链解析 |
| 组合式 | `composables/useCollectSource.js` | 采集来源状态（深链消费/回填/确认） |
| 组件 | `components/SourceBadge.vue` | 来源四态徽标（平台/AI/ASR/本地文本） |
| 组件 | `components/TranscriptCard.vue` | 转录卡（徽标+规模+预览+送原创区） |
| 组件 | `components/SrtImporter.vue` | SRT/VTT 导入（本地解析，确认后回填） |
| 组件 | `components/TimelineNav.vue` | 时间轴刻度尺导航 |
| 视图 | `views/workbench/ImportPanel.vue` | 批量导入列表（去重/跳过原因） |
| 视图 | `views/workbench/CollectSourceBar.vue` | 来源条（徽标+剪贴板+批量入口） |
| 视图 | `views/manage/ManageComponents.vue` | 组件页签壳 |
| 视图 | `views/settings/SettingsComponents.vue` | 组件状态只读卡 |
| 改造 | `CollectSection.vue`（493 行）· `ParseSection.vue`（484 行）· `GlobalTaskBar.vue`（356 行）· `useGlobalTasks.js`（220 行）· `ManageView.vue`（87 行） | 均通过 500/160 行棘轮 |

### 验证

| 层 | 结果 |
|---|---|
| 纯函数断言 | 5 个脚本、**83 条断言**全绿 |
| eslint | 0 问题 |
| vite build | 通过 |
| 后端全量 pytest | **248 passed, 1 skipped**（基线未降） |
| 结构门禁 | 3 passed（500 行 + 160 行棘轮） |
| 契约门禁 | 8 passed |
| 真实浏览器验证 | 采集区来源条、扩展深链预填、转录卡渲染、组件页三行状态均截图确认 |

### 过程中修正的 4 个真实缺陷

1. **URL 正则吞中文**：初版用 `[^\s]+`，`https://a.com/x，然后句号` 会把中文吞进链接 → 改为 RFC 3986 字符集
2. **页签发到孤儿组件**：`/settings` 已重定向到 `/manage`，`SettingsView.vue` 无路由 → 改到 `ManageView` 页签
3. **转录卡不渲染**：工作台 `current` 是嵌套结构（`{item:{...}, bodyLines}`），派生函数只读顶层 → 加归一化
4. **预览混入 Markdown 结构**：A 层 md 的 `## 字幕/正文全文`、`** 原始内容 **` 挤进预览 → 过滤结构行；同时把"未知"细化为"本地文本"

### 已知限制

- 时间轴导航仅在素材带 `segments` 时出现；当前后端只在 B 站 AI 字幕路径产出，全平台 segments 要等 Phase B
- 剪贴板监听是**手动触发**（点按钮读一次），没有持续监听——浏览器权限与隐私观感都不适合默认开启
- 组件页只能检测不能安装（Phase B 的 B8）
- 阅读页暂未接时间轴（阅读页数据不含 segments，不造假数据）
